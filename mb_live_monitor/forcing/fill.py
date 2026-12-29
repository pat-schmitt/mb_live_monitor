"""Filling gaps in hourly forcing series, with a flag per variable.

Archives and live feeds leave holes: missing runs, truncated files, single
fields absent from a member. Models need a continuous series, so the gaps
are filled here and every filled variable ``x`` gets a flag variable
``x_filled`` (:func:`flag_name`) that says where its values come from:

``0``
    value from the source,
``1``
    short gap (up to ``max_interp`` steps), linear interpolation in time,
``2``
    value from a substitute model or run of the same source (set by the
    source before the filling, kept here),
``3``
    longer gap, filled with the diurnal template: the mean of the same
    clock hour on the nearest days before and after that have a value
    (up to ``search_days`` away), shifted so that the fill meets the
    series at both edges of the gap (amounts and shortwave radiation are
    not shifted, they are zero much of the time),
``4``
    no value could be derived, the value stays NaN.

The values increase with the uncertainty of the value they mark.

An hour may have existed in the source with some variables missing (for
example the radiation of a member that lacks it): then only those variables
are filled and flagged, the other variables of the hour keep flag 0.
"""

from __future__ import annotations

import logging
import warnings
from collections.abc import Iterable

import numpy as np
import pandas as pd
import xarray as xr

from ..io.timeseries import FLAG_SUFFIX, TIME
from . import variables as canon

logger = logging.getLogger(__name__)

__all__ = ["FLAG_SUFFIX"]

#: the flag values, increasing with the uncertainty of the marked value
SOURCE = 0
INTERPOLATED = 1
SUBSTITUTE = 2
TEMPLATE = 3
MISSING = 4

FLAG_ATTRS: dict[str, object] = {
    "long_name": "gap filling flag",
    "flag_values": np.array(
        [SOURCE, INTERPOLATED, SUBSTITUTE, TEMPLATE, MISSING], dtype=np.int8
    ),
    "flag_meanings": "source interpolated substitute diurnal_template missing",
    "comment": (
        "0: value from the source; 1: short gap, linear interpolation in "
        "time; 2: value from a substitute model or run of the source; "
        "3: longer gap, diurnal template from the neighbouring days; "
        "4: could not be filled (NaN)."
    ),
}

#: variables whose template fill is not shifted to meet the gap edges
NO_ANCHOR = frozenset({"pr", "prsn", "rsds"})

#: non-canonical variables filled (and flagged) like the canonical ones
ALSO_FILLED = ("snw",)

#: bounds of the filled values of the non-canonical variables (the
#: canonical ones have their ``valid_range``); the anchored template can
#: leave a non-negative quantity below zero otherwise
EXTRA_RANGE: dict[str, tuple[float, float]] = {"snw": (0.0, np.inf)}

#: variables carried through a gap with the nearest value (no flag)
NEAREST = ("model_height",)

#: integer flag variables and their value for inserted hours
INSERTED_FLAGS: dict[str, int] = {"model": 0, "lead": -1}


#: variables whose implausible value marks the whole hour as broken
CORE = ("tas", "ps")


def flag_name(name: str) -> str:
    """Name of the flag variable of ``name`` (``tas`` -> ``tas_filled``)."""
    return f"{name}{FLAG_SUFFIX}"


def flagged_gaps(ds: xr.Dataset, names: Iterable[str]) -> list[str]:
    """The variables of ``names`` without a single value whose flag marks
    every hour as not fillable: a gap the producer documented, acceptable
    where an all-missing variable is otherwise refused."""
    out = []
    for name in names:
        flag = flag_name(name)
        if name not in ds or flag not in ds or ds[name].size == 0:
            continue
        if bool(ds[name].isnull().all()) and bool((ds[flag] == MISSING).all()):
            out.append(name)
    return out


def fill_flags(ds: xr.Dataset, names: Iterable[str] | None = None) -> list[str]:
    """The flag variables present in ``ds`` for ``names`` (default: for every
    variable of ``ds``)."""
    if names is None:
        names = [v for v in ds.data_vars if not str(v).endswith(FLAG_SUFFIX)]
    return [flag_name(n) for n in names if flag_name(n) in ds.data_vars]


