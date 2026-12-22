"""Tests for mb_live_monitor.io.timeseries."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from mb_live_monitor.exceptions import DataFileError
from mb_live_monitor.io.timeseries import (
    coverage,
    find_gaps,
    infer_step,
    to_daily,
    to_index,
    utc_now,
)


def hourly(start="2026-01-01", hours=72, drop=()):
    time = pd.date_range(start, periods=hours, freq="h")
    tas = np.arange(hours, dtype="float32")
    pr = np.ones(hours, dtype="float32")
    ds = xr.Dataset(
        {
            "tas": ("time", tas, {"units": "K"}),
            "pr": ("time", pr, {"units": "kg m-2"}),
            "other": ("time", np.full(hours, 2.0)),
        },
        coords={"time": time},
        attrs={"source": "test"},
    )
    if drop:
        ds = ds.drop_sel(time=[time[i] for i in drop])
    return ds


def test_utc_now_is_naive_and_recent():
    now = utc_now()
    assert now.tzinfo is None
    assert abs((pd.Timestamp.utcnow().tz_localize(None) - now).total_seconds()) < 5


def test_to_index_strips_timezone():
    index = pd.date_range("2026-01-01", periods=2, freq="h", tz="Europe/Vienna")
    out = to_index(index)
    assert out.tz is None
    assert out[0] == pd.Timestamp("2025-12-31T23:00")


def test_infer_step_ignores_gaps():
    ds = hourly(drop=[5, 6, 7])
    assert infer_step(to_index(ds)) == pd.Timedelta("1h")
    with pytest.raises(DataFileError):
        infer_step(pd.DatetimeIndex(["2026-01-01"]))


def test_find_gaps_and_coverage():
    ds = hourly(hours=10, drop=[3, 4, 8])
    gaps = find_gaps(to_index(ds))
    assert gaps == [
        (pd.Timestamp("2026-01-01T03"), pd.Timestamp("2026-01-01T04")),
        (pd.Timestamp("2026-01-01T08"), pd.Timestamp("2026-01-01T08")),
    ]
    cov = coverage(ds)
    assert cov.n == 7
    assert cov.n_missing == 3
    assert not cov.complete
    assert cov.start == pd.Timestamp("2026-01-01T00")
    assert cov.end == pd.Timestamp("2026-01-01T09")
    assert cov.as_dict()["gaps"][0] == ["2026-01-01T03:00:00", "2026-01-01T04:00:00"]
    assert coverage(hourly(hours=5)).complete


def test_to_daily_aggregates_and_labels_at_day_start():
    ds = hourly(hours=48)
    daily = to_daily(ds)
    assert list(daily.time.values) == list(pd.to_datetime(["2026-01-01", "2026-01-02"]))
    np.testing.assert_allclose(
        daily["tas"].values, [11.5, 35.5]
    )  # mean of 0..23, 24..47
    np.testing.assert_allclose(daily["pr"].values, [24.0, 24.0])  # sum
    np.testing.assert_allclose(daily["other"].values, [2.0, 2.0])  # default mean
    assert daily["tas"].attrs["units"] == "K"
    assert "mean" in daily["tas"].attrs["cell_methods"]
    assert daily.attrs["source"] == "test"


def test_to_daily_drops_incomplete_days_by_default():
    ds = hourly(hours=50)  # two full days + 2 h of the third
    assert daily_days(to_daily(ds)) == ["2026-01-01", "2026-01-02"]
    partial = to_daily(ds, complete_days_only=False)
    assert daily_days(partial) == ["2026-01-01", "2026-01-02", "2026-01-03"]
    assert float(partial["pr"].values[-1]) == 2.0

    gappy = hourly(hours=72, drop=[30])  # one hour missing on day 2
    assert daily_days(to_daily(gappy)) == ["2026-01-01", "2026-01-03"]


def test_to_daily_custom_method_and_errors():
    ds = hourly(hours=24)
    daily = to_daily(ds, how={"tas": "max"})
    assert float(daily["tas"].values[0]) == 23.0
    with pytest.raises(ValueError, match="unknown aggregation"):
        to_daily(ds, how={"tas": "median_of_doom"})
    odd = ds.isel(time=slice(None, None, 7))  # 7 h step does not divide a day
    with pytest.raises(DataFileError, match="divide a day"):
        to_daily(odd)


def test_to_daily_all_canonical_variables():
    """Every canonical variable aggregates as forcing/variables.py says."""
    from mb_live_monitor.forcing import variables as canon

    time = pd.date_range("2026-07-01", periods=48, freq="h")
    base = np.arange(48, dtype="float64")
    ds = xr.Dataset(
        {name: ("time", base + i) for i, name in enumerate(canon.CANONICAL)},
        coords={"time": time},
    )
    daily = to_daily(ds, how=canon.daily_aggregation())
    assert daily.time.size == 2
    for i, (name, var) in enumerate(canon.CANONICAL.items()):
        first_day = base[:24] + i
        expected = first_day.sum() if var.daily == "sum" else first_day.mean()
        assert float(daily[name].values[0]) == pytest.approx(expected), name
        assert (
            daily[name].attrs["cell_methods"] == f"time: {var.daily} (interval: 1 day)"
        )
    # amounts are summed, everything else (states, fluxes, fractions) averaged
    assert {n for n, v in canon.CANONICAL.items() if v.daily == "sum"} == {"pr", "prsn"}
    assert canon.daily_aggregation(["tas", "pr"]) == {"tas": "mean", "pr": "sum"}


def daily_days(ds):
    return [str(t)[:10] for t in ds.time.values]
