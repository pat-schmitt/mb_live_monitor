"""Tests for ForcingFiles (historical/future/daily files of one source)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from mb_live_monitor.exceptions import DataFileError, ForcingError
from mb_live_monitor.forcing import variables as canon
from mb_live_monitor.forcing.files import ForcingFiles
from mb_live_monitor.io.backups import list_dated
from mb_live_monitor.io.netcdf import open_checked
from mb_live_monitor.paths import GlacierPaths
from mb_live_monitor.tests.dummies import synthetic_hourly


def hourly(start: str, hours: int, **kwargs):
    return synthetic_hourly(pd.date_range(start, periods=hours, freq="1h"), **kwargs)


@pytest.fixture
def files(tmp_path) -> ForcingFiles:
    paths = GlacierPaths(tmp_path, "G1")
    paths.forcing_dir("src").mkdir(parents=True)
    return ForcingFiles(paths, "src", variables=["tas", "pr"], keep_forecasts=2)


def test_fill_from_forecasts_and_refetch_from(files, caplog):
    from mb_live_monitor.forcing.fill import SUBSTITUTE

    assert files.refetch_from("2026-06-01") is None
    assert files.fill_from_forecasts("2026-06-03") is None
    files.update_historical(hourly("2026-06-01", 48))  # to 06-02 23:00
    end = pd.Timestamp("2026-06-02T23:00")
    assert files.refetch_from("2026-06-01") == end
    assert files.fill_from_forecasts(end) is None  # nothing missing
    assert files.fill_from_forecasts("2026-06-03T06:00") is None  # no forecast yet

    # an older forecast with lead and a newer one: the newer wins on overlap
    old = hourly("2026-06-02T12:00", 36, offset=1.0)
    old["lead"] = ("time", np.arange(36, dtype=np.int16))
    files.replace_future(old)
    files.replace_future(hourly("2026-06-03T03:00", 24, offset=2.0))
    assert (
        len(files.forecast_files()) == 2 and files.forecast_files()[0] == files.future
    )

    result = files.fill_from_forecasts("2026-06-03T06:00")
    assert result.n_added == 7 and result.n_replaced == 0  # 06-03 00:00..06:00
    ds = open_checked(files.historical)
    assert ds.time.size == 55
    flags = ds["tas_filled"].sel(time=slice("2026-06-02T22:00", None)).values
    assert flags.tolist() == [0, 0] + [SUBSTITUTE] * 7
    # hours 00..02 from the old forecast (offset 1), 03..06 from the new one
    old_hours = ds["tas"].sel(time=slice("2026-06-03T00:00", "2026-06-03T02:00"))
    new_hours = ds["tas"].sel(time=slice("2026-06-03T03:00", "2026-06-03T06:00"))
    np.testing.assert_allclose(
        old_hours.values, old["tas"].sel(time=old_hours.time).values
    )
    assert float(new_hours.isel(time=0)) == pytest.approx(
        float(old["tas"].sel(time="2026-06-03T03:00")) + 1.0
    )
    assert "lead" in ds and int(ds["lead"].sel(time="2026-06-03T01:00")) == 13
    # the newer forecast had no lead: the inserted fill, kept as integer
    assert ds["lead"].dtype.kind == "i"
    assert int(ds["lead"].sel(time="2026-06-03T04:00")) == -1
    # the source's own fills (interpolated etc.) are not asked again
    ds["tas_filled"].loc[{"time": "2026-06-02T10:00"}] = 1
    from mb_live_monitor.io.netcdf import write_netcdf

    write_netcdf(ds, files.historical)
    assert files.refetch_from("2026-06-01") == pd.Timestamp("2026-06-03T00:00")
    assert files.refetch_from("2026-06-01") == pd.Timestamp("2026-06-03T00:00")
    assert files.refetch_from("2026-06-03T04:00") == pd.Timestamp("2026-06-03T04:00")
    # only the holes within the look-back are filled (10:00, 11:00, 12:00)
    assert files.fill_from_forecasts("2026-06-03T12:00", lookback="2h").n_added == 3

    # a forecast file that cannot be read is skipped; the archived one serves
    files.future.write_text("broken")
    with caplog.at_level("WARNING"):
        result = files.fill_from_forecasts("2026-06-03T14:00")
    assert "unusable" in caplog.text
    assert result.n_added == 5  # 07..09 and 13..14 from the archived forecast
    assert files.refetch_from("2026-06-03T07:00") == pd.Timestamp("2026-06-03T07:00")


def test_refetch_from_gap_straddling_the_horizon(files):
    files.update_historical(hourly("2026-06-01", 25))  # to 06-02 00:00
    files.update_historical(hourly("2026-06-02T13:00", 41))  # 13:00 .. 06-04 05:00
    # the gap 01:00..12:00 starts before the horizon and reaches into it
    assert files.refetch_from("2026-06-02T02:00") == pd.Timestamp("2026-06-02T02:00")
    assert files.refetch_from("2026-06-02T13:00") == pd.Timestamp("2026-06-04T05:00")


def test_fill_from_forecasts_flags_missing_extras(files):
    from mb_live_monitor.forcing.fill import MISSING, SUBSTITUTE

    files.update_historical(hourly("2026-06-01", 24))
    with_snw = hourly("2026-06-02", 6, offset=1.0)
    with_snw["snw"] = ("time", np.full(6, 100.0))
    files.replace_future(with_snw)
    files.replace_future(hourly("2026-06-02T06:00", 6, offset=2.0))  # no snw
    files.fill_from_forecasts("2026-06-02T11:00")
    ds = open_checked(files.historical)
    filled = ds.sel(time=slice("2026-06-02", None))
    assert filled["snw_filled"].values.tolist() == [SUBSTITUTE] * 6 + [MISSING] * 6
    assert filled["tas_filled"].values.tolist() == [SUBSTITUTE] * 12
    assert np.isnan(filled["snw"].values[6:]).all()


def test_fill_old_gaps_closes_only_what_the_source_cannot_serve(files, caplog):
    from mb_live_monitor.forcing.fill import INTERPOLATED, SOURCE, TEMPLATE

    assert files.fill_old_gaps("2026-06-10") == 0  # no file yet
    files.update_historical(hourly("2026-06-01", 48))  # to 06-02 23:00
    # a 3 h gap (06-03 00..02), a 12 h gap (06-04 00..11), a NaN row
    files.update_historical(hourly("2026-06-03T03:00", 21))
    with_hole = hourly("2026-06-04T12:00", 60)  # to 06-06 23:00
    with_hole["tas"][5] = np.nan
    files.update_historical(with_hole)
    files.update_historical(hourly("2026-06-08", 24))  # the gap 06-07 is recent
    assert len(files.gaps()) == 4
    n = files.fill_old_gaps("2026-06-07")
    assert n == 3 + 12 + 1
    assert "16 hour(s) before 2026-06-07" in caplog.text
    ds = open_checked(files.historical)
    flags = ds["tas_filled"].to_series()
    assert (flags["2026-06-03T00:00":"2026-06-03T02:00"] == INTERPOLATED).all()
    assert (flags["2026-06-04T00:00":"2026-06-04T11:00"] == TEMPLATE).all()
    assert flags["2026-06-04T17:00"] == INTERPOLATED
    assert flags["2026-06-04T16:00"] == SOURCE and flags["2026-06-04T18:00"] == SOURCE
    assert (ds["pr_filled"].to_series()["2026-06-04T17:00"]) == SOURCE
    assert np.isfinite(ds["tas"].values).all()
    assert files.gaps() == [
        (pd.Timestamp("2026-06-07T00:00"), pd.Timestamp("2026-06-07T23:00"))
    ]
    assert files.fill_old_gaps("2026-06-07") == 0  # nothing old left


def test_update_historical_refreshes_the_attrs_of_the_newest_data(files):
    first = hourly("2026-06-01", 24)
    first.attrs.update(ref_hgt=3000.0, runs="run A", cell_height=3000.0)
    files.update_historical(first)
    second = hourly("2026-06-02", 24)
    second.attrs.update(ref_hgt=2900.0, runs="run B", cell_height=3050.0, extra="x")
    files.update_historical(second)
    attrs = open_checked(files.historical).attrs
    assert attrs["runs"] == "run B" and attrs["cell_height"] == 3050.0
    assert attrs["ref_hgt"] == 3000.0  # the file's height base does not move
    assert attrs["extra"] == "x"


def test_update_historical_merges_newest_wins(files):
    first = files.update_historical(hourly("2026-06-01", 48))
    assert first.n_added == 48 and files.historical.exists()
    assert open_checked(files.historical)["tas"].attrs["units"] == "K"

    overlapping = hourly("2026-06-02", 48, offset=1.0)
    second = files.update_historical(overlapping)
    assert second.n_added == 24 and second.n_replaced == 24
    ds = open_checked(files.historical)
    assert ds.time.size == 72
    # the replaced hours carry the offset of the newer data
    np.testing.assert_allclose(
        ds["tas"].sel(time="2026-06-02T06:00").values,
        overlapping["tas"].sel(time="2026-06-02T06:00").values,
    )
    assert files.historical.with_name("historical_climate_old.nc").exists()


def test_update_historical_rejects_bad_data_before_writing(files):
    files.update_historical(hourly("2026-06-01", 24))
    before = files.historical.stat().st_mtime_ns

    bad = hourly("2026-06-02", 24)
    bad["pr"] = bad["pr"] - 5.0
    with pytest.raises(ForcingError, match="sanity checks"):
        files.update_historical(bad)
    with pytest.raises(ForcingError, match="lacks variable"):
        files.update_historical(hourly("2026-06-02", 24)[["tas"]])
    assert files.historical.stat().st_mtime_ns == before
    assert open_checked(files.historical).time.size == 24


def test_update_historical_accepts_a_flagged_gap_and_keeps_integer_flags(files):
    """A source may deliver a variable without a single value when every
    hour is flagged as not fillable; the flags of a live piece without
    flags become 'source', the run markers 'outside', and the daily file
    carries the day's highest flag, all as integers."""
    from mb_live_monitor.forcing.fill import MISSING, SOURCE, new_flag

    files.update_historical(hourly("2026-06-01", 24))  # live piece, no flags
    gap = hourly("2026-06-02", 24)
    new_flag(gap, "tas")
    new_flag(gap, "pr")
    gap["pr"].values[:] = np.nan
    gap["pr_filled"].values[:] = MISSING
    gap["model"] = ("time", np.full(24, 2, dtype=np.int8))
    gap["snw"] = ("time", np.full(24, 10.0))  # an extra with its own flag
    new_flag(gap, "snw")
    files.update_historical(gap)
    ds = open_checked(files.historical)
    for name in ("tas_filled", "pr_filled", "snw_filled", "model"):
        assert ds[name].dtype == np.int8, name
    assert set(ds["pr_filled"].values[:24]) == {SOURCE}
    assert set(ds["pr_filled"].values[24:]) == {MISSING}
    assert set(ds["snw_filled"].values[:24]) == {SOURCE}
    assert set(ds["model"].values[:24]) == {0}
    # without the flag an empty variable is refused
    bare = hourly("2026-06-03", 24)
    bare["pr"].values[:] = np.nan
    with pytest.raises(ForcingError, match="all values are NaN"):
        files.update_historical(bare)
    daily = open_checked(files.write_daily()["historical"])
    assert daily["pr_filled"].values.tolist() == [SOURCE, MISSING]
    assert daily["pr_filled"].dtype == np.int8
    assert daily["pr_filled"].attrs["cell_methods"].startswith("time: max")
    assert daily["model"].values.tolist() == [0, 2]
    assert np.isnan(daily["pr"].values[1]) and np.isfinite(daily["tas"].values[1])
    # the flagged gap is a gap: reported, not handed to a model
    assert files.missing_days("2026-06-01") == [pd.Timestamp("2026-06-02")]
    assert files.gaps() == [(pd.Timestamp("2026-06-02"), pd.Timestamp("2026-06-02T23"))]
    assert files.complete_until("2026-06-01") == pd.Timestamp("2026-06-01T23")
    assert files.complete_until("2026-06-02T05") is None
    with pytest.raises(ForcingError, match="missing values of \\['pr'\\]"):
        files.load("historical", "2026-06-02", "2026-06-02T23")
    with pytest.raises(ForcingError, match="missing values"):
        files.load("historical", "2026-06-02", "2026-06-02", daily=True)
    files.load("historical", "2026-06-01", "2026-06-01T23")
    # a source without a live feed: the days up to `until` are missing too
    assert files.missing_days("2026-06-01", until="2026-06-04T23") == [
        pd.Timestamp("2026-06-02"),
        pd.Timestamp("2026-06-03"),
        pd.Timestamp("2026-06-04"),
    ]


