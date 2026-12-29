"""The forcing files of one source for one glacier.

Wraps the generic netCDF helpers with the rules of the concept:

* ``historical_climate.nc`` is extended at every update; new data replaces
  overlapping hours; data failing the sanity checks is rejected before
  anything is written.
* ``future_climate.nc`` is replaced once a day; the previous forecasts are
  kept as dated copies in ``archive/`` (last N).
* daily files are derived from the hourly ones for daily models (complete
  days only).
* data handed to a model must be complete: :meth:`load` enforces this.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from ..exceptions import DataFileError, ForcingError
from ..io.backups import dated_backup, prune_dated
from ..io.netcdf import MergeResult, append_timeseries, open_checked, write_netcdf
from ..io.timeseries import TIME, Coverage, coverage, find_gaps, to_daily, to_index
from ..paths import GlacierPaths
from . import variables as canon
from .fill import FLAG_SUFFIX, INSERTED_FLAGS, flagged_gaps

logger = logging.getLogger(__name__)


class ForcingFiles:
    """File operations for one (glacier, forcing source) pair."""

    def __init__(
        self,
        paths: GlacierPaths,
        source: str,
        *,
        variables: Iterable[str],
        keep_forecasts: int = 5,
        time_step: str = "1h",
    ) -> None:
        self.paths = paths
        self.source = source
        self.variables = canon.check_names(variables)
        self.keep_forecasts = keep_forecasts
        self.time_step = time_step
        self.historical = paths.historical_climate(source)
        self.historical_daily = paths.historical_climate(source, daily=True)
        self.future = paths.future_climate(source)
        self.future_daily = paths.future_climate(source, daily=True)
        self.archive_dir = paths.forcing_archive_dir(source)

    # -------------------------------------------------------------- writing

    def _check_incoming(self, ds: xr.Dataset, what: str) -> list[str]:
        """Refuse unusable data; returns the variables accepted as a
        documented gap (no value at all, every hour flagged as missing)."""
        missing = [v for v in self.variables if v not in ds.data_vars]
        if missing:
            raise ForcingError(f"{self.source}: {what} lacks variable(s) {missing}")
        # a variable without a single value is accepted when the source
        # flagged every hour as not fillable (a documented gap of the source)
        flagged_gap = flagged_gaps(ds, self.variables)
        problems = canon.check_ranges(ds, self.variables, allow_all_nan=flagged_gap)
        if problems:
            raise ForcingError(
                f"{self.source}: {what} rejected by sanity checks: "
                + "; ".join(problems)
            )
        return flagged_gap

    def update_historical(self, ds: xr.Dataset) -> MergeResult:
        """Merge new data into ``historical_climate.nc`` (newest wins). The
        run markers ``model``/``lead`` of hours one piece lacks get their
        "outside the source" values (the flags get 0 by the merge itself)."""
        self._check_incoming(ds, "new historical data")
        result = append_timeseries(
            self.historical,
            canon.apply_attrs(ds),
            required_vars=self.variables,
            int_fill=INSERTED_FLAGS,
        )
        return result

    def replace_future(self, ds: xr.Dataset) -> Path:
        """Replace ``future_climate.nc``, archiving the previous forecast.

        The archived copy is stamped with the first time step of the old
        forecast (its start), e.g. ``future_climate_2026-06-01T000000Z.nc``.
        """
        self._check_incoming(ds, "new forecast")
        if self.future.exists():
            dated_backup(self.future, self.archive_dir, when=self._forecast_start())
            prune_dated(
                self.archive_dir,
                self.future.stem,
                self.future.suffix,
                self.keep_forecasts,
            )
        write_netcdf(canon.apply_attrs(ds), self.future)
        logger.info("%s: forecast replaced (%d steps)", self.source, ds[TIME].size)
        return self.future

    def _forecast_start(self) -> datetime | None:
        """Start of the current forecast as aware UTC datetime (None if unreadable)."""
        try:
            first = to_index(open_checked(self.future))[0]
        except DataFileError as exc:
            logger.warning(
                "%s: cannot read %s (%s); archive copy gets the current time",
                self.source,
                self.future.name,
                exc,
            )
            return None
        return first.tz_localize("UTC").to_pydatetime()

    @property
    def daily_how(self) -> dict[str, str]:
        """Aggregation method per variable for hourly -> daily."""
        return canon.daily_aggregation(self.variables)

    def write_daily(self) -> dict[str, Path]:
        """Derive the daily files from the hourly ones; returns what was written."""
        written: dict[str, Path] = {}
        how = self.daily_how
        for name, hourly, daily in (
            ("historical", self.historical, self.historical_daily),
            ("future", self.future, self.future_daily),
        ):
            if not hourly.exists():
                continue
            ds = open_checked(hourly, required_vars=self.variables)
            if len(to_index(ds)) < 2:
                continue
            # flags and run markers: the day's most uncertain value, not a mean
            markers = [
                v
                for v in ds.data_vars
                if v.endswith(FLAG_SUFFIX) or v in INSERTED_FLAGS
            ]
            ds_daily = to_daily(ds, how={**how, **{v: "max" for v in markers}})
            if ds_daily[TIME].size == 0:
                logger.warning("%s: no complete day in %s", self.source, hourly.name)
                continue
            for v in markers:
                if v in ds_daily and not bool(ds_daily[v].isnull().any()):
                    attrs = dict(ds_daily[v].attrs)
                    ds_daily[v] = ds_daily[v].astype(ds[v].dtype)
                    ds_daily[v].attrs = attrs
            write_netcdf(ds_daily, daily)
            written[name] = daily
        return written

    # -------------------------------------------------------------- reading

    def _open(self, which: str = "historical") -> xr.Dataset | None:
        path = self._path(which)
        return open_checked(path) if path.exists() else None

    def coverage(self, which: str = "historical") -> Coverage | None:
        """Coverage of the hourly historical or future file (None if absent)."""
        ds = self._open(which)
        return coverage(ds, self.time_step) if ds is not None else None

    # ------------------------------------------------------- gaps / backfill
    #
    # Gap policy (docs/architecture.md): the live update always appends the
    # newest data, even when older hours are still missing (e.g. an archive
    # that delivers a day only one day later). The gaps are reported here so
    # that the backfill step can close them, and models only run up to the
    # last hour that is covered without a gap (``complete_until``), never
    # across a hole. An hour whose value of one of the files' variables is
    # missing (a gap the source flagged as not fillable) is a hole as well.

    def _gaps_of(self, ds: xr.Dataset) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
        """Gaps of a loaded file: missing time steps and time steps whose
        value of one of the files' variables is missing."""
        step = pd.Timedelta(self.time_step)
        index = to_index(ds)
        found = list(coverage(ds, self.time_step).gaps)
        bad = np.zeros(index.size, dtype=bool)
        for name in self.variables:
            if name in ds.data_vars and TIME in ds[name].dims:
                missing = ds[name].isnull()
                other = [d for d in missing.dims if d != TIME]
                if other:
                    missing = missing.any(other)
                bad |= np.asarray(missing.values, dtype=bool)
        found += _ranges_of(index[bad], step)
        return _merge_ranges(found, step)

    def gaps(
        self,
        start: pd.Timestamp | str | None = None,
        which: str = "historical",
        until: pd.Timestamp | str | None = None,
    ) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
        """Missing intervals ``(first_missing, last_missing)`` of a file.

        Missing time steps and time steps with a missing value of one of
        the variables count. With ``start`` the file is expected to cover
        from ``start`` on, so a file that begins later reports a leading
        gap as well; with ``until`` it is expected to reach that time step
        (a source without a live feed), so a file that ends earlier reports
        a trailing gap. A missing file is one gap from ``start`` to
        ``until`` (or to ``start``: the caller knows nothing better; or
        from ``until`` to ``until`` without ``start``), no gap at all
        without both.
        """
        step = pd.Timedelta(self.time_step)
        start = pd.Timestamp(start) if start is not None else None
        until = pd.Timestamp(until) if until is not None else None
        ds = self._open(which)
        if ds is None:
            if start is None and until is None:
                return []
            if start is None:
                return [(until, until)]
            return [(start, max(until, start) if until is not None else start)]
        cov = coverage(ds, self.time_step)
        found = self._gaps_of(ds)
        if start is not None and cov.start > start:
            found.append((start, cov.start - step))
        if until is not None and cov.end < until:
            found.append((cov.end + step, until))
        return _merge_ranges(found, step)

    def missing_days(
        self,
        start: pd.Timestamp | str | None = None,
        which: str = "historical",
        until: pd.Timestamp | str | None = None,
    ) -> list[pd.Timestamp]:
        """Days (00:00 UTC) with at least one missing time step, ascending.

        This is the unit an archive backfill works with: it fetches whole
        days and merges them, newest data winning on overlap. ``start`` and
        ``until`` as in :meth:`gaps`.
        """
        days: set[pd.Timestamp] = set()
        for first, last in self.gaps(start, which, until):
            days.update(pd.date_range(first.normalize(), last.normalize(), freq="1D"))
        return sorted(days)

    def complete_until(
        self, start: pd.Timestamp | str, which: str = "historical"
    ) -> pd.Timestamp | None:
        """Last timestamp covered without a gap from ``start`` on.

        ``None`` when ``start`` itself is not covered (or lies in a gap).
        This is the upper bound of what a model may be run with: data after
        the first gap waits until the backfill has closed it.
        """
        start = pd.Timestamp(start)
        ds = self._open(which)
        if ds is None:
            return None
        cov = coverage(ds, self.time_step)
        if cov.start > start or cov.end < start:
            return None
        for first, last in self._gaps_of(ds):
            if last < start:
                continue  # a hole before ``start`` does not matter
            if first <= start:
                return None  # ``start`` itself lies in a hole
            return first - cov.step
        return cov.end

    def _path(self, which: str, *, daily: bool = False) -> Path:
        if which == "historical":
            return self.historical_daily if daily else self.historical
        if which == "future":
            return self.future_daily if daily else self.future
        raise ValueError("which must be 'historical' or 'future'")

    def load(
        self,
        which: str = "historical",
        t0: pd.Timestamp | str | None = None,
        t1: pd.Timestamp | str | None = None,
        *,
        daily: bool = False,
        require_complete: bool = True,
        variables: Iterable[str] | None = None,
    ) -> xr.Dataset:
        """Load a window ``[t0, t1]`` of a forcing file for a model.

        With ``require_complete`` (default) the window must be fully covered
        without gaps, otherwise :class:`ForcingError` (window not covered,
        or missing values of a variable inside it: a gap the source could
        not fill) or :class:`DataFileError` (missing time steps inside it)
        is raised; this is what makes a model run wait instead of running
        on partial input. Holes outside the window do not matter: the file
        may still have gaps before or after the steps a model is run for.
        """
        path = self._path(which, daily=daily)
        names = (
            canon.check_names(variables) if variables is not None else self.variables
        )
        if not path.exists():
            raise ForcingError(f"{self.source}: {path.name} does not exist")
        step = "1D" if daily else self.time_step
        ds = open_checked(path, required_vars=names, step=step)
        t0 = pd.Timestamp(t0) if t0 is not None else None
        t1 = pd.Timestamp(t1) if t1 is not None else None
        index = to_index(ds)
        if require_complete:
            if t0 is not None and index[0] > t0:
                raise ForcingError(
                    f"{self.source}: {path.name} starts {index[0]}, "
                    f"after requested {t0}"
                )
            if t1 is not None and index[-1] < t1:
                raise ForcingError(
                    f"{self.source}: {path.name} ends {index[-1]}, "
                    f"before requested {t1}"
                )
        window = ds.sel({TIME: slice(t0, t1)})
        if window[TIME].size == 0:
            raise ForcingError(
                f"{self.source}: no data in {path.name} for [{t0}, {t1}]"
            )
        if require_complete:
            self._check_window_complete(window, t0, t1, step, path)
            holes = [v for v in names if bool(window[v].isnull().any())]
            if holes:
                raise ForcingError(
                    f"{self.source}: {path.name} has missing values of {holes} in "
                    f"[{t0}, {t1}] (a gap the source could not fill)"
                )
        return window[names]

    def _check_window_complete(
        self,
        window: xr.Dataset,
        t0: pd.Timestamp | None,
        t1: pd.Timestamp | None,
        step: str,
        path: Path,
    ) -> None:
        """Raise :class:`DataFileError` if ``[t0, t1]`` has missing time steps.

        Besides holes between the timestamps of ``window`` this catches a
        missing ``t0`` or ``t1`` itself (the slice silently starts or ends at
        the next available step).
        """
        index = to_index(window)
        step_td = pd.Timedelta(step)
        holes: list[tuple[pd.Timestamp, pd.Timestamp]] = []
        if t0 is not None and index[0] - t0 >= step_td:
            holes.append((t0, index[0] - step_td))
        holes += find_gaps(index, step_td)
        if t1 is not None and t1 - index[-1] >= step_td:
            holes.append((index[-1] + step_td, t1))
        if holes:
            shown = ", ".join(f"{a} to {b}" for a, b in holes[:3])
            more = f" (+{len(holes) - 3} more)" if len(holes) > 3 else ""
            raise DataFileError(
                f"{self.source}: {path.name} has missing time steps in the "
                f"requested window: {shown}{more}"
            )


def _ranges_of(
    stamps: pd.DatetimeIndex, step: pd.Timedelta
) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """Consecutive time steps of ``stamps`` grouped into ``(first, last)``."""
    out: list[tuple[pd.Timestamp, pd.Timestamp]] = []
    for stamp in stamps:
        if out and stamp - out[-1][1] == step:
            out[-1] = (out[-1][0], stamp)
        else:
            out.append((stamp, stamp))
    return out


def _merge_ranges(
    ranges: list[tuple[pd.Timestamp, pd.Timestamp]], step: pd.Timedelta
) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """Sorted ranges with overlapping and adjacent ones joined."""
    out: list[tuple[pd.Timestamp, pd.Timestamp]] = []
    for first, last in sorted(ranges):
        if out and first <= out[-1][1] + step:
            out[-1] = (out[-1][0], max(out[-1][1], last))
        else:
            out.append((first, last))
    return out
