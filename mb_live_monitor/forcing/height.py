"""Height adjustment of forcing series and the gradients it needs.

Two forcing sources rarely describe the same cell: the grids of two
models, or of a model before and after a grid change, put a glacier at
cells that can differ by a hundred metres or more in height. Before such
series are compared or joined, the variables have to be moved to a common
reference height. This module provides

* the physical relations: saturation vapour pressure (Magnus), dewpoint
  and relative humidity, pressure along a lapse rate (hypsometric);
* :func:`fit_gradient`, a least-squares vertical gradient from the values
  and heights of neighbouring cells, used by sources to derive local lapse
  rates from the model fields themselves;
* :func:`adjust_to_height`, which moves a dataset of canonical variables
  from one reference height to another with fixed or time-varying gradients.

Defaults: -6.5 K/km for temperature (the same value the model adapters use
to go from the cell to the elevation bands), -2 K/km for the dewpoint,
pressure from the hypsometric equation, longwave radiation scaled with the
fourth power of the adjusted air temperature, no change for precipitation,
shortwave radiation, wind and cloud cover. All gradients are per metre.
"""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np
import xarray as xr

from ..exceptions import ForcingError
from .variables import CANONICAL, K0

#: gravitational acceleration (m s-2) and gas constant of dry air (J kg-1 K-1)
G = 9.80665
R_DRY = 287.05

#: default vertical gradients (per metre)
DEFAULT_GRADIENTS: dict[str, float] = {
    "tas": -0.0065,  # K m-1
    "tdps": -0.002,  # K m-1, dewpoint
    "pr": 0.0,  # relative change per metre (0.0005 = +5 % per 100 m)
}

ArrayLike = float | np.ndarray | xr.DataArray


# ------------------------------------------------------------- thermodynamics


def saturation_vapour_pressure(t: ArrayLike) -> ArrayLike:
    """Saturation vapour pressure over water (Pa) for temperature ``t`` in K
    (Magnus formula with the WMO constants 6.112 hPa, 17.62, 243.12)."""
    tc = t - K0
    return 611.2 * np.exp(17.62 * tc / (243.12 + tc))


def hurs_from_dewpoint(tas: ArrayLike, tdps: ArrayLike) -> ArrayLike:
    """Relative humidity (%) from air temperature and dewpoint (K)."""
    hurs = 100.0 * saturation_vapour_pressure(tdps) / saturation_vapour_pressure(tas)
    return np.clip(hurs, 0.0, 100.0)


def dewpoint_from_hurs(tas: ArrayLike, hurs: ArrayLike) -> ArrayLike:
    """Dewpoint (K) from air temperature (K) and relative humidity (%)."""
    rh = np.clip(hurs, 0.01, 100.0) / 100.0
    tc = tas - K0
    gamma = np.log(rh) + 17.62 * tc / (243.12 + tc)
    return K0 + 243.12 * gamma / (17.62 - gamma)


def pressure_at_height(
    p_ref: ArrayLike,
    z_ref: ArrayLike,
    z: ArrayLike,
    t_ref: ArrayLike,
    gradient: float = DEFAULT_GRADIENTS["tas"],
) -> ArrayLike:
    """Pressure (Pa) at height ``z`` from the pressure ``p_ref`` and the air
    temperature ``t_ref`` (K) at height ``z_ref``, assuming a constant
    temperature gradient between the two heights (hypsometric equation;
    isothermal when ``gradient`` is zero)."""
    dz = z - z_ref
    if np.isscalar(gradient):
        if gradient == 0.0:
            return p_ref * np.exp(-G * dz / (R_DRY * t_ref))
        return p_ref * (1.0 + gradient * dz / t_ref) ** (-G / (R_DRY * gradient))
    # a gradient per time step: the isothermal limit is approached, not hit
    small = np.abs(gradient) < 1e-6
    safe = (
        gradient.where(~small, 1e-6)
        if hasattr(gradient, "where")
        else np.where(small, 1e-6, gradient)
    )
    return p_ref * (1.0 + safe * dz / t_ref) ** (-G / (R_DRY * safe))


# ----------------------------------------------------------------- gradients