def test_first_piece_may_be_a_flagged_gap(files):
    """A file created from a chunk that is a flagged gap in one variable
    stays readable and grows."""
    from mb_live_monitor.forcing.fill import MISSING, new_flag

    gap = hourly("2026-06-01", 24)
    new_flag(gap, "pr")
    gap["pr"].values[:] = np.nan
    gap["pr_filled"].values[:] = MISSING
    files.update_historical(gap)
    assert files.coverage().end == pd.Timestamp("2026-06-01T23")
    assert files.write_daily()["historical"].exists()
    files.update_historical(hourly("2026-06-02", 24))
    assert files.coverage().end == pd.Timestamp("2026-06-02T23")
    assert files.missing_days("2026-06-01") == [pd.Timestamp("2026-06-01")]
    assert files.complete_until("2026-06-02") == pd.Timestamp("2026-06-02T23")
    assert files.load("historical", "2026-06-02", "2026-06-02T23").time.size == 24


def test_replace_future_archives_and_prunes(files):
    assert not files.future.exists()
    for day in (1, 2, 3, 4):
        files.replace_future(hourly(f"2026-06-0{day}", 24))
    assert open_checked(files.future).time.values[0] == np.datetime64("2026-06-04")
    archived = list_dated(files.archive_dir, "future_climate", ".nc")
    # keep_forecasts=2, stamped with the start of the archived forecast
    assert [p.name for p in archived] == [
        "future_climate_2026-06-02T000000Z.nc",
        "future_climate_2026-06-03T000000Z.nc",
    ]

    # an unreadable current forecast is still archived (wall-clock stamp)
    files.future.write_bytes(b"garbage")
    files.replace_future(hourly("2026-06-05", 24))
    archived = list_dated(files.archive_dir, "future_climate", ".nc")
    assert len(archived) == 2 and open_checked(files.future).time.size == 24


