"""Tests for the canonical forcing variables."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from mb_live_monitor.exceptions import ForcingError
from mb_live_monitor.forcing import variables as canon


def _ds(**data) -> xr.Dataset:
    index = pd.date_range("2026-01-01", periods=4, freq="1h")
    return xr.Dataset(
        {k: ("time", np.asarray(v, dtype="float64")) for k, v in data.items()},
        coords={"time": index},
    )


def test_get_and_check_names():
    assert canon.get("tas").units == "K"
    assert canon.get("tas").standard_name == "air_temperature"
    assert canon.get("pr").daily == "sum"
    assert canon.check_names(["tas", "pr"]) == ["tas", "pr"]
    with pytest.raises(ForcingError, match="Unknown canonical variable"):
        canon.get("temp")
    with pytest.raises(ForcingError, match="t2m"):
        canon.check_names(["tas", "t2m"])


def test_canonical_set_is_cf_like():
    for var in canon.CANONICAL.values():
        assert var.standard_name and var.units
        assert var.daily in {"mean", "sum"}
        assert var.valid_range[0] < var.valid_range[1]
        assert (var.kind == "accumulated") == (var.daily == "sum")


def test_daily_aggregation():
    assert canon.daily_aggregation(["tas", "pr"]) == {"tas": "mean", "pr": "sum"}
    assert set(canon.daily_aggregation()) == set(canon.CANONICAL)


def test_apply_attrs_and_ranges():
    ds = canon.apply_attrs(
        _ds(tas=[271, 272, 273, 274], pr=[0, 0, 1, 0], other=[9] * 4)
    )
    assert ds["tas"].attrs["units"] == "K"
    assert ds["tas"].attrs["standard_name"] == "air_temperature"
    assert ds["pr"].attrs["kind"] == "accumulated"
    assert "units" not in ds["other"].attrs
    assert canon.check_ranges(ds) == []

    bad = _ds(tas=[271, 272, 273, 400], pr=[-1, 0, 0, 0])
    problems = canon.check_ranges(bad, ["tas", "pr"])
    assert len(problems) == 2
    assert any("'tas'" in p and "above" in p for p in problems)
    assert any("'pr'" in p and "below" in p for p in problems)

    nan = _ds(tas=[np.nan] * 4)
    assert canon.check_ranges(nan, ["tas"]) == ["'tas': all values are NaN"]
    assert canon.check_ranges(nan, ["tas"], allow_all_nan=["tas"]) == []


def test_standardize():
    ds = _ds(
        T_2M=[0, 1, 2, 3], TOT_PREC=[0, 1, 0, 0], PS=[700, 701, 702, 703], X=[1] * 4
    )
    out = canon.standardize(
        ds,
        {"T_2M": "tas", "TOT_PREC": "pr", "PS": "ps"},
        converters={"tas": canon.celsius_to_kelvin, "ps": canon.hpa_to_pa},
    )
    assert set(out.data_vars) == {"tas", "pr", "ps"}
    np.testing.assert_allclose(out["tas"].values, [273.15, 274.15, 275.15, 276.15])
    np.testing.assert_allclose(out["ps"].values, [70000, 70100, 70200, 70300])
    assert out["tas"].attrs["units"] == "K"
    assert canon.check_ranges(out) == []

    kept = canon.standardize(ds, {"T_2M": "tas"}, keep_others=True)
    assert "X" in kept.data_vars

    with pytest.raises(ForcingError, match="not in dataset"):
        canon.standardize(ds, {"nope": "tas"})
    with pytest.raises(ForcingError, match="Unknown canonical"):
        canon.standardize(ds, {"T_2M": "temperature"})


def test_converters_roundtrip():
    da = xr.DataArray([0.0, 10.0])
    np.testing.assert_allclose(canon.kelvin_to_celsius(canon.celsius_to_kelvin(da)), da)
    np.testing.assert_allclose(canon.fraction_to_percent(xr.DataArray([0.25])), [25.0])
