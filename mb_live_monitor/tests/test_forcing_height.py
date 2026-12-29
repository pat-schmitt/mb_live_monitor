"""Tests of the height adjustment helpers."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from mb_live_monitor.exceptions import ForcingError
from mb_live_monitor.forcing.height import (
    DEFAULT_GRADIENTS,
    adjust_to_height,
    dewpoint_from_hurs,
    fit_gradient,
    hurs_from_dewpoint,
    pressure_at_height,
    saturation_vapour_pressure,
)
from mb_live_monitor.forcing.variables import K0


def test_magnus_round_trip():
    tas = np.array([250.0, 270.0, 290.0])
    hurs = np.array([30.0, 75.0, 99.0])
    tdps = dewpoint_from_hurs(tas, hurs)
    assert np.all(tdps <= tas)
    np.testing.assert_allclose(hurs_from_dewpoint(tas, tdps), hurs, rtol=1e-6)
    # saturation at 0 degC is 6.112 hPa
    assert saturation_vapour_pressure(K0) == pytest.approx(611.2)
    # the dewpoint equals the temperature at 100 %
    assert hurs_from_dewpoint(280.0, 280.0) == pytest.approx(100.0)


def test_pressure_at_height():
    # 1013.25 hPa at sea level, 15 degC: about 701 hPa at 3000 m (ICAO)
    p = pressure_at_height(101325.0, 0.0, 3000.0, 288.15)
    assert p == pytest.approx(70120.0, rel=2e-3)
    # the isothermal variant is close to it
    p_iso = pressure_at_height(101325.0, 0.0, 3000.0, 278.0, gradient=0.0)
    assert abs(p_iso - p) / p < 0.02
    # going down raises the pressure
    assert pressure_at_height(70000.0, 3000.0, 2900.0, 270.0) > 70000.0


def test_fit_gradient_recovers_slope_and_rejects_flat_windows():
    heights = np.linspace(2000.0, 3200.0, 25)
    values = 280.0 - 0.0065 * (heights - 2000.0)
    assert fit_gradient(values, heights) == pytest.approx(-0.0065)
    # two cells (time steps) at once, NaNs ignored
    stacked = np.stack([values, values + 1.0])
    stacked[1, :5] = np.nan
    np.testing.assert_allclose(fit_gradient(stacked, heights), [-0.0065, -0.0065])
    # too few cells or no height range: NaN
    assert np.isnan(fit_gradient(values[:5], heights[:5]))
    flat = np.full(25, 2500.0)
    assert np.isnan(fit_gradient(values, flat))


def _dataset() -> xr.Dataset:
    time = pd.date_range("2026-01-01", periods=4, freq="1h")
    return xr.Dataset(
        {
            "tas": ("time", np.array([270.0, 271.0, 272.0, 273.0])),
            "hurs": ("time", np.array([80.0, 80.0, 80.0, 80.0])),
            "ps": ("time", np.array([70000.0, 70000.0, 70000.0, 70000.0])),
            "rlds": ("time", np.array([250.0, 250.0, 250.0, 250.0])),
            "pr": ("time", np.array([1.0, 0.0, 2.0, 0.0])),
            "rsds": ("time", np.array([0.0, 100.0, 200.0, 300.0])),
            "tas_gradient": ("time", np.array([-0.005, np.nan, -0.008, -0.006])),
        },
        coords={"time": time},
        attrs={"ref_hgt": 3000.0},
    )


def test_adjust_to_height_defaults():
    ds = _dataset()
    up = adjust_to_height(ds, 3000.0, 3100.0)
    np.testing.assert_allclose(up["tas"].values, ds["tas"].values - 0.65)
    # colder air with the dewpoint falling slower: more humid
    assert np.all(up["hurs"].values > ds["hurs"].values)
    assert np.all(up["hurs"].values <= 100.0)
    # lower pressure higher up, by roughly 9 hPa per 100 m
    assert np.all((ds["ps"].values - up["ps"].values) > 800.0)
    assert np.all((ds["ps"].values - up["ps"].values) < 1000.0)
    # longwave scales with T**4: about -2.7 W m-2 per 100 m
    assert up["rlds"].values[0] == pytest.approx(250.0 * (269.35 / 270.0) ** 4)
    # untouched variables
    np.testing.assert_array_equal(up["pr"].values, ds["pr"].values)
    np.testing.assert_array_equal(up["rsds"].values, ds["rsds"].values)
    assert up.attrs["ref_hgt"] == 3100.0
    assert up.attrs["height_adjusted_from"] == 3000.0
    assert up["tas"].attrs["units"] == "K"
    # no move: identical copy
    same = adjust_to_height(ds, 3000.0, 3000.0)
    np.testing.assert_array_equal(same["tas"].values, ds["tas"].values)
    # humidity, pressure and longwave cannot be moved without the temperature
    with pytest.raises(ForcingError, match="needs the temperature"):
        adjust_to_height(ds.drop_vars("tas"), 3000.0, 3100.0)
    adjust_to_height(ds[["pr", "rsds"]], 3000.0, 3100.0)  # fine without it


def test_adjust_to_height_with_time_varying_gradient_and_pr_gradient():
    ds = _dataset()
    down = adjust_to_height(
        ds, 3000.0, 2900.0, gradients={"tas": "tas_gradient", "pr": 0.001}
    )
    # the fitted gradient per hour, the default where it is NaN
    expected = ds["tas"].values + np.array([0.5, 0.65, 0.8, 0.6])
    np.testing.assert_allclose(down["tas"].values, expected)
    # 100 m down with +0.1 % per metre: 10 % less precipitation
    np.testing.assert_allclose(down["pr"].values, ds["pr"].values * 0.9)
    # the pressure follows the hourly gradient as well (same value for an
    # hour whatever the window it is adjusted in)
    grad = np.where(
        np.isfinite(ds["tas_gradient"].values),
        ds["tas_gradient"].values,
        DEFAULT_GRADIENTS["tas"],
    )
    expected_ps = pressure_at_height(
        ds["ps"].values, 3000.0, 2900.0, ds["tas"].values, grad
    )
    np.testing.assert_allclose(down["ps"].values, expected_ps)
    assert len(set(np.round(down["ps"].values - ds["ps"].values, 3))) == 4
    with pytest.raises(KeyError, match="gradient variable"):
        adjust_to_height(ds, 3000.0, 2900.0, gradients={"tas": "missing"})