def test_write_daily_complete_days_only(files):
    assert files.write_daily() == {}
    files.update_historical(hourly("2026-06-01", 60))  # 2.5 days
    files.replace_future(hourly("2026-06-03T12:00", 36))  # half + one full day
    written = files.write_daily()
    assert set(written) == {"historical", "future"}
    hist = open_checked(files.historical_daily)
    assert hist.time.size == 2
    assert hist["pr"].values[0] == pytest.approx(0.5 * 4)
    assert hist["tas"].attrs["cell_methods"].startswith("time: mean")
    fut = open_checked(files.future_daily)
    assert fut.time.size == 1
    assert fut.time.values[0] == np.datetime64("2026-06-04")


def test_coverage(files):
    assert files.coverage() is None
    files.update_historical(hourly("2026-06-01", 24))
    files.update_historical(hourly("2026-06-03", 24))
    cov = files.coverage("historical")
    assert cov.n == 48 and cov.n_missing == 24 and not cov.complete
    with pytest.raises(ValueError):
        files.coverage("past")


def test_load_windows(files):
    with pytest.raises(ForcingError, match="does not exist"):
        files.load()
    files.update_historical(hourly("2026-06-01", 48))

    full = files.load("historical", "2026-06-01", "2026-06-02T23:00")
    assert full.time.size == 48 and set(full.data_vars) == {"tas", "pr"}
    only_tas = files.load(variables=["tas"], t0="2026-06-02")
    assert set(only_tas.data_vars) == {"tas"} and only_tas.time.size == 24

    with pytest.raises(ForcingError, match="starts"):
        files.load(t0="2026-05-31")
    with pytest.raises(ForcingError, match="ends"):
        files.load(t1="2026-06-04")
    with pytest.raises(ForcingError, match="no data"):
        files.load(t0="2026-06-02T05:00", t1="2026-06-02T04:00")

    # a gap inside the file: refused for model input, allowed when asked
    files.update_historical(hourly("2026-06-04", 24))
    with pytest.raises(DataFileError, match="missing time steps"):
        files.load()
    gappy = files.load(require_complete=False)
    assert gappy.time.size == 72
    partial = files.load(require_complete=False, t0="2026-06-04")
    assert partial.time.size == 24


