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


def test_option_helpers(caplog):
    class Strict(DummySource):
        name = "strict_dummy"
        known_options = frozenset({"workers", "ratio", "flag", "mode", "now"})

    with caplog.at_level("WARNING"):
        Strict(ForcingConfig(options={"typo": 1}))
    assert "unknown option(s) ['typo']" in caplog.text
    caplog.clear()
    DummySource(ForcingConfig(options={"typo": 1}))  # no known_options: silent
    assert caplog.text == ""

    source = Strict(
        ForcingConfig(
            options={"workers": "4", "ratio": "0.5", "flag": "no", "mode": "fast"}
        )
    )
    assert source.int_option("workers", 1, minimum=1) == 4
    assert source.int_option("missing", 7) == 7
    assert source.float_option("ratio", None) == 0.5
    assert source.float_option("missing", None) is None
    assert source.float_option("ratio", None, minimum=0.5) == 0.5
    with pytest.raises(ForcingError, match="greater than 0.5"):
        source.float_option("ratio", None, minimum=0.5, exclusive=True)
    with pytest.raises(ForcingError, match="at least 1"):
        source.float_option("ratio", None, minimum=1)
    assert source.bool_option("flag", True) is False
    assert source.bool_option("missing", True) is True
    assert source.str_option("mode", "slow", choices=("fast", "slow")) == "fast"
    assert source.str_option("missing", "slow") == "slow"

    bad = Strict(
        ForcingConfig(
            options={"workers": 0, "ratio": "x", "flag": "maybe", "mode": "warp"}
        )
    )
    with pytest.raises(ForcingError, match="at least 1"):
        bad.int_option("workers", 1, minimum=1)
    with pytest.raises(ForcingError, match="needs a number"):
        bad.float_option("ratio", None)
    with pytest.raises(ForcingError, match="true or false"):
        bad.bool_option("flag", True)
    with pytest.raises(ForcingError, match="one of fast, slow"):
        bad.str_option("mode", "slow", choices=("fast", "slow"))
    with pytest.raises(ForcingError, match="whole number"):
        Strict(ForcingConfig(options={"workers": 2.5})).int_option("workers", 1)


def test_check_output_with_gaps():
    hours = pd.DatetimeIndex(
        ["2026-01-01T00:00", "2026-01-01T01:00", "2026-01-01T04:00"]
    )
    with_hole = synthetic_hourly(hours)
    assert DummySource.check_output(with_hole, ["tas"], gaps_ok=True) is with_hole
    two = synthetic_hourly(hours[[0, 2]])
    with pytest.raises(ForcingError, match="time step"):
        DummySource.check_output(two, ["tas"])
    assert DummySource.check_output(two, ["tas"], gaps_ok=True) is two
    odd = synthetic_hourly(pd.DatetimeIndex(["2026-01-01T00:00", "2026-01-01T01:30"]))
    with pytest.raises(ForcingError, match="time step"):
        DummySource.check_output(odd, ["tas"], gaps_ok=True)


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
