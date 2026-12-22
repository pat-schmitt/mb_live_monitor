"""Surface mass balance files: the common output format of every run.

Every run, computed or imported, ends in two files in its run directory
(``runs/<model>__<forcing>/smb/``): ``historical_smb.nc``, extended at every
daily run, and ``future_smb.nc``, replaced with every forecast. Figures,
the publish step and every downstream user read only these files, which is
what makes models, importers and (later) dynamic runs interchangeable.

Format (GlacierMIP4 names and sign convention, CF attributes):

* ``time`` at the **start** of each interval plus ``time_bnds``
  (``(time, bnds)``, start and end), so daily, monthly and annual runs
  share one format and one figure;
* ``smb`` (kg m-2 per interval): glacier-wide specific surface mass
  balance, positive = mass gain; ``smb_bands`` (``(time, band)``) the same
  per elevation band for static-geometry runs;
* optional components with GlacierMIP4 short names, all **positive**:
  ``acc``, ``melt``, ``refreeze``, ``runoff_glac``, ``precip``; further
  ``temp`` (K), ``snowline`` and ``ELA`` (m), ``AAR`` (1); per band as
  ``<name>_bands`` where the model provides them;
* ``area`` (m2) per interval (constant for static geometry) and, for
  dynamic runs, ``mass`` (kg);
* band coordinates ``band_height`` (m) and ``band_area`` (m2).

Units are per unit area (kg m-2) where GlacierMIP4 reports glacier totals
in kg; multiply by ``area`` to get the total.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import xarray as xr

from .exceptions import DataFileError, ModelError
from .glacier.elevation_bands import BAND, ElevationBands
from .io.backups import dated_backup, prune_dated
from .io.netcdf import MergeResult, append_timeseries, open_checked, write_netcdf
from .io.timeseries import TIME, infer_step, to_index, to_offset
from .paths import GlacierPaths

if TYPE_CHECKING:  # pragma: no cover
    from .models.base import RunResult

logger = logging.getLogger(__name__)

BNDS = "bnds"
TIME_BNDS = "time_bnds"
SMB = "smb"
SMB_BANDS = "smb_bands"
AREA = "area"
MASS = "mass"
BAND_HEIGHT = "band_height"
BAND_AREA = "band_area"
UNITS = "kg m-2"

#: GlacierMIP4 component names: long name, units, cell method over time
COMPONENTS: dict[str, tuple[str, str, str]] = {
    "acc": ("accumulation (solid precipitation)", UNITS, "sum"),
    "melt": ("melt", UNITS, "sum"),
    "refreeze": ("refreezing", UNITS, "sum"),
    "runoff_glac": ("glacier runoff", UNITS, "sum"),
    "precip": ("total precipitation", UNITS, "sum"),
    "temp": ("near-surface air temperature", "K", "mean"),
    "snowline": ("snowline elevation", "m", "point"),
    "ELA": ("equilibrium line altitude", "m", "point"),
    "AAR": ("accumulation area ratio", "1", "point"),
}
#: components that are mass amounts and therefore never negative
POSITIVE = frozenset({"acc", "melt", "refreeze", "runoff_glac", "precip"})


def _bands_name(name: str) -> str:
    return f"{name}_bands"


# ------------------------------------------------------------------ time axis


def interval_end(index: pd.DatetimeIndex, step: str | pd.Timedelta | pd.DateOffset):
    """End of the interval starting at each timestamp of ``index``."""
    return index + to_offset(step)


def time_bounds(
    index: pd.DatetimeIndex | np.ndarray,
    step: str | pd.Timedelta | pd.DateOffset | None = None,
) -> xr.DataArray:
    """``(time, bnds)`` array with the start and end of every interval.

    ``step`` is a pandas frequency (``"1D"``, ``"1h"``, ``"MS"`` for
    calendar months); without it the step is inferred as the smallest
    difference between consecutive timestamps, which is only right for
    regular steps (not for months).
    """
    index = to_index(index)
    if step is None:
        step = infer_step(index)
    end = interval_end(index, step)
    values = np.stack([index.values, end.values], axis=1).astype("datetime64[ns]")
    return xr.DataArray(
        values,
        dims=(TIME, BNDS),
        attrs={"long_name": "start and end of the interval"},
    )


# ---------------------------------------------------------------- weighting


def specific_mb(mb_bands: xr.DataArray, bands: ElevationBands) -> xr.DataArray:
    """Area-weighted mean of ``mb_bands`` (dims ``time, band``) over the bands."""
    if BAND not in mb_bands.dims:
        raise ModelError(f"mb_bands has no {BAND!r} dimension: {mb_bands.dims}")
    if mb_bands.sizes[BAND] != bands.n:
        raise ModelError(
            f"mb_bands has {mb_bands.sizes[BAND]} bands, glacier has {bands.n}"
        )
    weights = xr.DataArray(bands.weights, dims=[BAND], coords={BAND: mb_bands[BAND]})
    out = (mb_bands * weights).sum(BAND, skipna=False)
    out.name = SMB
    out.attrs = {
        "long_name": "glacier-wide specific surface mass balance",
        "units": UNITS,
    }
    return out


# ------------------------------------------------------------- construction


def build_smb_dataset(
    time: pd.DatetimeIndex | np.ndarray,
    smb: np.ndarray | xr.DataArray,
    *,
    step: str | pd.Timedelta | pd.DateOffset,
    bands: ElevationBands | None = None,
    smb_bands: np.ndarray | xr.DataArray | None = None,
    components: Mapping[str, np.ndarray | xr.DataArray] | None = None,
    area: float | np.ndarray | xr.DataArray | None = None,
    mass: np.ndarray | xr.DataArray | None = None,
    attrs: Mapping[str, Any] | None = None,
) -> xr.Dataset:
    """Assemble a dataset in the smb format from plain arrays.

    Parameters
    ----------
    time : datetime index
        Start of every interval.
    smb : 1-D array
        Glacier-wide specific mass balance per interval (kg m-2).
    step : frequency
        Length of the intervals (``"1D"``, ``"MS"``, ...).
    bands : ElevationBands, optional
        Needed when per-band arrays are given.
    smb_bands : 2-D array ``(time, band)``, optional
        Specific mass balance per band.
    components : mapping, optional
        GlacierMIP4 components (:data:`COMPONENTS`), 1-D glacier-wide or
        2-D per band (then the glacier-wide value is the area-weighted mean
        and both are stored).
    area : float or 1-D array, optional
        Glacier area (m2); default: total band area (static geometry).
    mass : 1-D array, optional
        Glacier mass (kg), dynamic runs only.
    attrs : mapping, optional
        Global attributes to add.

    Raises
    ------
    DataFileError
        For inconsistent input.
    """
    index = to_index(time)
    n = len(index)
    if n == 0:
        raise DataFileError("smb dataset needs at least one time step")
    coords: dict[str, Any] = {TIME: index.values}
    data: dict[str, Any] = {}

    def _series(name: str, values: Any, units: str, long_name: str, method: str):
        arr = np.asarray(getattr(values, "values", values), dtype="float64")
        if arr.shape != (n,):
            raise DataFileError(f"{name!r} must have shape ({n},), got {arr.shape}")
        cell = f"time: {method}" if method != "point" else "time: point"
        if method != "point":
            cell += " area: mean"
        data[name] = (
            (TIME,),
            arr,
            {"long_name": long_name, "units": units, "cell_methods": cell},
        )

    def _per_band(name: str, values: Any, units: str, long_name: str, method: str):
        if bands is None:
            raise DataFileError(f"{name!r} is given per band but no bands were passed")
        arr = np.asarray(getattr(values, "values", values), dtype="float64")
        if arr.shape != (n, bands.n):
            raise DataFileError(
                f"{name!r} must have shape ({n}, {bands.n}), got {arr.shape}"
            )
        data[name] = (
            (TIME, BAND),
            arr.astype("float32"),
            {
                "long_name": f"{long_name} per elevation band",
                "units": units,
                "cell_methods": f"time: {method}"
                if method != "point"
                else "time: point",
            },
        )
        return arr @ bands.weights

    _series(
        SMB,
        smb,
        UNITS,
        "specific surface mass balance (positive = mass gain)",
        "sum",
    )
    if smb_bands is not None:
        _per_band(SMB_BANDS, smb_bands, UNITS, "specific surface mass balance", "sum")

    for name, values in (components or {}).items():
        if name not in COMPONENTS:
            raise DataFileError(
                f"unknown component {name!r}; GlacierMIP4 names: "
                + ", ".join(COMPONENTS)
            )
        long_name, units, method = COMPONENTS[name]
        arr = np.asarray(getattr(values, "values", values), dtype="float64")
        if arr.ndim == 2:
            weighted = _per_band(_bands_name(name), arr, units, long_name, method)
            _series(name, weighted, units, long_name, method)
        else:
            _series(name, arr, units, long_name, method)

    if bands is not None:
        coords[BAND] = np.arange(bands.n)
        coords[BAND_HEIGHT] = (BAND, bands.height, {"units": "m"})
        coords[BAND_AREA] = (BAND, bands.area, {"units": "m2"})

    if area is None:
        if bands is None:
            raise DataFileError("area is required when no bands are given")
        area_values = np.full(n, bands.total_area)
        geometry = "static"
    else:
        area_values = np.asarray(getattr(area, "values", area), dtype="float64")
        if area_values.ndim == 0:
            area_values = np.full(n, float(area_values))
        geometry = "static" if np.all(area_values == area_values[0]) else "dynamic"
    data[AREA] = ((TIME,), area_values, {"long_name": "glacier area", "units": "m2"})
    if mass is not None:
        _series(MASS, mass, "kg", "glacier mass", "point")
        geometry = "dynamic"

    ds = xr.Dataset(data, coords=coords)
    ds[TIME_BNDS] = time_bounds(index, step)
    ds[TIME].attrs = {"long_name": "start of interval", "bounds": TIME_BNDS}
    ds.attrs = {
        "Conventions": "CF-1.8",
        "title": "glacier surface mass balance (mb_live_monitor)",
        "time_step": str(step),
        "geometry": geometry,
        "comment": (
            "GlacierMIP4 names and sign convention (components positive); "
            "values per unit area, multiply by 'area' for glacier totals"
        ),
        **(attrs or {}),
    }
    problems = validate_smb(ds)
    if problems:
        raise DataFileError("invalid smb data:\n  - " + "\n  - ".join(problems))
    return ds


def compute_smb(
    result: RunResult,
    bands: ElevationBands,
    *,
    step: str | pd.Timedelta | pd.DateOffset = "1D",
    attrs: Mapping[str, Any] | None = None,
) -> xr.Dataset:
    """The smb dataset of a model run (static geometry: area weighting here)."""
    mb = result.mb_bands
    if tuple(mb.dims) != (TIME, BAND):
        raise ModelError(f"mb_bands must have dims ('time', 'band'), got {mb.dims}")
    if mb.sizes[BAND] != bands.n:
        raise ModelError(f"mb_bands has {mb.sizes[BAND]} bands, glacier has {bands.n}")
    if not np.all(np.isfinite(mb.values)):
        raise ModelError("mb_bands contains NaN or infinite values")
    try:
        return build_smb_dataset(
            mb[TIME].values,
            specific_mb(mb, bands).values,
            step=step,
            bands=bands,
            smb_bands=mb.values,
            components=result.components,
            area=result.area,
            mass=result.mass,
            attrs=attrs,
        )
    except DataFileError as exc:
        raise ModelError(f"model result cannot be stored: {exc}") from exc


# --------------------------------------------------------------- validation


def validate_smb(ds: xr.Dataset, *, source: str = "smb data") -> list[str]:
    """Problems of a dataset against the smb format (empty list = fine)."""
    problems: list[str] = []
    if TIME not in ds.coords or ds[TIME].size == 0:
        return [f"{source}: no 'time' coordinate"]
    if not np.issubdtype(ds[TIME].dtype, np.datetime64):
        return [f"{source}: 'time' is not datetime64"]
    index = to_index(ds)
    if not index.is_monotonic_increasing or index.has_duplicates:
        problems.append(f"{source}: time is not strictly increasing")
    if SMB not in ds.data_vars:
        problems.append(f"{source}: variable {SMB!r} missing")
    elif tuple(ds[SMB].dims) != (TIME,):
        problems.append(
            f"{source}: {SMB!r} must have dims ('time',), got {ds[SMB].dims}"
        )
    elif not np.all(np.isfinite(ds[SMB].values)):
        problems.append(f"{source}: {SMB!r} contains NaN or infinite values")
    if TIME_BNDS not in ds:
        problems.append(f"{source}: {TIME_BNDS!r} missing")
    else:
        tb = ds[TIME_BNDS]
        if tuple(tb.dims) != (TIME, BNDS) or tb.sizes[BNDS] != 2:
            problems.append(f"{source}: {TIME_BNDS!r} must have dims (time, bnds=2)")
        else:
            start, end = tb.values[:, 0], tb.values[:, 1]
            if not np.array_equal(start, index.values.astype("datetime64[ns]")):
                problems.append(f"{source}: {TIME_BNDS!r} start differs from time")
            if not np.all(end > start):
                problems.append(f"{source}: {TIME_BNDS!r} end must be after start")
    for name in COMPONENTS:
        for var in (name, _bands_name(name)):
            if var not in ds.data_vars:
                continue
            values = ds[var].values
            if not np.all(np.isfinite(values)):
                problems.append(f"{source}: {var!r} contains NaN or infinite values")
            elif name in POSITIVE and np.any(values < -1e-6):
                problems.append(
                    f"{source}: {var!r} has negative values (components are positive)"
                )
    if AREA in ds.data_vars:
        area = ds[AREA].values
        if not np.all(np.isfinite(area)) or np.any(area <= 0):
            problems.append(f"{source}: {AREA!r} must be positive and finite")
    if SMB_BANDS in ds.data_vars:
        if tuple(ds[SMB_BANDS].dims) != (TIME, BAND):
            problems.append(f"{source}: {SMB_BANDS!r} must have dims (time, band)")
        for coord in (BAND_HEIGHT, BAND_AREA):
            if coord not in ds.coords:
                problems.append(f"{source}: band coordinate {coord!r} missing")
    return problems


def check_smb(ds: xr.Dataset, *, source: str = "smb data") -> xr.Dataset:
    """Raise :class:`DataFileError` if ``ds`` violates the smb format."""
    problems = validate_smb(ds, source=source)
    if problems:
        raise DataFileError("invalid smb data:\n  - " + "\n  - ".join(problems))
    return ds


# -------------------------------------------------------------------- files


class SmbFiles:
    """``historical_smb.nc`` and ``future_smb.nc`` of one run."""

    def __init__(
        self, paths: GlacierPaths, model: str, forcing: str, *, keep_forecasts: int = 5
    ) -> None:
        self.paths = paths
        self.model = model
        self.forcing = forcing
        self.keep_forecasts = keep_forecasts
        self.historical = paths.historical_smb(model, forcing)
        self.future = paths.future_smb(model, forcing)
        self.archive_dir = paths.smb_archive_dir(model, forcing)

    @property
    def run_key(self) -> str:
        return self.historical.parent.parent.name

    def append_historical(self, ds: xr.Dataset) -> MergeResult:
        """Merge ``ds`` into ``historical_smb.nc`` (newest wins on overlap)."""
        check_smb(ds, source=f"{self.run_key}: new historical smb")
        return append_timeseries(self.historical, ds, required_vars=[SMB])

    def replace_future(self, ds: xr.Dataset) -> Path:
        """Replace ``future_smb.nc``; the previous one is archived (last N kept)."""
        check_smb(ds, source=f"{self.run_key}: new forecast smb")
        if self.future.exists():
            dated_backup(self.future, self.archive_dir, when=self._future_start())
            prune_dated(
                self.archive_dir,
                self.future.stem,
                self.future.suffix,
                self.keep_forecasts,
            )
        write_netcdf(ds, self.future)
        logger.info("%s: forecast smb replaced (%d steps)", self.run_key, ds[TIME].size)
        return self.future

    def _future_start(self) -> datetime | None:
        try:
            first = to_index(open_checked(self.future))[0]
        except DataFileError:
            return None
        return first.tz_localize("UTC").to_pydatetime()

    def path(self, which: str) -> Path:
        if which == "historical":
            return self.historical
        if which == "future":
            return self.future
        raise ValueError("which must be 'historical' or 'future'")

    def load(self, which: str = "historical") -> xr.Dataset:
        path = self.path(which)
        if not path.exists():
            raise DataFileError(f"{self.run_key}: {path.name} does not exist")
        ds = open_checked(path, required_vars=[SMB])
        return check_smb(ds, source=str(path))

    def last_time(self, which: str = "historical") -> pd.Timestamp | None:
        """Start of the last interval in the file, or None if absent."""
        path = self.path(which)
        if not path.exists():
            return None
        return to_index(open_checked(path))[-1]

    def last_end(self, which: str = "historical") -> pd.Timestamp | None:
        """End of the last interval in the file (from ``time_bnds``), or None."""
        path = self.path(which)
        if not path.exists():
            return None
        ds = open_checked(path)
        if TIME_BNDS in ds:
            return pd.Timestamp(ds[TIME_BNDS].values[-1, 1])
        return to_index(ds)[-1]
