"""Interface every forcing source implements.

A source delivers hourly (or coarser) time series of canonical variables
(:mod:`.variables`) for one grid point near a glacier. Three kinds of data
are distinguished, matching the daily cycle:

* ``fetch_latest``: the newest analysis plus a few hours of short-range
  forecast, used to extend ``historical_climate.nc``;
* ``fetch_forecast``: the multi-day forecast, replaced every day;
* ``fetch_archive``: a historical period, for calibration and backfill.

Sources are optional extras; their modules must import heavy dependencies
through :func:`mb_live_monitor.optional.require`.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

import pandas as pd
import xarray as xr

from ..config import ForcingConfig
from ..exceptions import ForcingError
from ..io.netcdf import validate_timeseries
from ..io.timeseries import infer_step, to_index
from . import variables as canon

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GridPoint:
    """The model grid cell selected for a glacier."""

    lat: float
    lon: float
    #: surface height of the cell in the model (m)
    height: float
    #: source specific cell identifier (index, (i, j), ...)
    index: Any = None
    #: distance between requested and selected point (m), if known
    distance_m: float | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def as_attrs(self) -> dict[str, Any]:
        """netCDF attributes describing the point (OGGM-like ``ref_*`` names)."""
        attrs: dict[str, Any] = {
            "ref_lat": float(self.lat),
            "ref_lon": float(self.lon),
            "ref_hgt": float(self.height),
        }
        if self.index is not None:
            attrs["ref_index"] = str(self.index)
        if self.distance_m is not None:
            attrs["ref_distance_m"] = float(self.distance_m)
        return attrs


class ForcingSource(ABC):
    """Base class of forcing sources; subclasses register with the registry."""

    #: unique name, also used in ``glacier.yml`` and directory names
    name: ClassVar[str]
    #: optional-dependency extra providing this source (None = base install)
    extra: ClassVar[str | None] = None
    description: ClassVar[str] = ""
    #: canonical variables the source can deliver
    variables_available: ClassVar[frozenset[str]] = frozenset()
    #: native time step of the delivered data
    time_step: ClassVar[str] = "1h"
    #: typical delay between valid time and availability
    latency: ClassVar[str] = "2h"
    supports_forecast: ClassVar[bool] = False
    supports_archive: ClassVar[bool] = False
    #: UTC times suggested for ``schedule`` in ``glacier.yml``
    default_schedule: ClassVar[tuple[str, ...]] = ()
    #: how far back (hours) a live update asks again for hours of the file
    #: that are missing or flagged (filled from a stored forecast): the
    #: time the provider keeps the runs that could still improve them
    refetch_hours: ClassVar[int] = 48
    #: the options the source reads; others are reported as probable typos
    #: (empty = no check)
    known_options: ClassVar[frozenset[str]] = frozenset()

    def __init__(
        self, config: ForcingConfig | None = None, *, cache_dir: Path | None = None
    ) -> None:
        self.config = config or ForcingConfig()
        self.options: dict[str, Any] = dict(self.config.options)
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        if self.known_options:
            unknown = sorted(set(self.options) - self.known_options)
            if unknown:
                logger.warning(
                    "%s: unknown option(s) %s are ignored (known: %s)",
                    self.name,
                    unknown,
                    ", ".join(sorted(self.known_options)),
                )

    # -------------------------------------------------------------- options

    def int_option(self, key: str, default: int, *, minimum: int | None = None) -> int:
        """An integer option (strings of digits accepted, booleans refused)."""
        value = self.options.get(key, default)
        if isinstance(value, bool) or not str(value).strip().lstrip("-").isdigit():
            raise ForcingError(f"option {key!r} needs a whole number, not {value!r}")
        number = int(value)
        if minimum is not None and number < minimum:
            raise ForcingError(f"option {key!r} must be at least {minimum}")
        return number

    def float_option(
        self,
        key: str,
        default: float | None,
        *,
        minimum: float | None = None,
        exclusive: bool = False,
    ) -> float | None:
        """A number option (None when unset and no default).

        With ``minimum`` smaller values are refused; ``exclusive`` refuses
        the minimum itself (e.g. a timeout that must be positive).
        """
        value = self.options.get(key, default)
        if value is None or value == "":
            return None
        try:
            if isinstance(value, bool):
                raise ValueError
            number = float(value)
        except (TypeError, ValueError):
            raise ForcingError(
                f"option {key!r} needs a number, not {value!r}"
            ) from None
        if minimum is not None and (
            number < minimum or (exclusive and number == minimum)
        ):
            bound = f"greater than {minimum}" if exclusive else f"at least {minimum}"
            raise ForcingError(f"option {key!r} must be {bound}, not {value!r}")
        return number

    def bool_option(self, key: str, default: bool) -> bool:
        """A true/false option (``yes``/``no``/``on``/``off``/``1``/``0`` too)."""
        value = self.options.get(key, default)
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("true", "yes", "on", "1"):
            return True
        if text in ("false", "no", "off", "0"):
            return False
        raise ForcingError(f"option {key!r} needs true or false, not {value!r}")

    def str_option(self, key: str, default: str, *, choices: Iterable[str] = ()) -> str:
        """A text option, optionally restricted to ``choices``."""
        value = str(self.options.get(key, default))
        allowed = list(choices)
        if allowed and value not in allowed:
            raise ForcingError(
                f"option {key!r} must be one of {', '.join(allowed)}, not {value!r}"
            )
        return value

    @property
    def archive_start(self) -> pd.Timestamp | None:
        """First hour :meth:`fetch_archive` can provide; None when unknown.
        The backfill does not ask for days before it."""
        return None

    # ------------------------------------------------------------ interface

    @abstractmethod
    def grid_point(self, lat: float, lon: float) -> GridPoint:
        """Select (and cache) the grid cell nearest to ``lat, lon``."""

    @abstractmethod
    def fetch_latest(
        self,
        point: GridPoint,
        variables: Iterable[str],
        *,
        since: pd.Timestamp | None = None,
    ) -> xr.Dataset:
        """Newest data from ``since`` (or the source's default look-back)."""

    def fetch_forecast(
        self,
        point: GridPoint,
        variables: Iterable[str],
        *,
        horizon: pd.Timedelta | str = "5D",
    ) -> xr.Dataset:
        """Multi-day forecast starting at the newest run."""
        raise ForcingError(f"forcing source {self.name!r} provides no forecast")

    def fetch_archive(
        self,
        point: GridPoint,
        variables: Iterable[str],
        t0: pd.Timestamp | str,
        t1: pd.Timestamp | str,
    ) -> xr.Dataset:
        """Historical data for ``[t0, t1]``."""
        raise ForcingError(f"forcing source {self.name!r} provides no archive")

    # -------------------------------------------------------------- helpers

    def check_variables(self, variables: Iterable[str]) -> list[str]:
        """Validate requested canonical names against ``variables_available``."""
        names = canon.check_names(variables)
        unavailable = [n for n in names if n not in self.variables_available]
        if unavailable:
            raise ForcingError(
                f"forcing source {self.name!r} cannot deliver {unavailable}; "
                f"available: {sorted(self.variables_available)}"
            )
        return names

    @classmethod
    def check_output(
        cls,
        ds: xr.Dataset,
        variables: Iterable[str],
        *,
        what: str = "fetched data",
        allow_all_nan: Iterable[str] = (),
        gaps_ok: bool = False,
    ) -> xr.Dataset:
        """Validate a dataset returned by a fetch method.

        Checks the time axis, presence of the requested canonical variables,
        the native time step and the plausible ranges; sets the canonical
        attributes. Returns ``ds``. Variables in ``allow_all_nan`` may be
        entirely missing in the window (a documented gap of the source).
        With ``gaps_ok`` the steps may be skipped (a source that leaves
        out the hours it cannot deliver); the spacing then only has to be
        a multiple of the native step.
        """
        names = canon.check_names(variables)
        nan_ok = [n for n in names if n in set(allow_all_nan)]
        absent = [n for n in nan_ok if n not in ds.data_vars]
        if absent:
            raise ForcingError(f"{cls.name}: {what} lacks variable(s) {absent}")
        validate_timeseries(
            ds,
            required_vars=[n for n in names if n not in nan_ok],
            source=f"{cls.name}: {what}",
        )
        index = to_index(ds)
        if len(index) > 1:
            step = infer_step(index)
            expected = pd.Timedelta(cls.time_step)
            if gaps_ok:
                # the spacing is the native step or a multiple of it (a hole)
                diffs = pd.TimedeltaIndex(index[1:] - index[:-1])
                wrong = step < expected or any(
                    d % expected != pd.Timedelta(0) for d in diffs
                )
            else:
                wrong = step != expected
            if wrong:
                raise ForcingError(
                    f"{cls.name}: {what} has time step {step}, expected {cls.time_step}"
                )
        problems = canon.check_ranges(ds, names, allow_all_nan=nan_ok)
        if problems:
            joined = "; ".join(problems)
            raise ForcingError(f"{cls.name}: {what} failed sanity checks: {joined}")
        return canon.apply_attrs(ds)
