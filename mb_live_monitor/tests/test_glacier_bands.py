"""Tests for elevation bands, including the comparison with OGGM."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from mb_live_monitor.exceptions import DataFileError
from mb_live_monitor.glacier.elevation_bands import (
    ElevationBands,
    bands_from_dem,
    nice_edges,
)


def test_bands_properties():
    bands = ElevationBands([2500, 2530, 2560], [1000, 3000, 6000], 30.0, "test")
    assert bands.n == 3
    assert bands.total_area == 10000
    np.testing.assert_allclose(bands.weights, [0.1, 0.3, 0.6])
    assert bands.specific([1.0, 1.0, 1.0]) == pytest.approx(1.0)
    assert bands.specific([[0, 0, 10], [10, 0, 0]]).tolist() == [6.0, 1.0]
    with pytest.raises(ValueError, match="bands, expected"):
        bands.specific([1.0, 2.0])


@pytest.mark.parametrize(
    "height, area, band_height, message",
    [
        ([1, 2], [1], 30, "same length"),
        ([], [], 30, "at least one"),
        ([2, 1], [1, 1], 30, "increasing"),
        ([1, 2], [1, 0], 30, "positive"),
        ([1, 2], [1, np.nan], 30, "positive"),
        ([1, 2], [1, 1], 0, "band_height"),
    ],
)
def test_bands_validation(height, area, band_height, message):
    with pytest.raises(ValueError, match=message):
        ElevationBands(height, area, band_height)


def test_representative_validation():
    with pytest.raises(ValueError, match="representative"):
        ElevationBands([1, 2], [1, 1], 30, representative="median")


def test_save_and_load(tmp_path):
    bands = ElevationBands([2500, 2530], [1000, 3000], 30.0, "unit test", "centre")
    path = tmp_path / "static" / "elevation_bands.nc"
    path.parent.mkdir()
    bands.save(path)
    loaded = ElevationBands.load(path)
    np.testing.assert_array_equal(loaded.height, bands.height)
    np.testing.assert_array_equal(loaded.area, bands.area)
    assert loaded.band_height == 30.0 and loaded.source == "unit test"
    assert loaded.representative == "centre"

    with pytest.raises(DataFileError, match="not found"):
        ElevationBands.load(tmp_path / "missing.nc")
    corrupt = tmp_path / "corrupt.nc"
    corrupt.write_bytes(b"not a netcdf file")
    with pytest.raises(DataFileError):
        ElevationBands.load(corrupt)
    bands.to_dataset().drop_vars("area").to_netcdf(tmp_path / "partial.nc")
    with pytest.raises(DataFileError, match="not a valid"):
        ElevationBands.load(tmp_path / "partial.nc")
    # files written before `representative` existed default to the mean
    ds = bands.to_dataset()
    del ds.attrs["representative"]
    assert ElevationBands.from_dataset(ds).representative == "mean"


def test_nice_edges():
    np.testing.assert_array_equal(
        nice_edges(2505, 2595, 30), [2490, 2520, 2550, 2580, 2610]
    )
    # exact multiples: the top value still gets its own half-open bin
    np.testing.assert_array_equal(
        nice_edges(2490, 2580, 30), [2490, 2520, 2550, 2580, 2610]
    )
    np.testing.assert_array_equal(nice_edges(2520, 2520, 30), [2520, 2550])


def test_bands_from_dem():
    dem = np.array([[2505.0, 2515.0, 2545.0], [2595.0, 2600.0, np.nan]])
    mask = np.array([[True, True, True], [True, False, True]])
    bands = bands_from_dem(dem, mask, dx=10.0, band_height=30.0, source="dem")
    # bins: [2490,2520) 2 px, [2520,2550) 1 px, [2550,2580) empty, [2580,2610) 1 px
    np.testing.assert_array_equal(bands.height, [2510, 2545, 2595])  # mean elevation
    np.testing.assert_array_equal(bands.area, [200, 100, 100])
    assert bands.source == "dem" and bands.representative == "mean"
    centres = bands_from_dem(
        dem, mask, dx=10.0, band_height=30.0, representative="centre"
    )
    np.testing.assert_array_equal(centres.height, [2505, 2535, 2595])

    with pytest.raises(ValueError, match="same shape"):
        bands_from_dem(dem, mask[:1], 10.0)
    with pytest.raises(ValueError, match="no valid"):
        bands_from_dem(dem, np.zeros_like(mask), 10.0)
    with pytest.raises(ValueError, match="positive"):
        bands_from_dem(dem, mask, 0.0)
    with pytest.raises(ValueError, match="representative"):
        bands_from_dem(dem, mask, 10.0, representative="median")
    flat = bands_from_dem(np.full((2, 2), 2520.0), np.ones((2, 2), bool), 1.0)
    assert flat.n == 1 and flat.area[0] == 4.0 and flat.height[0] == 2520.0


# ---------------------------------------------------------------- vs OGGM
#
# Fixture: `topo_smoothed` and `glacier_mask` of OGGM's preprocessed
# directory of Hintereisferner (RGI60-11.00897, level 3, border 80, 50 m
# grid), cropped to the glacier, and OGGM's `elevation_band_flowline.csv`
# recomputed with the pinned OGGM commit (bin size 30 m). Both files were
# made on 2026-12-22; the network test below repeats the comparison with a
# fresh download.


def _oggm_fixture(data_dir):
    with xr.open_dataset(data_dir / "hef_oggm_grid.nc") as ds:
        grid = ds.load()
    table = pd.read_csv(data_dir / "hef_oggm_elevation_bands.csv")
    return grid, table


def test_bands_from_dem_match_oggm_table(data_dir):
    grid, table = _oggm_fixture(data_dir)
    dx, bsize = float(grid.attrs["dx"]), float(grid.attrs["bin_size"])
    mask = grid["glacier_mask"].values == 1
    bands = bands_from_dem(grid["topo_smoothed"].values, mask, dx, band_height=bsize)

    assert bands.n == len(table) == 41
    # areas are pixel counts times dx**2 in both: exact
    np.testing.assert_array_equal(bands.area, table["area"].values)
    assert bands.total_area == pytest.approx(mask.sum() * dx**2)
    # mean elevation per band (OGGM computes it in float64 from the same field)
    np.testing.assert_allclose(bands.height, table["mean_elevation"].values, atol=1e-2)
    # bin centres are OGGM's bin_elevation
    centres = bands_from_dem(
        grid["topo_smoothed"].values,
        mask,
        dx,
        band_height=bsize,
        representative="centre",
    )
    np.testing.assert_array_equal(centres.height, table["bin_elevation"].values)
    # a glacier of ~8 km2 between ~2430 and ~3700 m
    assert 7.5e6 < bands.total_area < 8.5e6
    assert 2400 < bands.height[0] < 2500 and 3600 < bands.height[-1] < 3750


def test_from_oggm_table(data_dir, tmp_path):
    grid, table = _oggm_fixture(data_dir)
    from_csv = ElevationBands.from_oggm_table(data_dir / "hef_oggm_elevation_bands.csv")
    from_df = ElevationBands.from_oggm_table(
        table.iloc[::-1], source="df"
    )  # OGGM order
    for bands in (from_csv, from_df):
        np.testing.assert_array_equal(bands.area, table["area"].values)
        np.testing.assert_allclose(bands.height, table["mean_elevation"].values)
        assert bands.band_height == 30.0 and bands.representative == "mean"
    assert from_df.source == "df"
    # same result as computing the bands from the DEM
    computed = bands_from_dem(
        grid["topo_smoothed"].values, grid["glacier_mask"].values == 1, 50.0
    )
    np.testing.assert_array_equal(computed.area, from_csv.area)

    with pytest.raises(DataFileError, match="not found"):
        ElevationBands.from_oggm_table(tmp_path / "missing.csv")
    bad = tmp_path / "bad.csv"
    bad.write_text("a,b\n1,2\n")
    with pytest.raises(DataFileError, match="lacks columns"):
        ElevationBands.from_oggm_table(bad)
    with pytest.raises(DataFileError, match="not a valid"):
        ElevationBands.from_oggm_table(
            pd.DataFrame({"mean_elevation": [1.0, 2.0], "area": [1.0, -1.0]})
        )


@pytest.mark.network
def test_bands_match_fresh_oggm_prepro(tmp_path):
    """Repeat the comparison with a freshly downloaded OGGM directory."""
    pytest.importorskip("oggm")
    from oggm import cfg, utils, workflow
    from oggm.core import centerlines

    cfg.initialize(logging_level="WARNING")
    cfg.PATHS["working_dir"] = str(tmp_path)
    gdir = workflow.init_glacier_directories(
        ["RGI60-11.00897"],
        from_prepro_level=3,
        prepro_border=80,
        prepro_base_url=utils.DEFAULT_BASE_URL,
    )[0]
    centerlines.elevation_band_flowline(gdir)
    table = pd.read_csv(gdir.get_filepath("elevation_band_flowline"), index_col=0)
    with xr.open_dataset(gdir.get_filepath("gridded_data")) as ds:
        topo = ds["topo_smoothed"].values
        mask = ds["glacier_mask"].values == 1
    bsize = cfg.PARAMS["elevation_band_flowline_binsize"]
    ours = bands_from_dem(topo, mask, gdir.grid.dx, band_height=bsize)
    ref = ElevationBands.from_oggm_table(table, band_height=bsize)
    np.testing.assert_array_equal(ours.area, ref.area)
    np.testing.assert_allclose(ours.height, ref.height, atol=1e-6)
