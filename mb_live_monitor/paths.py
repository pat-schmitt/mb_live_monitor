"""Location of every file the monitor reads or writes for one glacier.

All runtime data lives outside the repository under one data directory
(``--data-dir`` or the environment variable :data:`DATA_DIR_ENV`)::

    <data_dir>/<glacier_id>/
        glacier.yml
        static/                      elevation bands, OGGM glacier directory
        forcing/<source>/            historical_climate.nc, future_climate.nc, ...
        runs/<model>__<source>/      calibration/, state/, workdir/, smb/
        logs/
        status.json

Every component is validated to be a plain directory name, so a bad config
can never write outside the glacier directory.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from .config import GlacierConfig, run_key
from .exceptions import ConfigError

#: environment variable holding the data directory
DATA_DIR_ENV = "MBLM_DATA_DIR"

_COMPONENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def resolve_data_dir(data_dir: str | Path | None = None) -> Path:
    """Return the data directory from the argument or the environment."""
    if data_dir is not None:
        return Path(data_dir).expanduser().resolve()
    value = os.environ.get(DATA_DIR_ENV)
    if value:
        return Path(value).expanduser().resolve()
    raise ConfigError(
        f"No data directory given: pass --data-dir or set {DATA_DIR_ENV}."
    )


def _component(name: str, what: str) -> str:
    if not _COMPONENT_RE.match(name) or name in {".", ".."}:
        raise ConfigError(f"{what} {name!r} is not a valid directory name")
    return name


@dataclass(frozen=True)
class GlacierPaths:
    """All paths of one glacier, derived from the data directory and its id."""

    data_dir: Path
    glacier_id: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "data_dir", Path(self.data_dir))
        _component(self.glacier_id, "glacier id")

    @classmethod
    def for_config(
        cls, config: GlacierConfig, data_dir: str | Path | None = None
    ) -> GlacierPaths:
        return cls(resolve_data_dir(data_dir), config.id)

    # -------------------------------------------------------------- top level

    @property
    def root(self) -> Path:
        return self.data_dir / self.glacier_id

    @property
    def config_file(self) -> Path:
        return self.root / "glacier.yml"

    @property
    def static_dir(self) -> Path:
        return self.root / "static"

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    @property
    def status_file(self) -> Path:
        return self.root / "status.json"

    @property
    def default_output_dir(self) -> Path:
        return self.root / "figures"

    @property
    def elevation_bands_file(self) -> Path:
        return self.static_dir / "elevation_bands.nc"

    @property
    def oggm_dir(self) -> Path:
        """Preprocessed OGGM glacier directories (``<rgi id>/`` + archive)."""
        return self.static_dir / "oggm"

    # ---------------------------------------------------------------- forcing

    def forcing_dir(self, source: str) -> Path:
        return self.root / "forcing" / _component(source, "forcing source")

    def historical_climate(self, source: str, *, daily: bool = False) -> Path:
        name = "historical_climate_daily.nc" if daily else "historical_climate.nc"
        return self.forcing_dir(source) / name

    def future_climate(self, source: str, *, daily: bool = False) -> Path:
        name = "future_climate_daily.nc" if daily else "future_climate.nc"
        return self.forcing_dir(source) / name

    def forcing_archive_dir(self, source: str) -> Path:
        return self.forcing_dir(source) / "archive"

    # ------------------------------------------------------------------- runs

    def run_dir(self, model: str, forcing: str) -> Path:
        key = run_key(_component(model, "model"), _component(forcing, "forcing source"))
        return self.root / "runs" / key

    def calibration_dir(self, model: str, forcing: str) -> Path:
        return self.run_dir(model, forcing) / "calibration"

    def state_dir(self, model: str, forcing: str) -> Path:
        return self.run_dir(model, forcing) / "state"

    def workdir(self, model: str, forcing: str) -> Path:
        return self.run_dir(model, forcing) / "workdir"

    def smb_dir(self, model: str, forcing: str) -> Path:
        return self.run_dir(model, forcing) / "smb"

    def historical_smb(self, model: str, forcing: str) -> Path:
        return self.smb_dir(model, forcing) / "historical_smb.nc"

    def future_smb(self, model: str, forcing: str) -> Path:
        return self.smb_dir(model, forcing) / "future_smb.nc"

    def smb_archive_dir(self, model: str, forcing: str) -> Path:
        return self.smb_dir(model, forcing) / "archive"

    # ------------------------------------------------------------------ setup

    def ensure(self, config: GlacierConfig | None = None) -> list[Path]:
        """Create the directory tree; with ``config`` also per source and run.

        Returns the directories that were created.
        """
        wanted = [self.root, self.static_dir, self.logs_dir]
        if config is not None:
            if config.id != self.glacier_id:
                raise ConfigError(
                    f"config id {config.id!r} does not match "
                    f"glacier id {self.glacier_id!r}"
                )
            for source in config.forcing:
                wanted += [self.forcing_dir(source), self.forcing_archive_dir(source)]
            for run in config.runs:
                wanted += [
                    self.calibration_dir(run.model, run.forcing),
                    self.state_dir(run.model, run.forcing),
                    self.workdir(run.model, run.forcing),
                    self.smb_archive_dir(run.model, run.forcing),
                ]
        created = []
        for directory in wanted:
            if not directory.exists():
                directory.mkdir(parents=True)
                created.append(directory)
        return created
