"""Tests for the mblm command line interface."""

from __future__ import annotations

import json

import pytest

from mb_live_monitor.cli import main


def test_version(capsys):
    with pytest.raises(SystemExit) as info:
        main(["--version"])
    assert info.value.code == 0
    assert capsys.readouterr().out.startswith("mblm ")


def test_config_validate_ok(example_config_path, capsys, monkeypatch):
    monkeypatch.delenv("MBLM_OUTPUT_DIR", raising=False)
    monkeypatch.delenv("MBLM_HEALTHCHECK_URL", raising=False)
    assert main(["config", "validate", str(example_config_path)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("OK:")
    assert "oggm__icon_ogd" in out


def test_config_validate_failure_is_reported(tmp_path, capsys):
    bad = tmp_path / "glacier.yml"
    bad.write_text("id: X\n")
    assert main(["config", "validate", str(bad)]) == 1
    err = capsys.readouterr().err
    assert err.startswith("error:")
    assert "glacier.yml" in err


def test_config_show_is_json(example_config_path, capsys, monkeypatch):
    monkeypatch.delenv("MBLM_OUTPUT_DIR", raising=False)
    monkeypatch.delenv("MBLM_HEALTHCHECK_URL", raising=False)
    assert main(["config", "show", str(example_config_path)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["id"] == "RGI60-11.00897"


def test_config_paths(example_config_path, tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("MBLM_OUTPUT_DIR", raising=False)
    monkeypatch.delenv("MBLM_HEALTHCHECK_URL", raising=False)
    assert (
        main(["config", "paths", str(example_config_path), "--data-dir", str(tmp_path)])
        == 0
    )
    out = capsys.readouterr().out
    assert str(tmp_path / "RGI60-11.00897") in out
    assert "runs/cosipy__icon_ogd/" in out
    assert "forcing/acinn_archive/" in out


def test_config_paths_without_data_dir(example_config_path, capsys, monkeypatch):
    monkeypatch.delenv("MBLM_DATA_DIR", raising=False)
    monkeypatch.delenv("MBLM_OUTPUT_DIR", raising=False)
    monkeypatch.delenv("MBLM_HEALTHCHECK_URL", raising=False)
    assert main(["config", "paths", str(example_config_path)]) == 1
    assert "MBLM_DATA_DIR" in capsys.readouterr().err


def test_status(example_config_path, tmp_path, capsys, monkeypatch):
    from mb_live_monitor.monitoring.status import record

    monkeypatch.delenv("MBLM_OUTPUT_DIR", raising=False)
    monkeypatch.delenv("MBLM_HEALTHCHECK_URL", raising=False)
    args = ["status", str(example_config_path), "--data-dir", str(tmp_path)]
    # nothing recorded yet: exit 0
    assert main(args) == 0
    assert "no steps recorded" in capsys.readouterr().out

    status_file = tmp_path / "RGI60-11.00897" / "status.json"
    record(status_file, "RGI60-11.00897", "forcing:icon_ogd", "ok")
    record(
        status_file, "RGI60-11.00897", "run:oggm__icon_ogd", "failed", message="boom"
    )
    assert main(args) == 1
    out = capsys.readouterr().out
    assert "forcing:icon_ogd" in out and "failed" in out and "boom" in out


def test_cron_render(example_config_path, tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("MBLM_OUTPUT_DIR", raising=False)
    monkeypatch.delenv("MBLM_HEALTHCHECK_URL", raising=False)
    wrapper = tmp_path / "mblm_run.sh"
    wrapper.write_text("#!/bin/sh\n")
    args = [
        "cron",
        "render",
        str(example_config_path),
        "--data-dir",
        str(tmp_path),
        "--wrapper",
        str(wrapper),
    ]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert out.startswith("CRON_TZ=UTC\n")
    assert (
        f"{wrapper} RGI60-11.00897 forcing update {example_config_path} icon_ogd" in out
    )
    assert "run daily" in out

    missing = args[:-1] + [str(tmp_path / "nope.sh")]
    assert main(missing) == 1
    assert "wrapper" in capsys.readouterr().err


def test_external_plugins_env(monkeypatch, capsys):
    monkeypatch.setenv("MBLM_PLUGINS", "mb_live_monitor.tests.dummies, ")
    assert main(["models", "list"]) == 0
    assert "dummy_model" in capsys.readouterr().out
    monkeypatch.setenv("MBLM_PLUGINS", "no_such_module_xyz")
    assert main(["models", "list"]) == 1
    assert "MBLM_PLUGINS" in capsys.readouterr().err


def test_forcing_and_models_list(capsys):
    import mb_live_monitor.tests.dummies  # noqa: F401  (registers the dummies)

    assert main(["forcing", "list"]) == 0
    out = capsys.readouterr().out
    assert "dummy_source" in out and "loaded" in out
    assert "era5" in out and "planned" in out

    assert main(["models", "list"]) == 0
    out = capsys.readouterr().out
    assert "dummy_model" in out and "oggm" in out and "cosipy" in out

    assert main(["importers", "list"]) == 0
    out = capsys.readouterr().out
    assert "netcdf" in out and "dummy_importer" in out and "loaded" in out
