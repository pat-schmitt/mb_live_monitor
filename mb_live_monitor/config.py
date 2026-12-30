"""Glacier configuration (``glacier.yml``).

One YAML file per glacier describes everything the monitor needs: location,
elevation bands, the forcing sources with their download schedules, the
(model, forcing) combinations to run, retention and output settings.
Validation is done with pydantic so mistakes are reported with the field
name and the reason.

``${VAR}`` and ``${VAR:-default}`` in string values are expanded from the
environment, which keeps machine-specific values (output folders, health
check URLs) out of the file and out of the repository.

Example::

    id: RGI60-11.00897
    name: Hintereisferner
    lat: 46.80
    lon: 10.76
    forcing:
      icon_ogd: {forecast_at: "02:30"}   # schedule: the source's default times
    runs:
      - {model: oggm, forcing: icon_ogd}
"""

from __future__ import annotations

import logging
import os
import re
from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from .exceptions import ConfigError

_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def expand_env(value: Any) -> Any:
    """Recursively expand ``${VAR}`` / ``${VAR:-default}`` in strings.

    Raises :class:`ConfigError` for a variable that is unset and has no
    default.
    """
    if isinstance(value, str):

        def _sub(match: re.Match[str]) -> str:
            name, default = match.group(1), match.group(2)
            if name in os.environ:
                return os.environ[name]
            if default is not None:
                return default
            raise ConfigError(
                f"Environment variable {name!r} is referenced in the "
                "configuration but not set (use ${" + name + ":-default} "
                "to provide a default)."
            )

        return _ENV_RE.sub(_sub, value)
    if isinstance(value, dict):
        return {k: expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_env(v) for v in value]
    return value


def _validate_time(value: str) -> str:
    if not _TIME_RE.match(value):
        raise ValueError(f"{value!r} is not a time of day in HH:MM (UTC)")
    return value


class _Strict(BaseModel):
    """Base model: unknown keys are errors (typos must not pass silently)."""

    model_config = ConfigDict(extra="forbid")


class ForcingConfig(_Strict):
    """Settings of one forcing source for one glacier."""

    #: UTC times (``HH:MM``) at which the source is updated; empty: the
    #: source's ``default_schedule`` (filled in when the glacier loads)
    schedule: list[str] = Field(default_factory=list)
    #: UTC time at which the multi-day forecast is fetched (live sources)
    forecast_at: str | None = None
    #: ``live`` sources feed the daily run, ``backfill`` sources fill gaps
    role: Literal["live", "backfill"] = "live"
    #: for backfill sources: run the backfill every N days (None = on demand)
    backfill_interval_days: int | None = Field(default=None, ge=1)
    #: first day the historical file should cover; the backfill fills
    #: everything missing from here on (None = only holes inside the file)
    start: date | None = None
    #: source specific options, validated by the source itself
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("schedule")
    @classmethod
    def _check_schedule(cls, value: list[str]) -> list[str]:
        times = [_validate_time(v) for v in value]
        if len(set(times)) != len(times):
            raise ValueError("schedule contains duplicate times")
        return sorted(times)

    @field_validator("forecast_at")
    @classmethod
    def _check_forecast_at(cls, value: str | None) -> str | None:
        return None if value is None else _validate_time(value)


class ImportSourceConfig(_Strict):
    """Where an imported run gets its finished output from."""

    #: name of the importer plugin (``mblm importers list``)
    importer: str = Field(min_length=1)
    url: str | None = None
    path: Path | None = None
    #: importer specific options (variable renames, ...)
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("importer")
    @classmethod
    def _check_importer(cls, value: str) -> str:
        return _check_component_name(value)

    @field_validator("url", "path", mode="before")
    @classmethod
    def _empty_is_none(cls, value: Any) -> Any:
        return None if value == "" else value


class RunConfig(_Strict):
    """One run: a (model, forcing) combination computed here, or imported.

    For ``kind: imported`` the model and forcing names are labels only (they
    name the run directory and the figure legend); the output comes from
    ``source`` and nothing is computed.
    """

    model: str = Field(min_length=1)
    forcing: str = Field(min_length=1)
    kind: Literal["computed", "imported"] = "computed"
    #: for imported runs: where the output comes from
    source: ImportSourceConfig | None = None
    #: model specific options, validated by the model itself
    options: dict[str, Any] = Field(default_factory=dict)
    #: optional interpreter for this run (a different environment, e.g. a
    #: model whose dependencies conflict with the others); default: the
    #: interpreter running the pipeline
    python: Path | None = None

    @field_validator("model", "forcing")
    @classmethod
    def _check_name(cls, value: str) -> str:
        return _check_component_name(value)

    @field_validator("python", mode="before")
    @classmethod
    def _empty_python_is_none(cls, value: Any) -> Any:
        return None if value == "" else value

    @model_validator(mode="after")
    def _check_kind(self) -> RunConfig:
        if self.kind == "imported" and self.source is None:
            raise ValueError(f"run {self.key!r} is imported but has no 'source'")
        if self.kind == "computed" and self.source is not None:
            raise ValueError(
                f"run {self.key!r} has a 'source' but is not 'kind: imported'"
            )
        return self

    @property
    def imported(self) -> bool:
        return self.kind == "imported"

    @property
    def key(self) -> str:
        """Directory-safe identifier, e.g. ``oggm__icon_ogd``."""
        return run_key(self.model, self.forcing)


