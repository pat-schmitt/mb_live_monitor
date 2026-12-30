"""Tests for mb_live_monitor.config."""

from __future__ import annotations

import copy

import pytest

from mb_live_monitor.config import (
    GlacierConfig,
    expand_env,
    run_key,
    split_run_key,
)
from mb_live_monitor.exceptions import ConfigError


def test_example_config_loads(example_config_path, monkeypatch):
    monkeypatch.delenv("MBLM_OUTPUT_DIR", raising=False)
    monkeypatch.delenv("MBLM_HEALTHCHECK_URL", raising=False)
    config = GlacierConfig.from_yaml(example_config_path)
    assert config.id == "RGI60-11.00897"
    assert set(config.forcing) == {"icon_ogd", "era5"}
    assert config.run_keys == [
        "oggm__icon_ogd",
        "cosipy__icon_ogd",
        "oggm__era5",
    ]
    assert config.live_forcing == ["icon_ogd"]
    # no schedule in the file: the source's default (eight times a day)
    assert config.forcing["icon_ogd"].schedule == [
        f"{h:02d}:30" for h in range(2, 24, 3)
    ]
    assert config.forcing["icon_ogd"].forecast_at == "05:30"
    assert config.forcing["icon_ogd"].options == {"forecast_collection": "icon-ch2"}
    assert config.daily_run_time == "06:30"  # set explicitly, after the forecast
    assert config.forcing["era5"].role == "backfill"
    assert config.forcing["era5"].backfill_interval_days == 7
    # empty defaults become None
    assert config.output_dir is None
    assert config.healthcheck_url is None


def test_minimal_config_defaults(minimal_config):
    config = GlacierConfig.from_dict(minimal_config)
    assert config.elevation_bands.source == "oggm_cluster"
    assert config.elevation_bands.band_height == 30.0
    assert config.retention.states == 5
    assert config.runs[0].key == "dummy__src"
    assert run_key("a", "b") == "a__b"


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda c: c.__setitem__("lat", 95), "lat"),
        (lambda c: c.__setitem__("lon", -200), "lon"),
        (lambda c: c.__setitem__("id", "bad/id"), "directory name"),
        (lambda c: c.__setitem__("id", "../x"), "directory name"),
        (lambda c: c.__setitem__("typo", 1), "typo"),
        (lambda c: c.__setitem__("runs", []), "runs"),
        (lambda c: c.__setitem__("forcing", {}), "forcing"),
        (lambda c: c["forcing"]["src"].__setitem__("schedule", ["25:00"]), "HH:MM"),
        (lambda c: c["forcing"]["src"].__setitem__("schedule", ["3:00"]), "HH:MM"),
        (
            lambda c: c["forcing"]["src"].__setitem__("schedule", ["03:00", "03:00"]),
            "duplicate",
        ),
        (lambda c: c["forcing"]["src"].__setitem__("role", "sometimes"), "role"),
        (
            lambda c: c["forcing"]["src"].__setitem__("backfill_interval_days", 0),
            "backfill_interval_days",
        ),
        (
            lambda c: c["runs"].append({"model": "dummy", "forcing": "nope"}),
            "not defined",
        ),
        (lambda c: c["runs"].append({"model": "dummy", "forcing": "src"}), "twice"),
        (
            lambda c: c.__setitem__("elevation_bands", {"source": "file"}),
            "path is required",
        ),
        (
            lambda c: c.__setitem__("elevation_bands", {"band_height": -5}),
            "band_height",
        ),
        (lambda c: c.__setitem__("daily_run_at", "4:00"), "HH:MM"),
        (
            lambda c: c["forcing"]["src"].__setitem__("role", "backfill"),
            "role 'live'",
        ),
    ],
)
def test_invalid_configs_raise_config_error(minimal_config, mutate, message):
    data = copy.deepcopy(minimal_config)
    mutate(data)
    with pytest.raises(ConfigError, match=message):
        GlacierConfig.from_dict(data)


def test_imported_run(minimal_config):
    minimal_config["forcing"] = {}
    minimal_config["runs"] = [
        {
            "model": "glogem",
            "forcing": "era5",
            "kind": "imported",
            "source": {"importer": "netcdf", "url": "https://example.org/x.nc"},
        }
    ]
    config = GlacierConfig.from_dict(minimal_config)
    run = config.runs[0]
    assert run.imported and run.key == "glogem__era5"
    assert run.source.importer == "netcdf" and run.source.path is None
    assert config.imported_runs == [run] and config.computed_runs == []
    assert config.live_forcing == [] and config.daily_run_time == "04:00"
    assert config.run("glogem__era5") is run
    with pytest.raises(ConfigError, match="unknown run"):
        config.run("x__y")
    # a computed run next to it still needs its forcing and a live source
    minimal_config["runs"].append({"model": "m", "forcing": "src"})
    with pytest.raises(ConfigError, match="not defined under 'forcing'"):
        GlacierConfig.from_dict(minimal_config)
    minimal_config["forcing"] = {"src": {"role": "backfill"}}
    with pytest.raises(ConfigError, match="for computed runs"):
        GlacierConfig.from_dict(minimal_config)


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda c: c["runs"][0].__setitem__("kind", "imported"), "no 'source'"),
        (
            lambda c: c["runs"][0].__setitem__("source", {"importer": "netcdf"}),
            "not 'kind: imported'",
        ),
        (lambda c: c["runs"][0].__setitem__("kind", "guessed"), "kind"),
        (lambda c: c.__setitem__("rgi7_id", "bad id"), "rgi7_id"),
        (lambda c: c["forcing"]["src"].__setitem__("start", "yesterday"), "start"),
    ],
)
def test_invalid_run_kinds(minimal_config, mutate, message):
    data = copy.deepcopy(minimal_config)
    mutate(data)
    with pytest.raises(ConfigError, match=message):
        GlacierConfig.from_dict(data)


