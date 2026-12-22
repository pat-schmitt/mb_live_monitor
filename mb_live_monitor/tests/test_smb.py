"""Tests for the smb format (GlacierMIP4 names, time bounds) and SmbFiles."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from mb_live_monitor.exceptions import DataFileError, ModelError
from mb_live_monitor.glacier.elevation_bands import ElevationBands
from mb_live_monitor.models.base import RunResult
from mb_live_monitor.paths import GlacierPaths
from mb_live_monitor.smb import (
    SmbFiles,
    build_smb_dataset,
    check_smb,
    compute_smb,
    specific_mb,
    time_bounds,
    validate_smb,
)


@pytest.fixture
def bands() -> ElevationBands:
    return ElevationBands([2500, 2530, 2560], [1000, 1000, 2000], 30.0)


def _mb(values, n_bands=3, start="2026-06-01"):
    values = np.asarray(values, dtype="float64")
    return xr.DataArray(
        values,
        dims=("time", "band"),
        coords={
            "time": pd.date_range(start, periods=values.shape[0], freq="1D"),
            "band": np.arange(n_bands),
        },
    )


def test_specific_mb(bands):
    mb = _mb([[-10, -5, 0], [2, 2, 2]])
    spec = specific_mb(mb, bands)
    assert spec.name == "smb"
    np.testing.assert_allclose(spec.values, [-3.75, 2.0])
    with pytest.raises(ModelError, match="bands, glacier has"):
        specific_mb(_mb([[1, 2]], n_bands=2), bands)
    with pytest.raises(ModelError, match="no 'band'"):
        specific_mb(mb.isel(band=0), bands)


def test_time_bounds():
    idx = pd.date_range("2026-06-01", periods=3, freq="1D")
    tb = time_bounds(idx)
    assert tb.dims == ("time", "bnds") and tb.shape == (3, 2)
    assert tb.values[0, 1] == np.datetime64("2026-06-02")
    monthly = time_bounds(pd.date_range("2026-01-01", periods=2, freq="MS"), "MS")
    assert monthly.values[0, 1] == np.datetime64("2026-02-01")
    assert monthly.values[1, 1] == np.datetime64("2026-03-01")
    single = time_bounds(pd.DatetimeIndex(["2026-06-01"]), "1D")
    assert single.values[0, 1] == np.datetime64("2026-06-02")
    with pytest.raises(DataFileError):
        time_bounds(pd.DatetimeIndex(["2026-06-01"]))  # step cannot be inferred


def test_compute_smb_static(bands):
    mb = _mb([[-10, -5, 0], [2, 2, 2]])
    acc = xr.zeros_like(mb) + 2.0
    melt = acc - mb  # [12, 7, 2], [0, 0, 0]
    result = RunResult(None, mb, components={"acc": acc, "melt": melt})
    ds = compute_smb(result, bands, step="1D")
    assert ds["smb"].dims == ("time",) and ds["smb_bands"].dims == ("time", "band")
    np.testing.assert_allclose(ds["smb"].values, [-3.75, 2.0])
    np.testing.assert_allclose(ds["acc"].values, [2.0, 2.0])
    np.testing.assert_allclose(ds["melt"].values, [5.75, 0.0])
    assert "melt_bands" in ds and ds["melt_bands"].dtype == np.float32
    assert ds["time_bnds"].values[1, 1] == np.datetime64("2026-06-03")
    assert ds.time.attrs["bounds"] == "time_bnds"
    np.testing.assert_allclose(ds["area"].values, [4000, 4000])
    assert ds.attrs["geometry"] == "static" and ds.attrs["time_step"] == "1D"
    np.testing.assert_array_equal(ds["band_area"].values, bands.area)
    assert ds["smb"].attrs["units"] == "kg m-2"
    assert "area: mean" in ds["smb"].attrs["cell_methods"]
    assert validate_smb(ds) == []


def test_compute_smb_rejects_bad_results(bands):
    mb = _mb([[-10, -5, 0]])
    with pytest.raises(ModelError, match="NaN"):
        compute_smb(RunResult(None, _mb([[np.nan, 0, 0]])), bands)
    with pytest.raises(ModelError, match="dims"):
        compute_smb(RunResult(None, mb.transpose("band", "time")), bands)
    with pytest.raises(ModelError, match="unknown component"):
        compute_smb(RunResult(None, mb, components={"sublimation": mb}), bands)
    with pytest.raises(ModelError, match="negative"):
        compute_smb(RunResult(None, mb, components={"melt": mb}), bands)
    with pytest.raises(ModelError, match="shape"):
        two_days = _mb([[1, 1, 1], [1, 1, 1]])
        compute_smb(RunResult(None, mb, components={"acc": two_days}), bands)


def test_dynamic_geometry(bands):
    mb = _mb([[-1, -1, -1], [1, 1, 1]])
    area = xr.DataArray([4000.0, 3900.0], dims=("time",), coords={"time": mb.time})
    mass = xr.DataArray([1e9, 0.9e9], dims=("time",), coords={"time": mb.time})
    ds = compute_smb(RunResult(None, mb, area=area, mass=mass), bands)
    assert ds.attrs["geometry"] == "dynamic"
    assert ds["mass"].attrs["units"] == "kg"
    np.testing.assert_allclose(ds["area"].values, [4000.0, 3900.0])


def test_build_without_bands():
    time = pd.date_range("2026-01-01", periods=2, freq="MS")
    ds = build_smb_dataset(
        time, [-100.0, -50.0], step="MS", area=5e6, components={"acc": [10.0, 20.0]}
    )
    assert ds["time_bnds"].values[1, 1] == np.datetime64("2026-03-01")
    assert ds.attrs["time_step"] == "MS" and "band" not in ds.dims
    np.testing.assert_allclose(ds["area"].values, [5e6, 5e6])
    with pytest.raises(DataFileError, match="area is required"):
        build_smb_dataset(time, [1.0, 2.0], step="MS")
    with pytest.raises(DataFileError, match="per band but no bands"):
        build_smb_dataset(
            time, [1.0, 2.0], step="MS", area=1.0, components={"acc": [[1, 2], [3, 4]]}
        )
    with pytest.raises(DataFileError, match="at least one"):
        build_smb_dataset(pd.DatetimeIndex([]), [], step="1D", area=1.0)


def test_validate_and_check_smb(bands):
    ds = compute_smb(RunResult(None, _mb([[-1, -1, -1]])), bands)
    assert check_smb(ds) is ds
    broken = ds.drop_vars("time_bnds")
    assert any("time_bnds" in p for p in validate_smb(broken))
    with pytest.raises(DataFileError, match="time_bnds"):
        check_smb(broken)
    wrong = ds.copy()
    wrong["time_bnds"] = (("time", "bnds"), wrong["time_bnds"].values[:, ::-1])
    assert any("end must be after" in p for p in validate_smb(wrong))
    assert any("'smb' missing" in p for p in validate_smb(ds.drop_vars("smb")))
    neg = ds.copy()
    neg["melt"] = (("time",), [-1.0])
    assert any("negative" in p for p in validate_smb(neg))
    assert validate_smb(xr.Dataset()) == ["smb data: no 'time' coordinate"]


def test_smb_files(tmp_path, bands):
    paths = GlacierPaths(tmp_path, "G1")
    paths.smb_archive_dir("m", "f").mkdir(parents=True)
    files = SmbFiles(paths, "m", "f", keep_forecasts=2)
    assert files.run_key == "m__f"
    assert files.last_time() is None and files.last_end() is None
    with pytest.raises(DataFileError, match="does not exist"):
        files.load()

    first = compute_smb(RunResult(None, _mb([[-1, -1, -1], [0, 0, 0]])), bands)
    assert files.append_historical(first).n_added == 2
    second = compute_smb(
        RunResult(None, _mb([[5, 5, 5], [1, 1, 1]], start="2026-06-02")), bands
    )
    result = files.append_historical(second)
    assert result.n_added == 1 and result.n_replaced == 1
    hist = files.load()
    assert hist.time.size == 3
    np.testing.assert_allclose(hist["smb"].values, [-1, 5, 1])
    # band coordinates are not concatenated along time by the merge
    assert hist["band_area"].dims == ("band",)
    assert hist["time_bnds"].dims == ("time", "bnds")
    assert files.last_time() == pd.Timestamp("2026-06-03")
    assert files.last_end() == pd.Timestamp("2026-06-04")
    assert files.historical.with_name("historical_smb_old.nc").exists()

    for day in (4, 5, 6):
        one = compute_smb(
            RunResult(None, _mb([[1, 1, 1]], start=f"2026-06-0{day}")), bands
        )
        files.replace_future(one)
    archived = sorted(p.name for p in files.archive_dir.iterdir())
    assert archived == [
        "future_smb_2026-06-04T000000Z.nc",
        "future_smb_2026-06-05T000000Z.nc",
    ]
    assert files.load("future").time.values[0] == np.datetime64("2026-06-06")

    with pytest.raises(DataFileError, match="invalid smb"):
        files.append_historical(first.drop_vars("smb"))
    with pytest.raises(ValueError):
        files.path("past")
