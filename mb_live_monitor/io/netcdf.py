"""netCDF time series files: validated opening, merging and appending.

These functions are the generic core behind every file the monitor extends
over time (``historical_climate.nc``, ``historical_smb.nc``, ...):

* :func:`open_checked` refuses files that are missing, unreadable or
  inconsistent, so a corrupt file is noticed at the start of a step and not
  after half of it ran.
* :func:`merge_by_time` combines an existing and a new dataset; for
  overlapping timestamps the newer data wins by default ("newest run
  replaces overlapping hours").
* :func:`append_timeseries` does open, merge, backup and atomic write in one
  go and reports what changed.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
import xarray as xr

from ..exceptions import DataFileError
from .atomic import atomic_replace
from .backups import rotate_old
from .timeseries import FLAG_SUFFIX, TIME, find_gaps, to_index

logger = logging.getLogger(__name__)

Priority = Literal["new", "old"]


def validate_timeseries(
    ds: xr.Dataset,
    *,
    required_vars: tuple[str, ...] | list[str] = (),
    allow_gaps: bool = True,
    step: pd.Timedelta | str | None = None,
    source: str = "dataset",
) -> None:
    """Raise :class:`DataFileError` if ``ds`` is not a usable time series.

    Checks: a ``time`` coordinate of datetime type exists and is non-empty,
    strictly increasing and without duplicates; ``required_vars`` exist and
    are not entirely NaN. A variable accompanied by its flag
    (``<name>_filled``, see :data:`~mb_live_monitor.io.timeseries.FLAG_SUFFIX`)
    may be entirely NaN: its producer documented the gap in the flag.

    Gaps (missing time steps between the first and the last timestamp) are
    allowed by default, because files such as ``historical_climate.nc`` are
    built in pieces and may have holes until a backfill ran. Pass
    ``allow_gaps=False`` for data that must be complete, e.g. the forcing
    handed to a model; ``step`` fixes the expected time step (``"1h"``,
    ``"1D"``), otherwise it is inferred as the smallest difference between
    consecutive timestamps. Use :func:`~mb_live_monitor.io.timeseries.coverage`
    to inspect gaps without raising.
    """
    if TIME not in ds.coords:
        raise DataFileError(f"{source}: no 'time' coordinate")
    if ds[TIME].size == 0:
        raise DataFileError(f"{source}: empty time coordinate")
    if not np.issubdtype(ds[TIME].dtype, np.datetime64):
        raise DataFileError(f"{source}: 'time' is not datetime64 but {ds[TIME].dtype}")
    index = to_index(ds)
    if index.has_duplicates:
        dups = index[index.duplicated()].unique()[:3].tolist()
        raise DataFileError(f"{source}: duplicate timestamps, e.g. {dups}")
    if not index.is_monotonic_increasing:
        raise DataFileError(f"{source}: timestamps are not sorted")
    if not allow_gaps and len(index) > 1:
        gaps = find_gaps(index, step)
        if gaps:
            shown = ", ".join(f"{a} to {b}" for a, b in gaps[:3])
            more = f" (+{len(gaps) - 3} more)" if len(gaps) > 3 else ""
            raise DataFileError(f"{source}: missing time steps: {shown}{more}")
    missing = [v for v in required_vars if v not in ds.data_vars]
    if missing:
        raise DataFileError(f"{source}: missing variable(s) {missing}")
    for var in required_vars:
        if f"{var}{FLAG_SUFFIX}" in ds.data_vars:
            continue
        if bool(ds[var].isnull().all()):
            raise DataFileError(f"{source}: variable {var!r} contains only NaN")


def open_checked(
    path: str | Path,
    *,
    required_vars: tuple[str, ...] | list[str] = (),
    allow_gaps: bool = True,
    step: pd.Timedelta | str | None = None,
) -> xr.Dataset:
    """Open a netCDF file fully into memory and validate it.

    See :func:`validate_timeseries` for the checks and the meaning of
    ``allow_gaps`` and ``step``.
    """
    path = Path(path)
    if not path.is_file():
        raise DataFileError(f"File not found: {path}")
    try:
        with xr.open_dataset(path) as handle:
            ds = handle.load()
    except Exception as exc:
        raise DataFileError(f"Could not open {path} (corrupt?): {exc}") from exc
    validate_timeseries(
        ds,
        required_vars=required_vars,
        allow_gaps=allow_gaps,
        step=step,
        source=str(path),
    )
    return ds


def default_time_encoding(ds: xr.Dataset) -> dict:
    """Encoding that stores time as hours since the first year of ``ds``."""
    first = to_index(ds)[0]
    return {
        TIME: {
            "units": f"hours since {first.year}-01-01 00:00:00",
            "calendar": "standard",
            "dtype": "float64",
        }
    }


def _time_encoding_of(ds: xr.Dataset) -> dict | None:
    enc = {
        k: ds[TIME].encoding[k] for k in ("units", "calendar") if k in ds[TIME].encoding
    }
    if "units" not in enc:
        return None
    enc["dtype"] = "float64"
    return {TIME: enc}


def write_netcdf(
    ds: xr.Dataset, path: str | Path, *, encoding: dict | None = None
) -> Path:
    """Validate and atomically write ``ds`` to ``path``."""
    path = Path(path)
    validate_timeseries(ds, source="dataset to write")
    if encoding is None:
        encoding = _time_encoding_of(ds) or default_time_encoding(ds)
    with atomic_replace(path) as tmp:
        ds.to_netcdf(tmp, encoding=encoding)
    return path


@dataclass(frozen=True)
class MergeResult:
    """What :func:`merge_by_time` / :func:`append_timeseries` did."""

    dataset: xr.Dataset
    n_added: int
    n_replaced: int
    n_total: int

    @property
    def changed(self) -> bool:
        return self.n_added + self.n_replaced > 0


def merge_by_time(
    old: xr.Dataset,
    new: xr.Dataset,
    *,
    priority: Priority = "new",
    int_fill: Mapping[str, int] | None = None,
) -> MergeResult:
    """Combine two time series; overlapping timestamps are taken from ``priority``.

    Variables present in only one of the two are kept and filled with NaN
    where the other has no data, except integer variables: a flag
    (``<name>_filled``) gets 0 (a source value), a variable named in
    ``int_fill`` the value given there, so they keep their integer type.
    Attributes of ``old`` take precedence; global attributes that only
    ``new`` has are added.
    """
    validate_timeseries(old, source="old")
    validate_timeseries(new, source="new")
    old_index, new_index = to_index(old), to_index(new)
    overlap = new_index.isin(old_index)
    n_replaced = int(overlap.sum()) if priority == "new" else 0
    n_added = int((~overlap).sum())

    combined = xr.concat(
        [old, new],
        dim=TIME,
        data_vars="all",
        coords="minimal",
        compat="override",
        join="outer",
        combine_attrs="override",
    )
    keep = "last" if priority == "new" else "first"
    mask = ~pd.Index(combined[TIME].values).duplicated(keep=keep)
    merged = combined.isel({TIME: mask}).sortby(TIME)
    merged.attrs = {**new.attrs, **old.attrs}
    for name, da in merged.data_vars.items():
        if name in old.data_vars:
            da.attrs = dict(old[name].attrs)
        elif name in new.data_vars:
            da.attrs = dict(new[name].attrs)
    fills = {name: 0 for name in merged.data_vars if str(name).endswith(FLAG_SUFFIX)}
    fills.update(int_fill or {})
    for name, value in fills.items():
        if name not in merged.data_vars:
            continue
        dtype = (old if name in old.data_vars else new)[name].dtype
        if not np.issubdtype(dtype, np.integer) or merged[name].dtype == dtype:
            continue
        attrs = dict(merged[name].attrs)
        merged[name] = merged[name].fillna(value).astype(dtype)
        merged[name].attrs = attrs
    merged[TIME].encoding = dict(old[TIME].encoding)
    return MergeResult(merged, n_added, n_replaced, merged[TIME].size)


def append_timeseries(
    path: str | Path,
    new: xr.Dataset,
    *,
    priority: Priority = "new",
    backup: bool = True,
    create: bool = True,
    required_vars: tuple[str, ...] | list[str] = (),
    int_fill: Mapping[str, int] | None = None,
    refresh_attrs: Iterable[str] = (),
) -> MergeResult:
    """Merge ``new`` into the file at ``path`` and write it back atomically.

    If the file does not exist and ``create`` is True, ``new`` becomes the
    file. With ``backup`` the previous version is kept as ``<name>_old.nc``.
    Nothing is written when the merge adds or replaces no timestamp.
    ``int_fill`` is passed to :func:`merge_by_time`. The file's global
    attributes are kept, except those named in ``refresh_attrs``, which
    take the value of ``new`` when it has them (attributes that describe
    the newest data rather than the file).
    """
    path = Path(path)
    validate_timeseries(new, required_vars=required_vars, source="new data")
    if path.exists():
        old = open_checked(path, required_vars=required_vars)
        result = merge_by_time(old, new, priority=priority, int_fill=int_fill)
        if not result.changed:
            logger.info("%s: nothing new, file untouched", path)
            return result
        for key in refresh_attrs:
            if key in new.attrs:
                result.dataset.attrs[key] = new.attrs[key]
        if backup:
            rotate_old(path)
    elif create:
        result = MergeResult(new, new[TIME].size, 0, new[TIME].size)
    else:
        raise DataFileError(f"File not found and create=False: {path}")
    write_netcdf(result.dataset, path)
    logger.info(
        "%s: %d timestep(s) added, %d replaced, %d total",
        path,
        result.n_added,
        result.n_replaced,
        result.n_total,
    )
    return result