def fit_gradient(
    values: np.ndarray,
    heights: np.ndarray,
    *,
    min_points: int = 10,
    min_height_range: float = 200.0,
) -> np.ndarray:
    """Least-squares vertical gradient of ``values`` against ``heights``.

    Both arrays share their last axis (the neighbouring cells); ``heights``
    may also be one-dimensional. NaN entries are ignored. The result has
    the shape of ``values`` without the last axis and is NaN where fewer
    than ``min_points`` valid cells remain or the valid cells span less
    than ``min_height_range`` metres (a flat neighbourhood says nothing
    about a vertical gradient).
    """
    v = np.asarray(values, dtype=float)
    h = np.broadcast_to(np.asarray(heights, dtype=float), v.shape)
    valid = np.isfinite(v) & np.isfinite(h)
    n = valid.sum(axis=-1)
    with np.errstate(invalid="ignore", divide="ignore"):
        vm = np.where(valid, v, 0.0).sum(axis=-1) / n
        hm = np.where(valid, h, 0.0).sum(axis=-1) / n
        dv = np.where(valid, v - vm[..., None], 0.0)
        dh = np.where(valid, h - hm[..., None], 0.0)
        slope = (dv * dh).sum(axis=-1) / (dh * dh).sum(axis=-1)
        h_max = np.where(valid, h, -np.inf).max(axis=-1)
        h_min = np.where(valid, h, np.inf).min(axis=-1)
    bad = (n < min_points) | ((h_max - h_min) < min_height_range)
    return np.where(bad, np.nan, slope)


# ---------------------------------------------------------------- adjustment


def _gradient(value, name: str, ds: xr.Dataset):
    """A gradient given as number, array or the name of a variable of ``ds``."""
    if isinstance(value, str):
        if value not in ds:
            raise KeyError(f"gradient variable {value!r} not in dataset")
        return ds[value]
    return value


def adjust_to_height(
    ds: xr.Dataset,
    from_height: float,
    to_height: float,
    *,
    gradients: Mapping[str, float | str | xr.DataArray] | None = None,
) -> xr.Dataset:
    """Move the canonical variables of ``ds`` from one height to another.

    Parameters
    ----------
    ds : xr.Dataset
        Canonical variables (any subset of ``tas``, ``hurs``, ``ps``,
        ``rlds``, ``pr``, ``prsn``); other variables are copied.
    from_height, to_height : float
        Reference heights (m) of the input and of the result.
    gradients : mapping, optional
        Overrides of :data:`DEFAULT_GRADIENTS`. A value may be a number, a
        DataArray aligned with ``ds`` (e.g. a lapse rate per time step) or
        the name of a variable of ``ds`` holding it. Where a time-varying
        gradient is NaN the default constant is used.

    Order of the steps: temperature first; the dewpoint follows its own
    gradient and the humidity is recomputed from both; pressure follows the
    hypsometric equation with the original temperature; longwave radiation
    scales with the fourth power of the temperature ratio; precipitation
    changes by its relative gradient. Attributes ``ref_hgt`` and
    ``height_adjusted_from`` record what happened.
    """
    grads = dict(DEFAULT_GRADIENTS)
    grads.update(gradients or {})
    dz = float(to_height) - float(from_height)
    out = ds.copy()
    if dz == 0.0:
        return out
    dependent = [v for v in ("hurs", "ps", "rlds") if v in ds]
    if dependent and "tas" not in ds:
        raise ForcingError(
            f"height adjustment of {dependent} needs the temperature 'tas'"
        )

    tas_grad = _gradient(grads["tas"], "tas", ds)
    if not np.isscalar(tas_grad):
        tas_grad = xr.where(np.isfinite(tas_grad), tas_grad, DEFAULT_GRADIENTS["tas"])
    tdps_grad = _gradient(grads["tdps"], "tdps", ds)
    if not np.isscalar(tdps_grad):
        tdps_grad = xr.where(
            np.isfinite(tdps_grad), tdps_grad, DEFAULT_GRADIENTS["tdps"]
        )

    if "tas" in ds:
        tas_old = ds["tas"]
        tas_new = tas_old + tas_grad * dz
        out["tas"] = tas_new.assign_attrs(tas_old.attrs)
        if "hurs" in ds:
            tdps = dewpoint_from_hurs(tas_old, ds["hurs"]) + tdps_grad * dz
            hurs = hurs_from_dewpoint(tas_new, tdps)
            out["hurs"] = hurs.assign_attrs(ds["hurs"].attrs)
        if "ps" in ds:
            ps = pressure_at_height(ds["ps"], from_height, to_height, tas_old, tas_grad)
            out["ps"] = ps.assign_attrs(ds["ps"].attrs)
        if "rlds" in ds:
            rlds = ds["rlds"] * (tas_new / tas_old) ** 4
            out["rlds"] = rlds.assign_attrs(ds["rlds"].attrs)
    for name in ("pr", "prsn"):
        if name in ds and grads["pr"] != 0.0:
            factor = max(1.0 + float(grads["pr"]) * dz, 0.0)
            out[name] = (ds[name] * factor).assign_attrs(ds[name].attrs)

    out.attrs["ref_hgt"] = float(to_height)
    out.attrs["height_adjusted_from"] = float(from_height)
    for name in out.data_vars:
        if name in CANONICAL:
            out[name].attrs.update(CANONICAL[name].attrs())
    return out
