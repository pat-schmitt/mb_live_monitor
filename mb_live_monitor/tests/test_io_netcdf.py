"""Tests for mb_live_monitor.io.netcdf."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from mb_live_monitor.exceptions import DataFileError
from mb_live_monitor.io.netcdf import (
    append_timeseries,
    merge_by_time,
    open_checked,
    validate_timeseries,
    write_netcdf,
)


def make_ds(start, hours, temp0=0.0, prcp=1.0, extra=None):
    time = pd.date_range(start, periods=hours, freq="h")
    data = {
        "temp": ("time", np.arange(hours, dtype="float32") + temp0, {"units": "degC"}),
        "prcp": ("time", np.full(hours, prcp, dtype="float32"), {"units": "kg m-2"}),
    }
    if extra:
        data.update(extra)
    return xr.Dataset(data, coords={"time": time}, attrs={"ref_hgt": 3000.0})


# ---------------------------------------------------------------- validation


def test_validate_rejects_bad_series():
    ok = make_ds("2026-01-01", 3)
    validate_timeseries(ok)
    with pytest.raises(DataFileError, match="no 'time'"):
        validate_timeseries(xr.Dataset({"x": ("y", [1])}))
    with pytest.raises(DataFileError, match="empty"):
        validate_timeseries(ok.isel(time=slice(0, 0)))
    dup = xr.concat([ok, ok.isel(time=[0])], dim="time")
    with pytest.raises(DataFileError, match="duplicate"):
        validate_timeseries(dup)
    with pytest.raises(DataFileError, match="not sorted"):
        validate_timeseries(ok.isel(time=[2, 0, 1]))
    with pytest.raises(DataFileError, match="missing variable"):
        validate_timeseries(ok, required_vars=["temp", "wind"])
    nan = ok.copy()
    nan["temp"] = nan["temp"] * np.nan
    with pytest.raises(DataFileError, match="only NaN"):
        validate_timeseries(nan, required_vars=["temp"])
    with pytest.raises(DataFileError, match="not datetime64"):
        validate_timeseries(
            xr.Dataset({"x": ("time", [1, 2])}, coords={"time": [1, 2]})
        )


def test_validate_gaps(tmp_path):
    full = make_ds("2026-01-01", 10)
    gappy = full.drop_sel(time=full.time.values[[3, 4, 7]])
    validate_timeseries(gappy)  # gaps allowed by default
    with pytest.raises(DataFileError, match="missing time steps") as info:
        validate_timeseries(gappy, allow_gaps=False)
    assert "2026-01-01 03:00:00 to 2026-01-01 04:00:00" in str(info.value)
    validate_timeseries(full, allow_gaps=False)
    # with an explicit step, a coarser series counts as gappy
    with pytest.raises(DataFileError, match="missing time steps"):
        validate_timeseries(
            full.isel(time=slice(None, None, 2)), allow_gaps=False, step="1h"
        )
    validate_timeseries(
        full.isel(time=slice(None, None, 2)), allow_gaps=False, step="2h"
    )
    # a single timestamp has no gaps
    validate_timeseries(full.isel(time=[0]), allow_gaps=False)

    path = tmp_path / "gappy.nc"
    write_netcdf(gappy, path)
    assert open_checked(path).time.size == 7
    with pytest.raises(DataFileError, match="gappy.nc: missing time steps"):
        open_checked(path, allow_gaps=False)
    # daily data that skips a day
    daily = make_ds("2026-01-01", 5).assign_coords(
        time=pd.date_range("2026-01-01", periods=5, freq="D")
    )
    daily = daily.drop_sel(time=daily.time.values[2])
    with pytest.raises(DataFileError, match="2026-01-03"):
        validate_timeseries(daily, allow_gaps=False, step="1D")


def test_open_checked_errors(tmp_path):
    with pytest.raises(DataFileError, match="not found"):
        open_checked(tmp_path / "missing.nc")
    broken = tmp_path / "broken.nc"
    broken.write_bytes(b"this is not netcdf")
    with pytest.raises(DataFileError, match="Could not open"):
        open_checked(broken)


def test_write_and_open_roundtrip(tmp_path):
    ds = make_ds("2026-03-01", 5)
    path = write_netcdf(ds, tmp_path / "sub" / "f.nc")
    back = open_checked(path, required_vars=["temp", "prcp"])
    xr.testing.assert_identical(back.drop_vars("time"), ds.drop_vars("time"))
    assert list(back.time.values) == list(ds.time.values)
    # xarray normalises the units string on read
    assert back.time.encoding["units"].startswith("hours since 2026-01-01")
    assert back.attrs["ref_hgt"] == 3000.0
    assert back["temp"].attrs["units"] == "degC"


# --------------------------------------------------------------------- merge


def test_merge_new_wins_by_default():
    old = make_ds("2026-01-01T00", 6, temp0=0)  # 00..05
    new = make_ds("2026-01-01T04", 4, temp0=100)  # 04..07, overlap 04,05
    result = merge_by_time(old, new)
    assert (result.n_added, result.n_replaced, result.n_total) == (2, 2, 8)
    assert result.changed
    merged = result.dataset
    np.testing.assert_array_equal(
        merged["temp"].values, [0, 1, 2, 3, 100, 101, 102, 103]
    )
    assert merged.attrs == old.attrs
    assert merged["temp"].attrs["units"] == "degC"


def test_merge_old_wins_when_requested():
    old = make_ds("2026-01-01T00", 6, temp0=0)
    new = make_ds("2026-01-01T04", 4, temp0=100)
    result = merge_by_time(old, new, priority="old")
    assert (result.n_added, result.n_replaced) == (2, 0)
    np.testing.assert_array_equal(
        result.dataset["temp"].values, [0, 1, 2, 3, 4, 5, 102, 103]
    )


def test_merge_fills_gaps_and_new_variables_with_nan():
    old = make_ds("2026-01-01T00", 3)
    new = make_ds("2026-01-01T05", 2, extra={"wind": ("time", np.array([7.0, 8.0]))})
    merged = merge_by_time(old, new).dataset
    assert merged.time.size == 5  # 00,01,02 + 05,06 (no artificial fill of 03,04)
    assert np.isnan(merged["wind"].values[:3]).all()
    np.testing.assert_array_equal(merged["wind"].values[3:], [7.0, 8.0])


def test_merge_fills_integer_flags_instead_of_nan():
    """Flag variables one side lacks keep their integer type and get the
    value given (the outer join would make them float with NaN)."""
    old = make_ds("2026-01-01T00", 3)
    new = make_ds(
        "2026-01-01T05",
        2,
        extra={
            "temp_filled": ("time", np.array([3, 3], dtype=np.int8)),
            "lead": ("time", np.array([5, 6], dtype=np.int8)),
        },
    )
    # a flag is recognised by its suffix: 0 (source) where the other lacks it
    plain = merge_by_time(old, new).dataset
    assert plain["temp_filled"].dtype == np.int8
    assert plain["temp_filled"].values.tolist() == [0, 0, 0, 3, 3]
    assert np.isnan(plain["lead"].values[:3]).all()  # no rule for it
    merged = merge_by_time(old, new, int_fill={"lead": -1}).dataset
    assert merged["lead"].dtype == np.int8
    assert merged["lead"].values.tolist() == [-1, -1, -1, 5, 6]
    # global attributes: the old file's win, the new piece's are added
    old.attrs["only_old"] = 1
    new.attrs.update({"only_new": 2, "ref_hgt": -1.0})
    merged = merge_by_time(old, new).dataset
    assert merged.attrs["only_old"] == 1 and merged.attrs["only_new"] == 2
    assert merged.attrs["ref_hgt"] == old.attrs["ref_hgt"]


def test_merge_identical_data_changes_nothing():
    old = make_ds("2026-01-01", 4)
    result = merge_by_time(old, old.isel(time=[1, 2]))
    assert result.n_added == 0 and result.n_replaced == 2 and result.changed
    result = merge_by_time(old, old.isel(time=[1, 2]), priority="old")
    assert not result.changed


# -------------------------------------------------------------------- append


def test_append_creates_then_extends_with_backup(tmp_path):
    path = tmp_path / "historical_climate.nc"
    first = make_ds("2026-01-01T00", 6)
    result = append_timeseries(path, first)
    assert result.n_added == 6 and path.exists()
    assert not (tmp_path / "historical_climate_old.nc").exists()

    second = make_ds("2026-01-01T05", 3, temp0=50)  # replaces 05, adds 06, 07
    result = append_timeseries(path, second, required_vars=["temp", "prcp"])
    assert (result.n_added, result.n_replaced, result.n_total) == (2, 1, 8)
    merged = open_checked(path)
    np.testing.assert_array_equal(merged["temp"].values, [0, 1, 2, 3, 4, 50, 51, 52])
    backup = open_checked(tmp_path / "historical_climate_old.nc")
    assert backup.time.size == 6  # previous version
    assert merged.time.encoding["units"] == backup.time.encoding["units"]


def test_append_without_change_does_not_touch_file(tmp_path):
    path = tmp_path / "f.nc"
    ds = make_ds("2026-01-01", 4)
    append_timeseries(path, ds)
    before = path.stat().st_mtime_ns
    result = append_timeseries(path, ds.isel(time=[1]), priority="old")
    assert not result.changed
    assert path.stat().st_mtime_ns == before
    assert not (tmp_path / "f_old.nc").exists()


def test_append_options(tmp_path):
    path = tmp_path / "f.nc"
    with pytest.raises(DataFileError, match="create=False"):
        append_timeseries(path, make_ds("2026-01-01", 2), create=False)
    append_timeseries(path, make_ds("2026-01-01", 2))
    append_timeseries(path, make_ds("2026-01-01T02", 2), backup=False)
    assert not (tmp_path / "f_old.nc").exists()
    assert open_checked(path).time.size == 4
    with pytest.raises(DataFileError, match="missing variable"):
        append_timeseries(path, make_ds("2026-01-02", 2), required_vars=["wind"])


def test_append_refuses_to_touch_corrupt_file(tmp_path):
    path = tmp_path / "f.nc"
    path.write_bytes(b"garbage")
    with pytest.raises(DataFileError):
        append_timeseries(path, make_ds("2026-01-01", 2))
    assert path.read_bytes() == b"garbage"