#: separator between model and forcing name in a run key. Two underscores
#: because names themselves use single ones (``icon_ogd``), so the key can be
#: split back unambiguously; names must therefore not contain ``__``.
RUN_KEY_SEPARATOR = "__"


def _check_component_name(value: str) -> str:
    if not _ID_RE.match(value):
        raise ValueError(f"name {value!r} is not directory-safe")
    if RUN_KEY_SEPARATOR in value:
        raise ValueError(
            f"name {value!r} must not contain {RUN_KEY_SEPARATOR!r} "
            "(reserved as separator in run keys)"
        )
    return value


def run_key(model: str, forcing: str) -> str:
    """Return the identifier of a (model, forcing) run, e.g. ``oggm__icon_ogd``."""
    return f"{model}{RUN_KEY_SEPARATOR}{forcing}"


def split_run_key(key: str) -> tuple[str, str]:
    """Inverse of :func:`run_key`."""
    model, sep, forcing = key.partition(RUN_KEY_SEPARATOR)
    if not sep or not model or not forcing:
        raise ValueError(f"{key!r} is not a run key of the form <model>__<forcing>")
    return model, forcing


class ElevationBandsConfig(_Strict):
    """How the static elevation bands are obtained.

    ``oggm_cluster``: the glacier's preprocessed OGGM directory is fetched
    from the OGGM data server (or taken from ``path``) and the bands are
    binned here from its DEM and glacier mask with ``band_height``.
    ``oggm``: same directory, but OGGM's own ``elevation_band_flowline.csv``
    is used as is. ``file``: a ready bands file at ``path`` (netCDF written
    by ``ElevationBands.save`` or an OGGM band table).
    """

    source: Literal["oggm_cluster", "oggm", "file"] = "oggm_cluster"
    band_height: float = Field(default=30.0, gt=0)
    #: ``file``: the bands file; ``oggm_cluster``/``oggm``: an OGGM glacier
    #: directory already on disk (nothing is downloaded then)
    path: Path | None = None
    #: RGI id of the preprocessed directory; default: the glacier ``id``
    rgi_id: str | None = None
    #: base URL of the preprocessed directories (default: OGGM's current
    #: default set); ``border`` and ``level`` select the subdirectory
    url: str | None = None
    border: int = Field(default=80, ge=10)
    level: int = Field(default=3, ge=1, le=5)

    @field_validator("url", "rgi_id", mode="before")
    @classmethod
    def _empty_is_none(cls, value: Any) -> Any:
        return None if value == "" else value

    @model_validator(mode="after")
    def _check_path(self) -> ElevationBandsConfig:
        if self.source == "file" and self.path is None:
            raise ValueError("elevation_bands.path is required for source 'file'")
        return self


class RetentionConfig(_Strict):
    """How many dated copies to keep."""

    states: int = Field(default=5, ge=1)
    forecasts: int = Field(default=5, ge=0)


class FiguresConfig(_Strict):
    """Settings of the figures (``visualization/``)."""

    #: month in which the hydrological year starts (10 = October; 1 = calendar)
    hydro_year_start_month: int = Field(default=10, ge=1, le=12)
    #: length of the "recent" figure in days
    recent_days: int = Field(default=90, ge=1)
    #: ``cdn``: HTML pages load plotly.js from the CDN (small files);
    #: ``inline``: the library is embedded (works offline, several MB)
    plotlyjs: Literal["cdn", "inline"] = "cdn"