def test_load_daily(files):
    files.update_historical(hourly("2026-06-01", 72))
    files.write_daily()
    daily = files.load(daily=True, t0="2026-06-01", t1="2026-06-03")
    assert daily.time.size == 3
    with pytest.raises(ForcingError, match="ends"):
        files.load(daily=True, t1="2026-06-04")


def test_gaps_missing_days_and_complete_until(files):
    ts = pd.Timestamp
    # nothing yet
    assert files.gaps() == []
    assert files.gaps("2026-06-01") == [(ts("2026-06-01"), ts("2026-06-01"))]
    assert files.complete_until("2026-06-01") is None

    # day 1 arrives, day 2 comes late (an archive one day behind), day 3 is
    # live: the newest data is appended anyway, the hole is reported
    files.update_historical(hourly("2026-06-01", 24))
    files.update_historical(hourly("2026-06-03", 24))
    assert files.gaps() == [(ts("2026-06-02"), ts("2026-06-02T23:00"))]
    assert files.gaps("2026-05-31") == [
        (ts("2026-05-31"), ts("2026-05-31T23:00")),
        (ts("2026-06-02"), ts("2026-06-02T23:00")),
    ]
    assert files.missing_days() == [ts("2026-06-02")]
    assert files.missing_days("2026-05-31") == [ts("2026-05-31"), ts("2026-06-02")]
    # a model may run up to the end of day 1 only, never across the hole
    assert files.complete_until("2026-06-01") == ts("2026-06-01T23:00")
    assert files.complete_until("2026-06-03") == ts("2026-06-03T23:00")
    assert files.complete_until("2026-05-31") is None
    assert files.complete_until("2026-06-04") is None
    with pytest.raises(DataFileError, match="missing time steps"):
        files.load(t0="2026-06-01", t1="2026-06-03T23:00")

    # the backfill closes the hole; the live data around it stays
    files.update_historical(hourly("2026-06-02", 24, offset=2.0))
    assert files.gaps() == [] and files.missing_days() == []
    assert files.complete_until("2026-06-01") == ts("2026-06-03T23:00")
    assert files.load(t0="2026-06-01", t1="2026-06-03T23:00").time.size == 72

    # a single missing hour counts as a missing day for the backfill
    day4 = hourly("2026-06-04", 24).isel(time=[i for i in range(24) if i != 10])
    files.update_historical(day4)
    assert files.missing_days() == [ts("2026-06-04")]
    assert files.complete_until("2026-06-01") == ts("2026-06-04T09:00")
    assert files.write_daily()["historical"].exists()
    assert open_checked(files.historical_daily).time.size == 3  # day 4 incomplete


