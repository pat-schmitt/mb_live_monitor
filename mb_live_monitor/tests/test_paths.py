"""Tests for mb_live_monitor.paths."""

from __future__ import annotations

from pathlib import Path

import pytest

from mb_live_monitor.config import GlacierConfig
from mb_live_monitor.exceptions import ConfigError
from mb_live_monitor.paths import DATA_DIR_ENV, GlacierPaths, resolve_data_dir


def test_resolve_data_dir_precedence(tmp_path, monkeypatch):
    monkeypatch.setenv(DATA_DIR_ENV, str(tmp_path / "from_env"))
    assert resolve_data_dir(tmp_path / "arg") == (tmp_path / "arg").resolve()
    assert resolve_data_dir() == (tmp_path / "from_env").resolve()
    monkeypatch.delenv(DATA_DIR_ENV)
    with pytest.raises(ConfigError, match=DATA_DIR_ENV):
        resolve_data_dir()


def test_layout(tmp_path):
    p = GlacierPaths(tmp_path, "RGI60-11.00897")
    root = tmp_path / "RGI60-11.00897"
    assert p.root == root
    assert p.config_file == root / "glacier.yml"
    assert p.status_file == root / "status.json"
    assert (
        p.historical_climate("icon_ogd")
        == root / "forcing/icon_ogd/historical_climate.nc"
    )
    assert (
        p.future_climate("icon_ogd", daily=True)
        == root / "forcing/icon_ogd/future_climate_daily.nc"
    )
    assert p.forcing_archive_dir("icon_ogd") == root / "forcing/icon_ogd/archive"
    assert p.run_dir("oggm", "icon_ogd") == root / "runs/oggm__icon_ogd"
    assert p.state_dir("oggm", "icon_ogd") == root / "runs/oggm__icon_ogd/state"
    assert (
        p.historical_smb("oggm", "icon_ogd")
        == root / "runs/oggm__icon_ogd/smb/historical_smb.nc"
    )
    assert (
        p.future_smb("cosipy", "icon_ogd")
        == root / "runs/cosipy__icon_ogd/smb/future_smb.nc"
    )
    assert p.default_output_dir == root / "figures"


def test_two_runs_never_share_a_directory(tmp_path):
    p = GlacierPaths(tmp_path, "G")
    dirs = {
        p.run_dir("oggm", "icon_ogd"),
        p.run_dir("cosipy", "icon_ogd"),
        p.run_dir("oggm", "acinn_archive"),
    }
    assert len(dirs) == 3


@pytest.mark.parametrize("bad", ["", "..", "a/b", "../x", ".hidden", "sp ace"])
def test_invalid_components_are_rejected(tmp_path, bad):
    with pytest.raises(ConfigError):
        GlacierPaths(tmp_path, bad)
    p = GlacierPaths(tmp_path, "G")
    with pytest.raises(ConfigError):
        p.forcing_dir(bad)
    with pytest.raises(ConfigError):
        p.run_dir(bad, "src")
    with pytest.raises(ConfigError):
        p.run_dir("model", bad)


def test_ensure_creates_tree(tmp_path, minimal_config):
    config = GlacierConfig.from_dict(minimal_config)
    p = GlacierPaths.for_config(config, tmp_path)
    created = p.ensure(config)
    assert p.static_dir.is_dir()
    assert p.logs_dir.is_dir()
    assert p.forcing_archive_dir("src").is_dir()
    assert p.state_dir("dummy", "src").is_dir()
    assert p.smb_archive_dir("dummy", "src").is_dir()
    assert all(isinstance(c, Path) for c in created)
    # idempotent: second call creates nothing
    assert p.ensure(config) == []


def test_ensure_rejects_foreign_config(tmp_path, minimal_config):
    config = GlacierConfig.from_dict(minimal_config)
    p = GlacierPaths(tmp_path, "OTHER")
    with pytest.raises(ConfigError, match="does not match"):
        p.ensure(config)
