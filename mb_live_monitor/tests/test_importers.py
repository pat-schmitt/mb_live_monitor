"""Tests for the importers plugin kind."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mb_live_monitor.config import GlacierConfig
from mb_live_monitor.exceptions import ConfigError, DataFileError, ForcingError
from mb_live_monitor.importers.netcdf import NetcdfImporter
from mb_live_monitor.importers.registry import registry
from mb_live_monitor.paths import GlacierPaths
from mb_live_monitor.smb import build_smb_dataset
from mb_live_monitor.tests.dummies import DummyImporter


def _provider_file(path, *, with_bnds=True, name="smb"):
    time = pd.date_range("2026-06-01", periods=10, freq="1D")
    ds = build_smb_dataset(
        time,
        np.linspace(-5, 5, 10),
        step="1D",
        area=3e6,
        components={"acc": np.full(10, 1.0)},
    )
    if not with_bnds:
        ds = ds.drop_vars("time_bnds")
        del ds.time.attrs["bounds"]
    if name != "smb":
        ds = ds.rename({"smb": name})
    ds.to_netcdf(path, encoding={"time": {"units": "hours since 2026-01-01"}})
    return ds


def _imported(minimal_config, tmp_path, source):
    minimal_config["forcing"] = {}
    minimal_config["runs"] = [
        {"model": "glogem", "forcing": "era5", "kind": "imported", "source": source}
    ]
    config = GlacierConfig.from_dict(minimal_config)
    paths = GlacierPaths(tmp_path, config.id)
    paths.ensure(config)
    return config, paths


def test_registry_lists_netcdf():
    assert "netcdf" in registry.names()
    assert registry.get("netcdf") is NetcdfImporter
    assert ("netcdf", "loaded") in registry.describe()


def test_netcdf_importer_from_path(minimal_config, tmp_path):
    _provider_file(tmp_path / "provider.nc")
    config, paths = _imported(
        minimal_config,
        tmp_path,
        {"importer": "netcdf", "path": str(tmp_path / "provider.nc")},
    )
    imp = NetcdfImporter(config.runs[0], config, paths)
    assert imp.run_key == "glogem__era5"
    ds = imp.fetch("2026-06-03", "2026-06-05")
    assert ds.time.size == 3
    assert ds.attrs["importer"] == "netcdf" and "fetched_at" in ds.attrs
    assert ds.attrs["source_path"] == "provider.nc"
    assert imp.cache_file.exists()
    assert imp.fetch().time.size == 10
    with pytest.raises(DataFileError, match="no data"):
        imp.fetch("2027-01-01")


def test_netcdf_importer_rename_and_bounds(minimal_config, tmp_path):
    _provider_file(tmp_path / "p.nc", with_bnds=False, name="climatic_mb")
    config, paths = _imported(
        minimal_config,
        tmp_path,
        {
            "importer": "netcdf",
            "url": (tmp_path / "p.nc").as_uri(),
            "options": {
                "rename": {"climatic_mb": "smb"},
                "time_step": "1D",
                "provider": "Group X",
            },
        },
    )
    imp = NetcdfImporter(config.runs[0], config, paths)
    ds = imp.fetch()
    assert "smb" in ds
    assert ds["time_bnds"].values[0, 1] == np.datetime64("2026-06-02")
    assert ds.attrs["provider"] == "Group X"
    assert ds.attrs["source_url"].startswith("file://")


def test_netcdf_importer_errors(minimal_config, tmp_path):
    config, paths = _imported(
        minimal_config,
        tmp_path,
        {"importer": "netcdf", "path": str(tmp_path / "missing.nc")},
    )
    imp = NetcdfImporter(config.runs[0], config, paths)
    with pytest.raises(ForcingError, match="does not exist"):
        imp.fetch()
    _provider_file(tmp_path / "missing.nc", name="other")
    with pytest.raises(DataFileError, match="no 'smb'"):
        imp.fetch()
    (tmp_path / "missing.nc").write_bytes(b"garbage")
    with pytest.raises(DataFileError, match="cannot open"):
        imp.fetch()

    wrong_rename = _imported(
        minimal_config,
        tmp_path / "b",
        {
            "importer": "netcdf",
            "path": str(tmp_path / "p2.nc"),
            "options": {"rename": {"nope": "smb"}},
        },
    )
    _provider_file(tmp_path / "p2.nc")
    with pytest.raises(DataFileError, match="not in the file"):
        NetcdfImporter(wrong_rename[0].runs[0], *wrong_rename).fetch()

    no_location = _imported(minimal_config, tmp_path / "c", {"importer": "netcdf"})
    with pytest.raises(ForcingError, match="'url' or 'path'"):
        NetcdfImporter(no_location[0].runs[0], *no_location).fetch()

    computed = GlacierConfig.from_dict(
        {
            **minimal_config,
            "forcing": {"src": {}},
            "runs": [{"model": "m", "forcing": "src"}],
        }
    )
    with pytest.raises(ConfigError, match="not an imported run"):
        NetcdfImporter(computed.runs[0], computed, paths)
    with pytest.raises(ConfigError, match="configured for importer"):
        DummyImporter(config.runs[0], config, paths)


def test_dummy_importer(minimal_config, tmp_path):
    config, paths = _imported(
        minimal_config,
        tmp_path,
        {"importer": "dummy_importer", "options": {"now": "2026-06-10", "days": 5}},
    )
    imp = registry.get("dummy_importer")(config.runs[0], config, paths)
    ds = imp.fetch()
    assert ds.time.size == 5 and ds.time.values[-1] == np.datetime64("2026-06-09")
    assert {"smb", "acc", "melt", "area", "time_bnds"} <= set(ds.variables)
    assert ds.attrs["provider"] == "dummy provider"
    assert imp.fetch("2026-06-08").time.size == 2
    with pytest.raises(DataFileError, match="no data"):
        imp.fetch("2026-07-01")