def new_flag(ds: xr.Dataset, name: str, dims=TIME) -> xr.Dataset:
    """Add the flag variable of ``name`` to ``ds`` with every value 0 (the
    source's); ``dims`` are the dimensions of the data variable."""
    shape = tuple(ds.sizes[d] for d in ((dims,) if isinstance(dims, str) else dims))
    ds[flag_name(name)] = (dims, np.zeros(shape, dtype=np.int8))
    ds[flag_name(name)].attrs.update(FLAG_ATTRS)
    return ds


def mask_implausible(
    ds: xr.Dataset, *, core: Iterable[str] = CORE
) -> tuple[xr.Dataset, int]:
    """Set values outside the plausible range of their variable to NaN.

    An implausible value of a core variable (temperature, pressure) means a
    broken member: every canonical variable of that hour (and ``snw``) is
    set to NaN. Returns the dataset and the number of hours touched.
    """
    out = ds.copy()
    touched = np.zeros(ds[TIME].size, dtype=bool)
    broken = np.zeros(ds[TIME].size, dtype=bool)
    for name, var in canon.CANONICAL.items():
        if name not in out.data_vars or TIME not in out[name].dims:
            continue
        lo, hi = var.valid_range
        values = out[name].values
        with np.errstate(invalid="ignore"):
            bad = np.isfinite(values) & ((values < lo) | (values > hi))
        if not bad.any():
            continue
        values = values.copy()
        values[bad] = np.nan
        attrs = dict(out[name].attrs)
        out[name] = (out[name].dims, values)
        out[name].attrs.update(attrs)
        rows = bad if bad.ndim == 1 else bad.any(axis=tuple(range(1, bad.ndim)))
        touched |= rows
        if name in core:
            broken |= rows
    if broken.any():
        for name in list(canon.CANONICAL) + list(ALSO_FILLED):
            if name not in out.data_vars or TIME not in out[name].dims:
                continue
            values = out[name].values.copy()
            values[broken] = np.nan
            attrs = dict(out[name].attrs)
            out[name] = (out[name].dims, values)
            out[name].attrs.update(attrs)
    n = int(touched.sum())
    if n:
        out.attrs["implausible_masked"] = (
            f"{n} hours had values outside the plausible range set to missing "
            f"({int(broken.sum())} hours dropped entirely)"
        )
        logger.info("plausibility mask: %s", out.attrs["implausible_masked"])
    return out, n


def infer_step(index: pd.DatetimeIndex) -> pd.Timedelta:
    """Smallest positive spacing of ``index`` (one hour for a single stamp)."""
    if index.size < 2:
        return pd.Timedelta("1h")
    diffs = np.diff(index.values.astype("datetime64[ns]").astype("int64"))
    diffs = diffs[diffs > 0]
    if diffs.size == 0:
        raise ValueError("time index has no increasing stamps")
    return pd.Timedelta(int(diffs.min()), unit="ns")


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """``(start, stop)`` of the runs of True in a boolean array."""
    if not mask.any():
        return []
    padded = np.concatenate([[False], mask, [False]])
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    return list(zip(edges[0::2].tolist(), edges[1::2].tolist(), strict=True))


def _template(x: np.ndarray, per_day: int, search_days: int) -> np.ndarray:
    """Mean of the same position on the nearest days before and after with
    a value (NaN where none within ``search_days``)."""
    n = x.size
    before = np.full(n, np.nan)
    after = np.full(n, np.nan)
    for k in range(1, search_days + 1):
        shift = k * per_day
        if shift >= n:
            break
        cand = np.full(n, np.nan)
        cand[shift:] = x[:-shift]
        take = np.isnan(before) & np.isfinite(cand)
        before[take] = cand[take]
        cand = np.full(n, np.nan)
        cand[:-shift] = x[shift:]
        take = np.isnan(after) & np.isfinite(cand)
        after[take] = cand[take]
    both = np.stack([before, after])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # mean of empty slice
        out = np.nanmean(both, axis=0)
    return out


