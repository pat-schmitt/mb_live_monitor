"""Interface every importer implements."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, ClassVar

import pandas as pd
import xarray as xr

from ..config import GlacierConfig, ImportSourceConfig, RunConfig
from ..exceptions import ConfigError
from ..io.timeseries import utc_now
from ..paths import GlacierPaths
from ..smb import check_smb


class ResultImporter(ABC):
    """Base class of importers; subclasses register with the registry."""

    #: unique name, used as ``source.importer`` in ``glacier.yml``
    name: ClassVar[str]
    #: optional-dependency extra providing the importer (None = base install)
    extra: ClassVar[str | None] = None
    description: ClassVar[str] = ""
    #: step of the imported output (``"1D"``, ``"MS"``, ...), used when the
    #: data carries no ``time_bnds``; importers may override per instance
    time_step: ClassVar[str] = "1D"

    def __init__(
        self, run: RunConfig, glacier: GlacierConfig, paths: GlacierPaths
    ) -> None:
        if not run.imported or run.source is None:
            raise ConfigError(f"run {run.key!r} is not an imported run")
        if run.source.importer != self.name:
            raise ConfigError(
                f"run {run.key!r} is configured for importer "
                f"{run.source.importer!r}, but this class is {self.name!r}"
            )
        self.run_config = run
        self.glacier = glacier
        self.paths = paths
        self.source: ImportSourceConfig = run.source
        self.options: dict[str, Any] = dict(run.source.options)

    # ---------------------------------------------------------- locations

    @property
    def run_key(self) -> str:
        return self.run_config.key

    @property
    def workdir(self) -> Path:
        return self.paths.workdir(self.run_config.model, self.run_config.forcing)

    @property
    def cache_dir(self) -> Path:
        return self.workdir / "cache"

    # ---------------------------------------------------------- interface

    @abstractmethod
    def fetch(
        self, t0: pd.Timestamp | None = None, t1: pd.Timestamp | None = None
    ) -> xr.Dataset:
        """Output for ``[t0, t1]`` (bounds optional) in the smb format.

        Returning more than asked for is fine; the caller merges by time.
        Raise :class:`~mb_live_monitor.exceptions.ForcingError` or
        :class:`~mb_live_monitor.exceptions.DataFileError` when the
        provider's data cannot be obtained or converted.
        """

    # ------------------------------------------------------------ helpers

    def check_output(self, ds: xr.Dataset) -> xr.Dataset:
        """Validate ``ds`` against the smb format and add provenance attributes."""
        check_smb(ds, source=f"{self.run_key}: imported data")
        ds.attrs.setdefault("provider", self.options.get("provider", ""))
        ds.attrs["importer"] = self.name
        ds.attrs["fetched_at"] = utc_now().isoformat(timespec="seconds")
        if self.source.url:
            ds.attrs["source_url"] = self.source.url
        if self.source.path:
            ds.attrs["source_path"] = self.source.path.name
        return ds
