"""Tests for the forcing source interface, using the dummy source."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mb_live_monitor.config import ForcingConfig
from mb_live_monitor.exceptions import DataFileError, ForcingError
from mb_live_monitor.forcing.base import ForcingSource, GridPoint
from mb_live_monitor.tests.dummies import DummySource, synthetic_hourly


def test_grid_point_attrs():
    point = GridPoint(46.8, 10.8, 3100.0, index=(3, 4), distance_m=250.0)
    attrs = point.as_attrs()
    assert attrs == {
        "ref_lat": 46.8,
        "ref_lon": 10.8,
        "ref_hgt": 3100.0,
        "ref_index": "(3, 4)",
        "ref_distance_m": 250.0,
    }
    assert "ref_index" not in GridPoint(0, 0, 0).as_attrs()


def test_dummy_source_fetches():
    source = DummySource(ForcingConfig(options={"now": "2026-06-10T12:00"}))
    point = source.grid_point(46.8, 10.76)
    latest = source.fetch_latest(point, ["tas", "pr"])
    assert latest.time.size == 49
    assert str(latest.time.values[-1]).startswith("2026-06-10T12:00")
    assert latest.attrs["ref_hgt"] == 3000.0
    assert latest["tas"].attrs["units"] == "K"
    assert latest["tas"].attrs["standard_name"] == "air_temperature"

    since = source.fetch_latest(point, ["tas"], since="2026-06-10T00:00")
    assert since.time.size == 13 and "pr" not in since.data_vars

    forecast = source.fetch_forecast(point, ["tas", "pr"], horizon="2D")
    assert str(forecast.time.values[0]).startswith("2026-06-10T13:00")
    assert forecast.time.size == 48

    archive = source.fetch_archive(point, ["tas"], "2026-01-01", "2026-01-02")
    assert archive.time.size == 25


def test_check_variables():
    source = DummySource()
    assert source.check_variables(["tas"]) == ["tas"]
    with pytest.raises(ForcingError, match="cannot deliver"):
        source.check_variables(["tas", "rsds"])
    with pytest.raises(ForcingError, match="Unknown canonical"):
        source.check_variables(["temp"])


def test_check_output():
    index = pd.date_range("2026-01-01", periods=24, freq="1h")
    good = synthetic_hourly(index)
    assert DummySource.check_output(good, ["tas", "pr"]) is good

    with pytest.raises(DataFileError, match="missing variable"):
        DummySource.check_output(good[["tas"]], ["tas", "pr"])

    three_hourly = synthetic_hourly(pd.date_range("2026-01-01", periods=8, freq="3h"))
    with pytest.raises(ForcingError, match="time step"):
        DummySource.check_output(three_hourly, ["tas"])

    bad = good.copy()
    bad["tas"] = bad["tas"] + 100.0
    with pytest.raises(ForcingError, match="sanity checks"):
        DummySource.check_output(bad, ["tas"])

    single = good.isel(time=[0])
    assert DummySource.check_output(single, ["tas"]).time.size == 1


def test_defaults_of_base_class():
    class Minimal(ForcingSource):
        name = "minimal"
        variables_available = frozenset({"tas"})

        def grid_point(self, lat, lon):
            return GridPoint(lat, lon, 0.0)

        def fetch_latest(self, point, variables, *, since=None):
            return synthetic_hourly(pd.date_range("2026-01-01", periods=2, freq="1h"))

    source = Minimal()
    point = source.grid_point(0, 0)
    assert source.config.schedule == []
    assert source.cache_dir is None
    with pytest.raises(ForcingError, match="no forecast"):
        source.fetch_forecast(point, ["tas"])
    with pytest.raises(ForcingError, match="no archive"):
        source.fetch_archive(point, ["tas"], "2026-01-01", "2026-01-02")
    assert np.isfinite(source.fetch_latest(point, ["tas"])["tas"].values).all()