def _nearest(x: np.ndarray) -> np.ndarray:
    """Replace the NaNs of ``x`` by the previous value (the next one at the
    start)."""
    x = np.asarray(x, dtype=float).copy()
    valid = np.isfinite(x)
    if valid.all() or not valid.any():
        return x
    idx = np.where(valid, np.arange(x.size), -1)
    idx = np.maximum.accumulate(idx)
    first = int(np.argmax(valid))
    idx[idx < 0] = first
    return x[idx]


def fill_series(
    x: np.ndarray,
    *,
    per_day: int,
    max_interp: int,
    search_days: int,
    anchor: bool = True,
) -> tuple[np.ndarray, np.ndarray]:
    """Fill the NaNs of one series; return ``(filled values, flag per step)``.

    Parameters
    ----------
    x : array
        Values on a complete, regular time axis (NaN = missing).
    per_day : int
        Steps per day (24 for hourly data).
    max_interp : int
        Longest gap (in steps) closed by linear interpolation.
    search_days : int
        How far the diurnal template looks for the same hour on other days.
    anchor : bool
        Shift the template so that it meets the series at the gap edges.
    """
    x = np.asarray(x, dtype=float).copy()
    flag = np.zeros(x.size, dtype=np.int8)
    valid = np.isfinite(x)
    if valid.all() or not valid.any():
        if not valid.any():
            flag[:] = MISSING
        return x, flag
    pos = np.arange(x.size)
    source = x.copy()  # the source values only, for the template
    template = None

    for start, stop in _runs(~valid):
        length = stop - start
        bounded = start > 0 and stop < x.size
        if bounded and length <= max_interp:
            x[start:stop] = np.interp(pos[start:stop], pos[valid], source[valid])
            flag[start:stop] = INTERPOLATED
            continue
        if template is None:
            template = _template(source, per_day, search_days)
        fill = template[start:stop].copy()
        if anchor:
            # offsets between the series and the template at the gap edges,
            # blended linearly across the gap
            d_left = d_right = np.nan
            if start > 0 and np.isfinite(template[start - 1]):
                d_left = x[start - 1] - template[start - 1]
            if stop < x.size and np.isfinite(template[stop]):
                d_right = source[stop] - template[stop]
            if np.isnan(d_left):
                d_left = d_right
            if np.isnan(d_right):
                d_right = d_left
            if np.isfinite(d_left):
                w = (pos[start:stop] - (start - 1)) / (stop - (start - 1))
                fill = fill + (1.0 - w) * d_left + w * d_right
        got = np.isfinite(fill)
        x[start:stop][got] = fill[got]
        flag[start:stop] = np.where(got, TEMPLATE, MISSING)
    return x, flag


def _prior_flag(ds: xr.Dataset, full: xr.Dataset, name: str) -> np.ndarray:
    """The flag ``ds`` already carries for ``name`` on the complete axis (0
    where there is none, also for the inserted hours)."""
    fname = flag_name(name)
    if fname not in ds.data_vars or ds[fname].ndim != 1:
        return np.zeros(full[TIME].size, dtype=np.int8)
    values = np.asarray(full[fname].values, dtype=float)
    return np.nan_to_num(values, nan=0.0).astype(np.int8)


