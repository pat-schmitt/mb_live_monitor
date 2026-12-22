"""Everything a pipeline step needs about one glacier, built once per command.

The context resolves the configuration into plugin instances (forcing
sources, models, importers), file helpers and the elevation bands, and
records step outcomes in ``status.json``. Steps are plain functions taking
the context; nothing is cached across processes.
"""

from __future__ import annotations

import logging
from functools import cached_property
from pathlib import Path
from typing import Any

from ..config import GlacierConfig, RunConfig
from ..exceptions import ConfigError, DataFileError
from ..forcing.base import ForcingSource
from ..forcing.files import ForcingFiles
from ..glacier.elevation_bands import ElevationBands
from ..importers.base import ResultImporter
from ..models.base import MassBalanceModel
from ..monitoring import status as status_mod
from ..paths import GlacierPaths
from ..smb import SmbFiles

logger = logging.getLogger(__name__)


class GlacierContext:
    """Configuration, paths and plugin instances of one glacier."""

    def __init__(
        self,
        config: GlacierConfig,
        paths: GlacierPaths,
        *,
        config_path: str | Path | None = None,
    ) -> None:
        if config.id != paths.glacier_id:
            raise ConfigError(
                f"config id {config.id!r} does not match paths for {paths.glacier_id!r}"
            )
        self.config = config
        self.paths = paths
        #: the glacier.yml this context was built from (needed to run steps
        #: in another interpreter); None when built from a dict
        self.config_path = Path(config_path) if config_path is not None else None
        self._sources: dict[str, ForcingSource] = {}
        self._models: dict[str, MassBalanceModel] = {}
        self._importers: dict[str, ResultImporter] = {}

    @classmethod
    def load(
        cls, config_path: str | Path, data_dir: str | Path | None = None
    ) -> GlacierContext:
        """Build the context from a ``glacier.yml`` and the data directory."""
        config = GlacierConfig.from_yaml(config_path)
        paths = GlacierPaths.for_config(config, data_dir)
        paths.ensure(config)
        return cls(config, paths, config_path=config_path)

    @property
    def glacier_id(self) -> str:
        return self.config.id

    # ---------------------------------------------------------------- status

    def record(
        self,
        step: str,
        state: status_mod.State,
        *,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        status_mod.record(
            self.paths.status_file,
            self.glacier_id,
            step,
            state,
            message=message,
            details=details,
        )

    def status(self) -> dict[str, Any]:
        return status_mod.load_status(self.paths.status_file, self.glacier_id)

    def last_success(self, step: str) -> str | None:
        """ISO time of the last success of ``step``, or None."""
        entry = self.status()["steps"].get(step)
        return entry.get("last_success") if entry else None

    # --------------------------------------------------------------- forcing

    def forcing_config(self, name: str):
        if name not in self.config.forcing:
            raise ConfigError(
                f"forcing source {name!r} is not configured for {self.glacier_id} "
                f"(configured: {', '.join(self.config.forcing) or 'none'})"
            )
        return self.config.forcing[name]

    def source(self, name: str) -> ForcingSource:
        """The forcing source plugin instance for ``name``."""
        if name not in self._sources:
            from ..forcing.registry import get_source

            config = self.forcing_config(name)
            cls = get_source(name)
            self._sources[name] = cls(
                config, cache_dir=self.paths.forcing_dir(name) / "cache"
            )
        return self._sources[name]

    def runs_using(self, source: str) -> list[RunConfig]:
        """Computed runs driven by forcing source ``source``."""
        return [r for r in self.config.computed_runs if r.forcing == source]

    def variables_for(self, source: str) -> list[str]:
        """Canonical variables the forcing file of ``source`` must hold.

        The union of what the models driven by it require; the source's
        own defaults when no run uses it (yet).
        """
        names: set[str] = set()
        for run in self.runs_using(source):
            names |= set(self.model_class(run).required_variables)
        if not names:
            names = set(MassBalanceModel.required_variables)
        src = self.source(source)
        return src.check_variables(sorted(names))

    def files(self, source: str) -> ForcingFiles:
        """File helper of the forcing source ``source``."""
        src = self.source(source)
        return ForcingFiles(
            self.paths,
            source,
            variables=self.variables_for(source),
            keep_forecasts=self.config.retention.forecasts,
            time_step=src.time_step,
        )

    # ----------------------------------------------------------------- runs

    def run(self, key: str) -> RunConfig:
        return self.config.run(key)

    @staticmethod
    def model_class(run: RunConfig) -> type[MassBalanceModel]:
        from ..models.registry import get_model

        return get_model(run.model)

    def model(self, run: RunConfig | str) -> MassBalanceModel:
        """The model adapter instance of a computed run."""
        if isinstance(run, str):
            run = self.run(run)
        if run.imported:
            raise ConfigError(f"run {run.key!r} is imported and has no model")
        if run.key not in self._models:
            self._models[run.key] = self.model_class(run)(run, self.config, self.paths)
        return self._models[run.key]

    def importer(self, run: RunConfig | str) -> ResultImporter:
        """The importer instance of an imported run."""
        if isinstance(run, str):
            run = self.run(run)
        if not run.imported or run.source is None:
            raise ConfigError(f"run {run.key!r} is not an imported run")
        if run.key not in self._importers:
            from ..importers.registry import get_importer

            cls = get_importer(run.source.importer)
            self._importers[run.key] = cls(run, self.config, self.paths)
        return self._importers[run.key]

    def smb_files(self, run: RunConfig | str) -> SmbFiles:
        if isinstance(run, str):
            run = self.run(run)
        return SmbFiles(
            self.paths,
            run.model,
            run.forcing,
            keep_forecasts=self.config.retention.forecasts,
        )

    # -------------------------------------------------------------- geometry

    @cached_property
    def bands(self) -> ElevationBands:
        """The glacier's elevation bands (``static/elevation_bands.nc``)."""
        path = self.paths.elevation_bands_file
        if not path.exists():
            raise DataFileError(
                f"{self.glacier_id}: elevation bands not found at {path}; "
                "run `mblm setup` (or store them there) first"
            )
        return ElevationBands.load(path)

    def smb_attrs(self, run: RunConfig) -> dict[str, Any]:
        """Global attributes identifying glacier and run in smb files."""
        attrs = {
            "glacier_id": self.config.id,
            "glacier_name": self.config.name,
            "run": run.key,
            "model": run.model,
            "forcing": run.forcing,
            "kind": run.kind,
        }
        if self.config.rgi7_id:
            attrs["rgi7_id"] = self.config.rgi7_id
        return attrs
