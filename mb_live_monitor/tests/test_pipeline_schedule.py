"""Tests for crontab rendering."""

from __future__ import annotations

from pathlib import Path

import pytest

from mb_live_monitor.config import GlacierConfig
from mb_live_monitor.pipeline.schedule import (
    HEADER,
    cron_time,
    render_crontab,
    render_glacier,
)


def test_cron_time():
    assert cron_time("03:15") == "15 3"
    assert cron_time("00:00") == "0 0"
    assert cron_time("23:59") == "59 23"


def test_render_glacier(example_config_path, monkeypatch):
    monkeypatch.delenv("MBLM_OUTPUT_DIR", raising=False)
    monkeypatch.delenv("MBLM_HEALTHCHECK_URL", raising=False)
    config = GlacierConfig.from_yaml(example_config_path)
    text = render_glacier(
        config,
        Path("/etc/mblm/hef.yml"),
        wrapper=Path("/opt/mblm/mblm_run.sh"),
        data_dir=Path("/data/mblm"),
    )
    lines = text.splitlines()
    assert lines[0].startswith("# --- RGI60-11.00897 (Hintereisferner)")
    updates = [ln for ln in lines if "forcing update /etc/mblm/hef.yml icon_ogd" in ln]
    # the example sets no schedule: the source's default, eight times a day
    assert [ln.split("  ")[0] for ln in updates] == [
        f"30 {h} * * *" for h in range(2, 24, 3)
    ]
    backfill = [ln for ln in lines if "forcing backfill" in ln]
    assert len(backfill) == 1 and "every 7 day" in backfill[0]
    daily = [ln for ln in lines if "run daily /etc/mblm/hef.yml" in ln]
    assert len(daily) == 1 and daily[0].startswith("30 6 * * *")  # daily_run_at
    assert all(
        "RGI60-11.00897 " in ln
        and ">> /data/mblm/RGI60-11.00897/logs/cron.log 2>&1" in ln
        for ln in updates + backfill + daily
    )
    assert all(ln.split("  ")[1].startswith("/opt/mblm/mblm_run.sh") for ln in updates)


def test_render_glacier_names_a_source_without_schedule(minimal_config):
    config = GlacierConfig.from_dict(minimal_config)
    config.forcing["src"].schedule = []  # as if the plugin failed to load
    text = render_glacier(
        config, Path("/c/g.yml"), wrapper=Path("/w.sh"), data_dir=Path("/d")
    )
    assert "# src: no schedule" in text
    assert "forcing update /c/g.yml src" not in text


def test_daily_run_at_override(minimal_config):
    minimal_config["daily_run_at"] = "05:45"
    config = GlacierConfig.from_dict(minimal_config)
    text = render_glacier(
        config, Path("/c/g.yml"), wrapper=Path("/w.sh"), data_dir=Path("/d")
    )
    assert "45 5 * * *  /w.sh TEST-01 run daily /c/g.yml" in text


def test_render_crontab(minimal_config, tmp_path):
    a = GlacierConfig.from_dict(minimal_config)
    minimal_config["id"] = "TEST-02"
    b = GlacierConfig.from_dict(minimal_config)
    text = render_crontab(
        [(a, tmp_path / "a.yml"), (b, tmp_path / "b.yml")],
        wrapper=tmp_path / "run.sh",
        data_dir=tmp_path,
    )
    assert text.startswith(HEADER)
    assert text.count("run daily") == 2
    assert "# --- TEST-01" in text and "# --- TEST-02" in text


@pytest.mark.parametrize(
    "schedule, expected",
    [(["03:00"], "03:30"), (["23:45", "09:00"], "09:30"), ([], "04:00")],
)
def test_daily_run_time_default(minimal_config, schedule, expected):
    minimal_config["forcing"]["src"]["schedule"] = schedule
    assert GlacierConfig.from_dict(minimal_config).daily_run_time == expected


def test_daily_run_time_wraps_midnight(minimal_config):
    minimal_config["forcing"]["src"]["schedule"] = ["23:45"]
    assert GlacierConfig.from_dict(minimal_config).daily_run_time == "00:15"