def fill_gaps(
    ds: xr.Dataset,
    *,
    step: pd.Timedelta | str | None = None,
    max_interp: int = 6,
    search_days: int = 7,
    variables: Iterable[str] | None = None,
    window: tuple[pd.Timestamp | str, pd.Timestamp | str] | None = None,
) -> xr.Dataset:
    """Complete the time axis of ``ds`` and fill the missing values.

    Parameters
    ----------
    ds : xarray.Dataset
        Series with a ``time`` dimension (gaps as missing stamps or NaN).
        Flag variables it already carries (``<name>_filled``, for example
        the substitute marks of a source) are kept where nothing is filled.
    step : timedelta, optional
        Spacing of the complete axis (default: inferred from the data).
    max_interp : int
        Longest gap (in steps) closed by linear interpolation.
    search_days : int
        How far the diurnal template looks for the same hour on other days.
    variables : iterable of str, optional
        Variables to fill and to flag (default: the canonical variables
        present). ``snw`` is filled too, ``model_height`` is carried with the
        nearest value, ``model``/``lead`` mark inserted hours with 0/-1.
    window : (start, end), optional
        The part of the series asked for: the complete axis reaches at
        least from ``start`` to ``end`` (hours before the first or after
        the last stamp of ``ds`` are inserted and filled too), only this
        part is returned, and the data outside it (a margin read for the
        diurnal template) serves the filling and is left out of the result
        and of its counts.

    Returns
    -------
    xarray.Dataset
        ``ds`` on the complete axis with one flag variable per filled
        variable (:func:`flag_name`).
    """
    flagged = (
        [v for v in canon.CANONICAL if v in ds.data_vars]
        if variables is None
        else [v for v in variables if v in ds.data_vars]
    )
    to_fill = flagged + [v for v in ALSO_FILLED if v in ds.data_vars]
    if ds[TIME].size == 0:
        out = ds.copy()
        for name in to_fill:
            if flag_name(name) not in out:
                new_flag(out, name)
        return out
    index = pd.DatetimeIndex(ds[TIME].values)
    step = pd.Timedelta(step) if step is not None else infer_step(index)
    per_day = max(int(pd.Timedelta("1D") / step), 1)
    first, last = index.min(), index.max()
    if window is not None:
        t0, t1 = (pd.Timestamp(w) for w in window)
        # the axis starts on the series' own phase, reaching back to t0
        while first > t0:
            first -= step
        while last < t1:
            last += step
    full_index = pd.date_range(first, last, freq=step, name=TIME)
    full = ds.reindex({TIME: full_index})
    inserted = ~full_index.isin(index)

    filled_names: list[str] = []
    for name in to_fill:
        if TIME not in full[name].dims or full[name].ndim != 1:
            continue
        values, this = fill_series(
            full[name].values,
            per_day=per_day,
            max_interp=max_interp,
            search_days=search_days,
            anchor=name not in NO_ANCHOR,
        )
        bounds = (
            canon.CANONICAL[name].valid_range
            if name in canon.CANONICAL
            else EXTRA_RANGE.get(name)
        )
        if bounds is not None:
            done = this > 0
            values[done] = np.clip(values[done], *bounds)
        attrs = dict(full[name].attrs)
        full[name] = (TIME, values.astype(ds[name].dtype, copy=False))
        full[name].attrs.update(attrs)
        prior = _prior_flag(ds, full, name)
        this = np.where(this > 0, this, prior).astype(np.int8)
        full[flag_name(name)] = (TIME, this)
        full[flag_name(name)].attrs.update(FLAG_ATTRS)
        filled_names.append(name)

    for name in NEAREST:
        if name in full and TIME in full[name].dims:
            attrs = dict(full[name].attrs)
            values = _nearest(full[name].values)
            full[name] = (TIME, values.astype(ds[name].dtype, copy=False))
            full[name].attrs.update(attrs)
    for name, marker in INSERTED_FLAGS.items():
        if name in full and TIME in full[name].dims:
            attrs = dict(full[name].attrs)
            values = full[name].values.copy()
            values[inserted] = marker
            full[name] = (TIME, values.astype(ds[name].dtype, copy=False))
            full[name].attrs.update(attrs)

    if window is not None:
        t0, t1 = (pd.Timestamp(w) for w in window)
        keep = (full_index >= t0) & (full_index <= t1)
        full = full.isel({TIME: keep})
        inserted = inserted[keep]
    counts = {INTERPOLATED: 0, SUBSTITUTE: 0, TEMPLATE: 0, MISSING: 0}
    for name in filled_names:
        values = full[flag_name(name)].values
        for value in counts:
            counts[value] += int((values == value).sum())

    full.attrs = dict(ds.attrs)
    text = (
        f"{int(inserted.sum())} missing hours inserted; values of "
        f"{len(filled_names)} variables: {counts[INTERPOLATED]} interpolated "
        f"(gaps up to {max_interp} steps), {counts[TEMPLATE]} from the diurnal "
        f"template (same hour within {search_days} days), {counts[MISSING]} "
        "left missing"
    )
    if counts[SUBSTITUTE]:
        text += f"; {counts[SUBSTITUTE]} values from a substitute source"
    full.attrs["gap_filling"] = text
    if any(counts.values()):
        logger.info("gap filling: %s", text)
    return full
