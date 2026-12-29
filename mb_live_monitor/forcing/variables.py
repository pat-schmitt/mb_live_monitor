"""Canonical forcing variables: names, units, aggregation, plausible ranges.

Every forcing source maps its own variable names and units onto these
canonical ones (:func:`standardize`), so models never see source-specific
names. The canonical set follows the CF conventions for the attributes
(``standard_name``, ``units``, ``cell_methods``) and the CMIP vocabulary
for the short names (``tas``, ``pr``, ...), with SI units; precipitation
is an amount per time step (kg m-2), not a flux, because the files are
built from accumulated model output and summed to daily values.

Conventions: hourly values; instantaneous variables are valid at the time
stamp, accumulated and averaged ones cover the interval starting at the
time stamp (``kind``). Model adapters convert to what their model expects
(e.g. OGGM climate files: ``temp`` in degC, ``prcp`` in kg m-2).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

import xarray as xr

from ..exceptions import ForcingError
from ..state.checks import check_ranges as _check_ranges

Kind = str  # "instant" | "accumulated" | "average"

K0 = 273.15


@dataclass(frozen=True)
class Variable:
    #: CMIP short name
    name: str
    #: CF standard name
    standard_name: str
    long_name: str
    units: str
    #: aggregation from hourly to daily (``mean`` or ``sum``)
    daily: str
    #: plausible range used by the sanity checks of incoming data
    valid_range: tuple[float, float]
    kind: Kind = "instant"

    def attrs(self) -> dict[str, object]:
        return {
            "standard_name": self.standard_name,
            "long_name": self.long_name,
            "units": self.units,
            "valid_min": self.valid_range[0],
            "valid_max": self.valid_range[1],
            "kind": self.kind,
        }


_VARIABLES = [
    Variable(
        "tas",
        "air_temperature",
        "near-surface (2 m) air temperature",
        "K",
        "mean",
        (200.0, 330.0),
    ),
    Variable(
        "pr",
        "precipitation_amount",
        "precipitation amount per time step",
        "kg m-2",
        "sum",
        (0.0, 500.0),
        "accumulated",
    ),
    Variable(
        "prsn",
        "snowfall_amount",
        "snowfall amount (water equivalent) per time step",
        "kg m-2",
        "sum",
        (0.0, 500.0),
        "accumulated",
    ),
    Variable(
        "hurs",
        "relative_humidity",
        "near-surface relative humidity",
        "%",
        "mean",
        (0.0, 100.0),
    ),
    Variable(
        "sfcWind",
        "wind_speed",
        "near-surface (10 m) wind speed",
        "m s-1",
        "mean",
        (0.0, 80.0),
    ),
    Variable(
        "ps",
        "surface_air_pressure",
        "surface air pressure",
        "Pa",
        "mean",
        (40000.0, 110000.0),
    ),
    Variable(
        "rsds",
        "surface_downwelling_shortwave_flux_in_air",
        "surface downwelling shortwave radiation",
        "W m-2",
        "mean",
        (0.0, 1500.0),
        "average",
    ),
    Variable(
        "rlds",
        "surface_downwelling_longwave_flux_in_air",
        "surface downwelling longwave radiation",
        "W m-2",
        "mean",
        (50.0, 650.0),
        "average",
    ),
    Variable(
        "clt",
        "cloud_area_fraction",
        "total cloud cover",
        "%",
        "mean",
        (0.0, 100.0),
    ),
]

#: canonical name -> definition
CANONICAL: dict[str, Variable] = {v.name: v for v in _VARIABLES}


def get(name: str) -> Variable:
    try:
        return CANONICAL[name]
    except KeyError:
        known = ", ".join(CANONICAL)
        raise ForcingError(
            f"Unknown canonical variable {name!r}. Known: {known}"
        ) from None


def check_names(names: Iterable[str]) -> list[str]:
    """Return the canonical names in ``names``; raise for unknown ones."""
    names = list(names)
    unknown = [n for n in names if n not in CANONICAL]
    if unknown:
        raise ForcingError(
            f"Unknown canonical variable(s) {unknown}. Known: {', '.join(CANONICAL)}"
        )
    return names


def daily_aggregation(names: Iterable[str] | None = None) -> dict[str, str]:
    """``{name: method}`` for :func:`mb_live_monitor.io.timeseries.to_daily`."""
    selected = check_names(names) if names is not None else list(CANONICAL)
    return {n: CANONICAL[n].daily for n in selected}


def apply_attrs(ds: xr.Dataset) -> xr.Dataset:
    """Set the canonical attributes on every canonical variable in ``ds``."""
    for name in ds.data_vars:
        if name in CANONICAL:
            ds[name].attrs.update(CANONICAL[name].attrs())
    return ds


def check_ranges(
    ds: xr.Dataset,
    names: Iterable[str] | None = None,
    *,
    allow_all_nan: Iterable[str] = (),
) -> list[str]:
    """Problems (empty = fine) of canonical variables outside their plausible range.

    A variable without a single value is a problem too, unless it is listed
    in ``allow_all_nan`` (a documented gap of the source).
    """
    selected = check_names(names) if names is not None else list(ds.data_vars)
    ranges = {n: CANONICAL[n].valid_range for n in selected if n in CANONICAL}
    problems = _check_ranges(ds, ranges)
    nan_ok = set(allow_all_nan)
    for name in ranges:
        if name in nan_ok or name not in ds.data_vars:
            continue
        if bool(ds[name].isnull().all()):
            problems.append(f"{name!r}: all values are NaN")
    return problems


# ----------------------------------------------------------- unit converters


def celsius_to_kelvin(da: xr.DataArray) -> xr.DataArray:
    return da + K0


def kelvin_to_celsius(da: xr.DataArray) -> xr.DataArray:
    return da - K0


def hpa_to_pa(da: xr.DataArray) -> xr.DataArray:
    return da * 100.0


def fraction_to_percent(da: xr.DataArray) -> xr.DataArray:
    return da * 100.0


def standardize(
    ds: xr.Dataset,
    mapping: Mapping[str, str],
    *,
    converters: Mapping[str, Callable[[xr.DataArray], xr.DataArray]] | None = None,
    keep_others: bool = False,
) -> xr.Dataset:
    """Rename source variables to canonical names and convert units.

    Parameters
    ----------
    ds : xr.Dataset
        Source dataset.
    mapping : mapping
        ``{source_name: canonical_name}``; every canonical name must exist.
    converters : mapping, optional
        ``{canonical_name: function}`` applied after renaming, e.g.
        :func:`celsius_to_kelvin`. The function receives and returns a
        DataArray.
    keep_others : bool
        Keep variables that are not in ``mapping`` (default: drop them).
    """
    check_names(mapping.values())
    missing = [s for s in mapping if s not in ds.data_vars]
    if missing:
        raise ForcingError(f"Source variable(s) {missing} not in dataset")
    out = ds.rename({s: c for s, c in mapping.items()})
    if not keep_others:
        out = out[list(mapping.values())]
    for name, func in (converters or {}).items():
        if name in out.data_vars:
            converted = func(out[name])
            out[name] = converted
    for name in mapping.values():
        out[name].attrs = CANONICAL[name].attrs()
    return out