def test_complete_until_with_start_inside_or_after_a_gap(files):
    ts = pd.Timestamp
    files.update_historical(hourly("2026-06-01", 24))
    files.update_historical(hourly("2026-06-03", 48))
    assert files.gaps() == [(ts("2026-06-02"), ts("2026-06-02T23:00"))]
    # a start that lies in the hole is not covered at all
    assert files.complete_until("2026-06-02") is None
    assert files.complete_until("2026-06-02T12:00") is None
    assert files.complete_until("2026-06-02T23:00") is None
    # a hole before the start does not limit what is covered from there on
    assert files.complete_until("2026-06-03") == ts("2026-06-04T23:00")
    assert files.complete_until("2026-06-01") == ts("2026-06-01T23:00")


def test_load_checks_only_the_requested_window(files):
    files.update_historical(hourly("2026-06-01", 24))
    files.update_historical(hourly("2026-06-03", 48))
    # complete windows before and after the hole load fine
    assert files.load(t0="2026-06-01", t1="2026-06-01T23:00").time.size == 24
    assert files.load(t0="2026-06-03", t1="2026-06-04T23:00").time.size == 48
    # windows touching the hole are refused, also when only t0 or t1 is missing
    for t0, t1 in (
        ("2026-06-01", "2026-06-03T23:00"),
        ("2026-06-01T20:00", "2026-06-03T03:00"),
        ("2026-06-02T23:00", "2026-06-03T05:00"),
        ("2026-06-01T20:00", "2026-06-02"),
        (None, None),
    ):
        with pytest.raises(DataFileError, match="missing time steps"):
            files.load(t0=t0, t1=t1)
    # the same for the daily file
    files.write_daily()
    assert files.load(daily=True, t0="2026-06-03", t1="2026-06-04").time.size == 2
    with pytest.raises(DataFileError, match="missing time steps"):
        files.load(daily=True, t0="2026-06-01", t1="2026-06-03")


