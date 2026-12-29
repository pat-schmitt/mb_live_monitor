"""Time series helpers: steps, gaps, coverage, hourly to daily aggregation.

Conventions (see docs/architecture.md): all timestamps are UTC and naive;
accumulated or averaged quantities are labelled at the **start** of their
interval, so the value at 2026-01-01 00:00 of an hourly file covers
00:00-01:00 and the value at 2026-01-01 of a daily file covers that whole
day.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

import numpy as np
import pandas as pd
import xarray as xr

from ..exceptions import DataFileError

#: suffix of the integer flag variable that accompanies a filled variable
#: (``tas`` -> ``tas_filled``); the file helpers recognise flagged data by it
FLAG_SUFFIX = "_filled"

TIME = "time"

#: how to aggregate the accumulated canonical variables from hourly to daily
#: (everything else defaults to the mean; see forcing/variables.py)
DEFAULT_AGGREGATION: dict[str, str] = {"pr": "sum", "prsn": "sum"}


def utc_now() -> pd.Timestamp:
    """Current time as a naive UTC timestamp (the convention of all files)."""
    return pd.Timestamp(datetime.now(UTC)).tz_localize(None)


def to_index(
    obj: xr.Dataset | xr.DataArray | pd.DatetimeIndex | np.ndarray,
) -> pd.DatetimeIndex:
    """Return the time coordinate of ``obj`` as a :class:`pandas.DatetimeIndex`."""
    if isinstance(obj, (xr.Dataset, xr.DataArray)):
        if TIME not in obj.coords:
            raise DataFileError("no 'time' coordinate")
        obj = obj[TIME].values
    index = pd.DatetimeIndex(obj)
    if index.tz is not None:
        index = index.tz_convert("UTC").tz_localize(None)
    return index


Step = pd.Timedelta | pd.DateOffset


def to_offset(step: str | Step) -> Step:
    """A step as :class:`pandas.Timedelta` (``"1h"``, ``"1D"``) or, for
    calendar steps (``"MS"`` months, ``"YS"`` years), as a pandas offset."""
    if isinstance(step, (pd.Timedelta, pd.DateOffset)):
        return step
    try:
        return pd.Timedelta(step)
    except ValueError:
        try:
            return pd.tseries.frequencies.to_offset(step)
        except ValueError as exc:
            raise DataFileError(f"unknown time step {step!r}") from exc


def add_step(when: pd.Timestamp, step: str | Step, n: int = 1) -> pd.Timestamp:
    """``when`` plus ``n`` steps (``n`` may be negative)."""
    return pd.Timestamp(when) + n * to_offset(step)


def floor_step(when: pd.Timestamp, step: str | Step) -> pd.Timestamp:
    """Start of the step interval containing ``when``."""
    when = pd.Timestamp(when)
    offset = to_offset(step)
    if isinstance(offset, pd.Timedelta):
        return when.floor(offset)
    # calendar offsets keep the time of day on rollback: work on the date
    return offset.rollback(when.normalize())


def ceil_step(when: pd.Timestamp, step: str | Step) -> pd.Timestamp:
    """``when`` if it is on a step boundary, else the next boundary."""
    when = pd.Timestamp(when)
    offset = to_offset(step)
    if isinstance(offset, pd.Timedelta):
        return when.ceil(offset)
    day = when.normalize()
    boundary = offset.rollforward(day)
    if boundary == day and when != day:
        boundary = add_step(day, offset)
    return boundary


def infer_step(index: pd.DatetimeIndex) -> pd.Timedelta:
    """Return the time step of a (possibly gappy) regular index.

    The step is the smallest positive difference between consecutive
    timestamps, so gaps do not change the result.
    """
    index = to_index(index)
    if len(index) < 2:
        raise DataFileError("need at least two timestamps to infer the time step")
    diffs = np.diff(index.values.astype("datetime64[ns]"))
    positive = diffs[diffs > np.timedelta64(0)]
    if positive.size == 0:
        raise DataFileError("timestamps are not increasing")
    return pd.Timedelta(positive.min())


def find_gaps(
    index: pd.DatetimeIndex, step: pd.Timedelta | str | None = None
) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """Return the missing intervals as ``(first_missing, last_missing)`` pairs."""
    index = to_index(index)
    if len(index) < 2:
        return []
    step = pd.Timedelta(step) if step is not None else infer_step(index)
    gaps = []
    for previous, current in zip(index[:-1], index[1:], strict=True):
        if current - previous > step:
            gaps.append((previous + step, current - step))
    return gaps


@dataclass(frozen=True)
class Coverage:
    """Summary of what a time series covers."""

    start: pd.Timestamp
    end: pd.Timestamp
    step: pd.Timedelta
    n: int
    n_missing: int
    gaps: list[tuple[pd.Timestamp, pd.Timestamp]]

    @property
    def complete(self) -> bool:
        return self.n_missing == 0

    def as_dict(self) -> dict:
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "step": str(self.step),
            "n": self.n,
            "n_missing": self.n_missing,
            "gaps": [[a.isoformat(), b.isoformat()] for a, b in self.gaps],
        }


def coverage(
    obj: xr.Dataset | xr.DataArray | pd.DatetimeIndex,
    step: pd.Timedelta | str | None = None,
) -> Coverage:
    """Describe the coverage of a time series (start, end, step, gaps)."""
    index = to_index(obj)
    if len(index) == 0:
        raise DataFileError("empty time series")
    if len(index) == 1:
        step_td = pd.Timedelta(step) if step is not None else pd.Timedelta(0)
        return Coverage(index[0], index[0], step_td, 1, 0, [])
    step_td = pd.Timedelta(step) if step is not None else infer_step(index)
    gaps = find_gaps(index, step_td)
    n_missing = int(sum((b - a) // step_td + 1 for a, b in gaps))
    return Coverage(index[0], index[-1], step_td, len(index), n_missing, gaps)


def to_daily(
    ds: xr.Dataset,
    *,
    how: dict[str, str] | None = None,
    default: str = "mean",
    complete_days_only: bool = True,
) -> xr.Dataset:
    """Aggregate a sub-daily dataset to daily values labelled at 00:00 UTC.

    Parameters
    ----------
    ds : xr.Dataset
        Regular sub-daily time series (gaps allowed).
    how : dict, optional
        Aggregation per variable (``"mean"``, ``"sum"``, ``"min"``,
        ``"max"``); merged over :data:`DEFAULT_AGGREGATION`.
    default : str
        Aggregation for variables not listed in ``how``.
    complete_days_only : bool
        Drop days that do not have every time step (e.g. the running day),
        instead of aggregating a partial day as if it were complete.
    """
    index = to_index(ds)
    step = infer_step(index)
    per_day = pd.Timedelta("1D") / step
    if per_day != int(per_day) or per_day < 1:
        raise DataFileError(f"time step {step} does not divide a day")
    per_day = int(per_day)
    methods = {**DEFAULT_AGGREGATION, **(how or {})}

    out: dict[str, xr.DataArray] = {}
    for name, da in ds.data_vars.items():
        if TIME not in da.dims:
            continue
        method = methods.get(name, default)
        grouped = da.resample({TIME: "1D"}, label="left", closed="left")
        if not hasattr(grouped, method):
            raise ValueError(f"unknown aggregation {method!r} for {name!r}")
        daily = getattr(grouped, method)()
        if complete_days_only:
            counts = (
                da.notnull().resample({TIME: "1D"}, label="left", closed="left").sum()
            )
            daily = daily.where(counts == per_day)
        daily.attrs = dict(da.attrs)
        daily.attrs["cell_methods"] = f"time: {method} (interval: 1 day)"
        out[name] = daily

    result = xr.Dataset(out, attrs=dict(ds.attrs))
    if complete_days_only:
        result = result.dropna(TIME, how="all")
    return result