def test_new_fields(minimal_config):
    from datetime import date
    from pathlib import Path

    minimal_config["rgi7_id"] = "RGI2000-v7.0-G-11-00897"
    minimal_config["forcing"]["src"]["start"] = "2026-01-01"
    minimal_config["runs"][0]["python"] = "/opt/envs/other/bin/python"
    config = GlacierConfig.from_dict(minimal_config)
    assert config.rgi7_id == "RGI2000-v7.0-G-11-00897"
    assert config.forcing["src"].start == date(2026, 1, 1)
    assert config.runs[0].python == Path("/opt/envs/other/bin/python")
    assert config.runs[0].kind == "computed" and not config.runs[0].imported
    minimal_config["rgi7_id"] = ""
    minimal_config["runs"][0]["python"] = ""
    config = GlacierConfig.from_dict(minimal_config)
    assert config.rgi7_id is None and config.runs[0].python is None


def test_run_key_roundtrip():
    assert split_run_key(run_key("oggm", "icon_ogd")) == ("oggm", "icon_ogd")
    for bad in ["oggm", "__x", "x__", "oggm-icon_ogd"]:
        with pytest.raises(ValueError):
            split_run_key(bad)


@pytest.mark.parametrize("field", ["model", "forcing"])
def test_double_underscore_in_names_is_rejected(minimal_config, field):
    if field == "forcing":
        minimal_config["forcing"] = {"a__b": {}}
        minimal_config["runs"][0]["forcing"] = "a__b"
    else:
        minimal_config["runs"][0]["model"] = "my__model"
    with pytest.raises(ConfigError, match="__"):
        GlacierConfig.from_dict(minimal_config)


def test_schedule_is_sorted(minimal_config):
    minimal_config["forcing"]["src"]["schedule"] = ["21:00", "03:00", "09:00"]
    config = GlacierConfig.from_dict(minimal_config)
    assert config.forcing["src"].schedule == ["03:00", "09:00", "21:00"]


def test_schedule_defaults_to_the_source_default(minimal_config):
    from mb_live_monitor.tests import dummies  # noqa: F401  (registers the dummies)

    minimal_config["forcing"] = {"dummy_source": {}, "src": {}}
    minimal_config["runs"] = [{"model": "dummy", "forcing": "dummy_source"}]
    config = GlacierConfig.from_dict(minimal_config)
    assert config.forcing["dummy_source"].schedule == ["03:00"]
    assert config.forcing["src"].schedule == []  # unknown source: left empty
    assert config.daily_run_time == "03:30"
    minimal_config["forcing"]["dummy_source"] = {"schedule": ["12:00"]}
    config = GlacierConfig.from_dict(minimal_config)
    assert config.forcing["dummy_source"].schedule == ["12:00"]


def test_env_expansion(monkeypatch):
    monkeypatch.setenv("MBLM_TEST_VAR", "/some/where")
    monkeypatch.delenv("MBLM_UNSET_VAR", raising=False)
    assert expand_env("${MBLM_TEST_VAR}/out") == "/some/where/out"
    assert expand_env("${MBLM_UNSET_VAR:-fallback}") == "fallback"
    assert expand_env("${MBLM_UNSET_VAR:-}") == ""
    assert expand_env({"a": ["${MBLM_TEST_VAR}", 1], "b": None}) == {
        "a": ["/some/where", 1],
        "b": None,
    }
    with pytest.raises(ConfigError, match="MBLM_UNSET_VAR"):
        expand_env("${MBLM_UNSET_VAR}")


def test_env_expansion_in_config(minimal_config, monkeypatch):
    monkeypatch.setenv("MBLM_OUT", "/tmp/out")
    minimal_config["output_dir"] = "${MBLM_OUT}/hef"
    config = GlacierConfig.from_dict(minimal_config)
    assert str(config.output_dir) == "/tmp/out/hef"


def test_from_yaml_errors(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        GlacierConfig.from_yaml(tmp_path / "missing.yml")

    empty = tmp_path / "empty.yml"
    empty.write_text("")
    with pytest.raises(ConfigError, match="empty"):
        GlacierConfig.from_yaml(empty)

    broken = tmp_path / "broken.yml"
    broken.write_text("id: [unclosed\n")
    with pytest.raises(ConfigError, match="not valid YAML"):
        GlacierConfig.from_yaml(broken)

    not_mapping = tmp_path / "list.yml"
    not_mapping.write_text("- a\n- b\n")
    with pytest.raises(ConfigError, match="mapping"):
        GlacierConfig.from_yaml(not_mapping)


def test_error_message_names_file_and_field(tmp_path):
    bad = tmp_path / "glacier.yml"
    bad.write_text(
        "id: X\nname: X\nlat: 200\nlon: 0\n"
        "forcing: {s: {}}\nruns: [{model: m, forcing: s}]\n"
    )
    with pytest.raises(ConfigError) as info:
        GlacierConfig.from_yaml(bad)
    text = str(info.value)
    assert "glacier.yml" in text
    assert "lat" in text
