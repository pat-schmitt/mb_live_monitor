"""Tests for ``mblm setup``."""

from __future__ import annotations

import pytest
import yaml

from mb_live_monitor.cli import main
from mb_live_monitor.exceptions import ConfigError, DataFileError
from mb_live_monitor.glacier.elevation_bands import ElevationBands
from mb_live_monitor.pipeline.setup import load_bands_file, setup_glacier
from mb_live_monitor.tests import dummies  # noqa: F401


def _write_config(tmp_path, data):
    path = tmp_path / "conf" / "glacier.yml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(data))
    return path


def test_setup_from_bands_file(tmp_path, minimal_config):
    bands_nc = tmp_path / "bands.nc"
    ElevationBands([2800, 2900], [1e5, 2e5], 30.0).save(bands_nc)
    minimal_config["forcing"] = {"dummy_source": {}}
    minimal_config["runs"] = [{"model": "dummy_model", "forcing": "dummy_source"}]
    minimal_config["elevation_bands"] = {"source": "file", "path": str(bands_nc)}
    cfg = _write_config(tmp_path, minimal_config)
    data = tmp_path / "data"

    ctx, report = setup_glacier(cfg, data)
    assert ctx.paths.root == data / "TEST-01"
    assert ctx.config_path == ctx.paths.config_file
    assert ctx.paths.config_file.read_text() == cfg.read_text()
    assert report.config_copied and "2 bands" in report.bands
    assert ctx.paths.elevation_bands_file.exists() and ctx.bands.n == 2
    assert ctx.paths.default_output_dir.is_dir()
    assert "directories created" in report.summary()

    # idempotent: nothing copied, bands kept
    ctx, report = setup_glacier(cfg, data)
    assert not report.config_copied and report.bands.startswith("kept")
    # a changed configuration is copied again, the old one kept
    minimal_config["name"] = "Renamed"
    cfg.write_text(yaml.safe_dump(minimal_config))
    ctx, report = setup_glacier(cfg, data)
    assert report.config_copied
    assert (ctx.paths.root / "glacier_old.yml").exists()
    # --force replaces the bands with another file
    ElevationBands([2800, 2900, 3000], [1e5, 2e5, 3e5], 30.0).save(bands_nc)
    ctx, report = setup_glacier(cfg, data, force=True)
    assert ctx.bands.n == 3


def test_setup_from_oggm_csv_and_errors(tmp_path, minimal_config, data_dir):
    minimal_config["forcing"] = {"dummy_source": {}}
    minimal_config["runs"] = [{"model": "dummy_model", "forcing": "dummy_source"}]
    # source oggm_cluster (default) pointed at an empty local "server"
    minimal_config["elevation_bands"] = {"url": (tmp_path / "empty").as_uri()}
    cfg = _write_config(tmp_path, minimal_config)
    with pytest.raises(ConfigError, match="neither an RGI 6 id"):
        setup_glacier(cfg, tmp_path / "d1")  # TEST-01 is no RGI id
    minimal_config["elevation_bands"]["rgi_id"] = "RGI60-11.00897"
    cfg = _write_config(tmp_path, minimal_config)
    with pytest.raises(DataFileError, match="no preprocessed OGGM directory"):
        setup_glacier(cfg, tmp_path / "d1")
    csv = data_dir / "hef_oggm_elevation_bands.csv"
    ctx, report = setup_glacier(cfg, tmp_path / "d1", bands_file=csv)
    assert ctx.bands.n == 41 and "41 bands" in report.bands
    assert ctx.bands.source == f"file:{csv.name}"
    with pytest.raises(DataFileError):
        load_bands_file(tmp_path / "nope.nc", band_height=30)


def test_setup_cli(tmp_path, minimal_config, data_dir, capsys):
    minimal_config["forcing"] = {"dummy_source": {}}
    minimal_config["runs"] = [{"model": "dummy_model", "forcing": "dummy_source"}]
    minimal_config["elevation_bands"] = {
        "url": (tmp_path / "empty").as_uri(),
        "rgi_id": "RGI60-11.00897",
    }
    cfg = _write_config(tmp_path, minimal_config)
    csv = data_dir / "hef_oggm_elevation_bands.csv"
    args = [str(cfg), "--data-dir", str(tmp_path / "d"), "--bands", str(csv)]
    assert main(["setup", *args]) == 0
    out = capsys.readouterr().out
    assert "41 bands" in out and "next:" in out
    assert main(["setup", str(cfg), "--data-dir", str(tmp_path / "d2")]) == 1
    assert "no preprocessed OGGM directory" in capsys.readouterr().err