def test_real_icon_sample_standardize_and_aggregate(files, data_dir, tmp_path):
    """Raw ICON-CH1 sample -> canonical names -> hourly file -> daily file."""
    with xr.open_dataset(data_dir / "icon_ch1_hourly_sample.nc") as handle:
        raw = handle.load()
    assert set(raw.data_vars) == {"temp", "prcp"}
    assert raw["temp"].attrs["units"] == "degC"

    ds = canon.standardize(
        raw, {"temp": "tas", "prcp": "pr"}, converters={"tas": canon.celsius_to_kelvin}
    )
    assert ds.time.size == 108 and canon.check_ranges(ds) == []
    np.testing.assert_allclose(ds["tas"].values, raw["temp"].values + 273.15)

    files.update_historical(ds)
    daily = open_checked(files.write_daily()["historical"])
    # four complete days; the running fifth day (12 h) is left out
    assert [str(t)[:10] for t in daily.time.values] == [
        "2026-12-09",
        "2026-12-10",
        "2026-12-11",
        "2026-12-12",
    ]
    expect_tas = raw["temp"].to_series().resample("1D").mean() + 273.15
    expect_pr = raw["prcp"].to_series().resample("1D").sum()
    np.testing.assert_allclose(daily["tas"].values, expect_tas.values[:4], rtol=1e-5)
    np.testing.assert_allclose(daily["pr"].values, expect_pr.values[:4], rtol=1e-5)
    assert daily["tas"].attrs["units"] == "K"
    assert daily["tas"].attrs["cell_methods"] == "time: mean (interval: 1 day)"
    assert daily["pr"].attrs["cell_methods"] == "time: sum (interval: 1 day)"
    assert daily["pr"].attrs["standard_name"] == "precipitation_amount"
    # December at 2967 m: well below freezing, a snowy spell (> 50 mm in 4 days)
    assert 250 < float(daily["tas"].mean()) < 275
    assert float(daily["pr"].sum()) > 50 and float(daily["pr"].min()) >= 0

    # one missing hour on 2026-12-11 drops that day from the daily file
    paths = GlacierPaths(tmp_path, "G2")
    paths.forcing_dir("src").mkdir(parents=True)
    other = ForcingFiles(paths, "src", variables=["tas", "pr"])
    other.update_historical(ds.isel(time=[i for i in range(108) if i != 60]))
    assert other.missing_days() == [pd.Timestamp("2026-12-11")]
    gappy = open_checked(other.write_daily()["historical"])
    assert [str(t)[:10] for t in gappy.time.values] == [
        "2026-12-09",
        "2026-12-10",
        "2026-12-12",
    ]
    np.testing.assert_allclose(gappy["tas"].values[:2], daily["tas"].values[:2])
