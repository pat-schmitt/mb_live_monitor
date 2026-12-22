"""Tests for the specific mass balance helpers."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from mb_live_monitor.exceptions import ModelError
from mb_live_monitor.glacier.elevation_bands import ElevationBands
from mb_live_monitor.smb import smb_dataset, specific_mb


@pytest.fixture
def bands() -> ElevationBands:
    return ElevationBands([2500, 2530, 2560], [1000, 1000, 2000], 30.0)


def _mb(values, n_bands=3):
    values = np.asarray(values, dtype="float64")
    return xr.DataArray(
        values,
        dims=("time", "band"),
        coords={
            "time": pd.date_range("2026-06-01", periods=values.shape[0], freq="1D"),
            "band": np.arange(n_bands),
        },
    )


def test_specific_mb(bands):
    mb = _mb([[-10, -5, 0], [2, 2, 2]])
    spec = specific_mb(mb, bands)
    assert spec.name == "mb_specific"
    np.testing.assert_allclose(spec.values, [-3.75, 2.0])
    with pytest.raises(ModelError, match="bands, glacier has"):
        specific_mb(_mb([[1, 2]], n_bands=2), bands)
    with pytest.raises(ModelError, match="no 'band'"):
        specific_mb(mb.isel(band=0), bands)


def test_smb_dataset(bands):
    ds = smb_dataset(_mb([[-10, -5, 0]]).transpose("band", "time"), bands)
    assert ds["mb_bands"].dims == ("time", "band")
    assert ds["mb_bands"].dtype == np.float32
    assert ds["mb_specific"].values[0] == pytest.approx(-3.75)
    assert ds.attrs["total_area"] == 4000
    np.testing.assert_array_equal(ds["band_area"].values, bands.area)
    with pytest.raises(ModelError, match="NaN"):
        smb_dataset(_mb([[np.nan, 0, 0]]), bands)
