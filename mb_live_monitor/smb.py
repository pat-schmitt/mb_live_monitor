"""Specific surface mass balance from per-band model output.

Models return the mass balance per elevation band (kg m-2 per time step);
the glacier-wide specific mass balance is the area-weighted mean over the
bands. Both are stored together so that a figure can show either.
"""

from __future__ import annotations

import numpy as np
import xarray as xr

from .exceptions import ModelError
from .glacier.elevation_bands import BAND, ElevationBands

TIME = "time"
MB_BANDS = "mb_bands"
MB_SPECIFIC = "mb_specific"
UNITS = "kg m-2"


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
    out.name = MB_SPECIFIC
    out.attrs = {
        "long_name": "glacier-wide specific surface mass balance",
        "units": UNITS,
    }
    return out


def smb_dataset(mb_bands: xr.DataArray, bands: ElevationBands) -> xr.Dataset:
    """Dataset with the per-band and the specific mass balance plus band info."""
    mb_bands = mb_bands.transpose(TIME, BAND)
    if not np.all(np.isfinite(mb_bands.values)):
        raise ModelError("mb_bands contains NaN or infinite values")
    ds = xr.Dataset(
        {
            MB_BANDS: (
                (TIME, BAND),
                mb_bands.values.astype("float32"),
                {
                    "long_name": "surface mass balance per elevation band",
                    "units": UNITS,
                },
            ),
            MB_SPECIFIC: specific_mb(mb_bands, bands),
            "band_height": (BAND, bands.height, {"units": "m"}),
            "band_area": (BAND, bands.area, {"units": "m2"}),
        },
        coords={TIME: mb_bands[TIME].values, BAND: np.arange(bands.n)},
        attrs={"total_area": bands.total_area},
    )
    return ds