class GlacierConfig(_Strict):
    """Complete configuration of one glacier."""

    id: str
    name: str = Field(min_length=1)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    #: RGI 7 id of the glacier (imported output and newer models use it);
    #: ``id`` stays the RGI 6 id used by the website
    rgi7_id: str | None = None
    elevation_bands: ElevationBandsConfig = Field(default_factory=ElevationBandsConfig)
    #: forcing sources; may be empty when every run is imported
    forcing: dict[str, ForcingConfig] = Field(default_factory=dict)
    runs: list[RunConfig] = Field(min_length=1)
    retention: RetentionConfig = Field(default_factory=RetentionConfig)
    figures: FiguresConfig = Field(default_factory=FiguresConfig)
    #: where the figures are published (copied atomically after every
    #: daily run), e.g. a web folder; None = they stay in <data dir>/figures
    output_dir: Path | None = None
    #: optional health check ping URL; keep it in an environment variable
    healthcheck_url: str | None = None
    #: UTC time of the daily model run; default: 30 min after the first
    #: update of a live forcing source (see :attr:`daily_run_time`)
    daily_run_at: str | None = None

    @field_validator("daily_run_at")
    @classmethod
    def _check_daily_run_at(cls, value: str | None) -> str | None:
        return None if value is None else _validate_time(value)

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        if not _ID_RE.match(value):
            raise ValueError(
                f"id {value!r} must only contain letters, digits, '.', '_' and '-' "
                "(it is used as a directory name)"
            )
        return value

    @field_validator("forcing")
    @classmethod
    def _check_forcing_names(cls, value: dict[str, ForcingConfig]) -> dict:
        for name in value:
            _check_component_name(name)
        return value

    @field_validator("output_dir", "healthcheck_url", "rgi7_id", mode="before")
    @classmethod
    def _empty_is_none(cls, value: Any) -> Any:
        return None if value == "" else value

    @field_validator("rgi7_id")
    @classmethod
    def _check_rgi7_id(cls, value: str | None) -> str | None:
        if value is not None and not _ID_RE.match(value):
            raise ValueError(f"rgi7_id {value!r} is not a valid identifier")
        return value

    @model_validator(mode="after")
    def _check_runs(self) -> GlacierConfig:
        keys: set[str] = set()
        for run in self.runs:
            if not run.imported and run.forcing not in self.forcing:
                raise ValueError(
                    f"run {run.key!r} references forcing {run.forcing!r}, which is "
                    f"not defined under 'forcing' ({', '.join(self.forcing)})"
                )
            if run.key in keys:
                raise ValueError(f"run {run.key!r} is listed twice")
            keys.add(run.key)
        if self.computed_runs and not self.live_forcing:
            raise ValueError(
                "at least one forcing source with role 'live' is required "
                "for computed runs"
            )
        return self

    @model_validator(mode="after")
    def _default_schedules(self) -> GlacierConfig:
        """A source without ``schedule`` runs at its plugin's default times.

        The plugin is looked up here so that every reader of the schedule
        (cron rendering, the forecast slot, the daily run time) sees the
        same list. A source that cannot be loaded keeps the empty list.
        """
        from .forcing.registry import get_source

        for name, source in self.forcing.items():
            if source.schedule:
                continue
            try:
                default = sorted(
                    _validate_time(t) for t in get_source(name).default_schedule
                )
            except Exception as exc:  # not installed or broken
                logging.getLogger(__name__).warning(
                    "forcing source %r: no schedule configured and its default "
                    "could not be read (%s); the crontab will have no line for it",
                    name,
                    exc,
                )
                continue
            source.schedule = default
        return self

    @property
    def run_keys(self) -> list[str]:
        return [run.key for run in self.runs]

    @property
    def computed_runs(self) -> list[RunConfig]:
        return [run for run in self.runs if not run.imported]

    @property
    def imported_runs(self) -> list[RunConfig]:
        return [run for run in self.runs if run.imported]

    def run(self, key: str) -> RunConfig:
        """The run with ``key`` (``<model>__<forcing>``)."""
        for run in self.runs:
            if run.key == key:
                return run
        raise ConfigError(
            f"unknown run {key!r}; configured: {', '.join(self.run_keys)}"
        )

    @property
    def live_forcing(self) -> list[str]:
        """Names of the forcing sources with role ``live``."""
        return [n for n, f in self.forcing.items() if f.role == "live"]

    @property
    def daily_run_time(self) -> str:
        """UTC time (``HH:MM``) of the daily model run.

        ``daily_run_at`` if set, otherwise 30 minutes after the earliest
        scheduled update of a live forcing source (``04:00`` if none has a
        schedule).
        """
        if self.daily_run_at is not None:
            return self.daily_run_at
        times = sorted(t for n in self.live_forcing for t in self.forcing[n].schedule)
        if not times:
            return "04:00"
        hour, minute = (int(x) for x in times[0].split(":"))
        minute += 30
        hour = (hour + minute // 60) % 24
        return f"{hour:02d}:{minute % 60:02d}"

    # ------------------------------------------------------------------ loading

    @classmethod
    def from_dict(
        cls, data: dict[str, Any], *, source: str = "<dict>"
    ) -> GlacierConfig:
        """Build a configuration from a mapping (after environment expansion)."""
        if not isinstance(data, dict):
            raise ConfigError(
                f"{source}: top level must be a mapping, got {type(data).__name__}"
            )
        try:
            return cls.model_validate(expand_env(data))
        except ValidationError as exc:
            raise ConfigError(f"{source}: invalid configuration\n{exc}") from exc

    @classmethod
    def from_yaml(cls, path: str | Path) -> GlacierConfig:
        """Load and validate a ``glacier.yml`` file."""
        path = Path(path)
        if not path.is_file():
            raise ConfigError(f"Configuration file not found: {path}")
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ConfigError(f"{path}: not valid YAML\n{exc}") from exc
        if data is None:
            raise ConfigError(f"{path}: file is empty")
        return cls.from_dict(data, source=str(path))


def load_glacier_config(path: str | Path) -> GlacierConfig:
    """Convenience wrapper around :meth:`GlacierConfig.from_yaml`."""
    return GlacierConfig.from_yaml(path)
