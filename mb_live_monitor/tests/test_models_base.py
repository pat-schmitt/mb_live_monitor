"""Tests for the model adapter interface, using the dummy model and source."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from mb_live_monitor.config import ForcingConfig, GlacierConfig
from mb_live_monitor.exceptions import ModelError, StateError
from mb_live_monitor.forcing.files import ForcingFiles
from mb_live_monitor.glacier.elevation_bands import ElevationBands
from mb_live_monitor.models.base import RunResult
from mb_live_monitor.paths import GlacierPaths
from mb_live_monitor.smb import compute_smb
from mb_live_monitor.tests.dummies import DummyModel, DummyMonthlyModel, DummySource


@pytest.fixture
def setup(tmp_path, minimal_config):
    minimal_config["forcing"] = {"dummy_source": {"schedule": ["03:00"]}}
    minimal_config["runs"] = [
        {"model": "dummy_model", "forcing": "dummy_source", "options": {"ddf": 4.0}}
    ]
    minimal_config["retention"] = {"states": 2}
    config = GlacierConfig.from_dict(minimal_config)
    paths = GlacierPaths(tmp_path, config.id)
    paths.ensure(config)
    bands = ElevationBands([2800, 3000, 3200], [1e5, 2e5, 1e5], 200.0)
    model = DummyModel(config.runs[0], config, paths)
    return config, paths, bands, model


def test_init_checks_model_name(setup):
    config, paths, _, _ = setup
    other = config.runs[0].model_copy(update={"model": "other"})
    with pytest.raises(ModelError, match="configured for model 'other'"):
        DummyModel(other, config, paths)


def test_locations_and_flags(setup):
    config, paths, bands, model = setup
    assert model.workdir == paths.workdir("dummy_model", "dummy_source")
    assert model.calibration_dir.name == "calibration"
    assert model.state_store.keep == 2
    assert model.state_store.suffix == ".json"
    assert model.daily is True
    assert model.options == {"ddf": 4.0}
    model.setup(bands)
    assert json.loads((model.workdir / "bands.json").read_text()) == [2800, 3000, 3200]


def test_state_roundtrip_and_retention(setup):
    _, _, bands, model = setup
    assert model.load_latest() is None
    state = model.initial_state(bands, "2026-06-01")
    model.save_checked(state, "2026-06-01")
    model.save_checked({"snow": [1.0, 2.0, 3.0]}, "2026-06-02")
    model.save_checked({"snow": [4.0, 5.0, 6.0]}, "2026-06-03")
    day, loaded = model.load_latest()
    assert str(day) == "2026-06-03" and loaded["snow"] == [4.0, 5.0, 6.0]
    day, loaded = model.load_latest(before="2026-06-03")
    assert str(day) == "2026-06-02"
    # retention 2: the first state is gone
    assert len(model.state_store.records()) == 2


def test_save_checked_refuses_implausible_state(setup):
    _, _, _, model = setup
    with pytest.raises(StateError, match="negative"):
        model.save_checked({"snow": [-1.0, 0.0, 0.0]}, "2026-06-01")
    with pytest.raises(StateError, match="no 'snow'"):
        model.save_checked({}, "2026-06-01")
    assert model.state_store.records() == []


def test_check_result(setup):
    _, _, bands, _ = setup
    ok = RunResult(
        None,
        xr.DataArray(np.zeros((2, 3)), dims=("time", "band")),
    )
    assert DummyModel.check_result(ok, bands) is ok
    with pytest.raises(ModelError, match="dims"):
        DummyModel.check_result(
            RunResult(None, xr.DataArray(np.zeros((3, 2)), dims=("band", "time"))),
            bands,
        )
    with pytest.raises(ModelError, match="bands, glacier has"):
        DummyModel.check_result(
            RunResult(None, xr.DataArray(np.zeros((2, 2)), dims=("time", "band"))),
            bands,
        )
    mb = xr.DataArray(np.zeros((2, 3)), dims=("time", "band"))
    series = xr.DataArray(np.zeros(2), dims=("time",))
    assert DummyModel.check_result(
        RunResult(None, mb, components={"acc": series, "melt": mb}, area=series), bands
    )
    with pytest.raises(ModelError, match="unknown component"):
        DummyModel.check_result(RunResult(None, mb, components={"x": series}), bands)
    with pytest.raises(ModelError, match="dims"):
        DummyModel.check_result(
            RunResult(None, mb, components={"acc": mb.transpose()}), bands
        )
    with pytest.raises(ModelError, match="time steps"):
        DummyModel.check_result(
            RunResult(None, mb, components={"acc": series.isel(time=[0])}), bands
        )
    with pytest.raises(ModelError, match="mass must have dims"):
        DummyModel.check_result(RunResult(None, mb, mass=mb), bands)


def test_run_end_to_end(setup):
    """Dummy source -> forcing files -> daily -> dummy model -> smb dataset."""
    _, paths, bands, model = setup
    source = DummySource(ForcingConfig(options={"now": "2026-06-05T23:00"}))
    point = source.grid_point(47.0, 11.0)
    files = ForcingFiles(
        paths, "dummy_source", variables=sorted(model.required_variables)
    )
    files.update_historical(
        source.fetch_archive(point, files.variables, "2026-06-01", "2026-06-05T23:00")
    )
    files.write_daily()

    t0, t1 = pd.Timestamp("2026-06-02"), pd.Timestamp("2026-06-05")
    forcing = files.load(daily=True, t0=t0, t1=t1 - pd.Timedelta("1D"))
    assert forcing.attrs["ref_hgt"] == 3000.0
    state = model.initial_state(bands, t0)
    state["snow"] = [100.0, 100.0, 100.0]
    result = model.check_result(model.run(state, forcing, bands, t0, t1), bands)
    assert result.mb_bands.sizes == {"time": 3, "band": 3}
    # colder with height: the top band melts least
    assert result.mb_bands.sum("time").values[2] > result.mb_bands.sum("time").values[0]
    assert result.diagnostics["melt"] > 0
    assert set(result.components) == {"acc", "melt"}
    assert float(result.components["melt"].sum()) == pytest.approx(
        result.diagnostics["melt"]
    )
    assert model.check_state(result.state) == []
    model.save_checked(result.state, t1)
    assert model.load_latest()[1]["valid_at"] == "2026-06-05"

    ds = compute_smb(result, bands, step=model.time_step)
    assert ds["smb"].size == 3 and ds["melt_bands"].shape == (3, 3)
    np.testing.assert_allclose(
        ds["smb"].values, (ds["acc"] - ds["melt"]).values, rtol=1e-6
    )

    # the monthly variant aggregates the same run to calendar months
    monthly = DummyMonthlyModel(
        model.run_config.model_copy(update={"model": "dummy_monthly"}),
        model.glacier,
        paths,
    )
    assert monthly.time_step == "MS" and monthly.daily
    out = monthly.run(state, forcing, bands, t0, t1)
    assert out.mb_bands.sizes["time"] == 1
    np.testing.assert_allclose(
        out.mb_bands.values[0], result.mb_bands.sum("time").values
    )
    ds_m = compute_smb(out, bands, step=monthly.time_step)
    assert ds_m["time_bnds"].values[0, 1] == np.datetime64("2026-07-01")
