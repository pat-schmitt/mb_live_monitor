"""Tests for mb_live_monitor.monitoring.status."""

from __future__ import annotations

import json

import pytest

from mb_live_monitor.monitoring.status import (
    load_status,
    problems,
    record,
    summary,
)


def test_record_and_load(tmp_path):
    path = tmp_path / "status.json"
    status = load_status(path, "G1")
    assert status == {"glacier": "G1", "updated": None, "steps": {}}
    assert problems(status) == []

    record(path, "G1", "forcing:icon_ogd", "ok", details={"end": "2026-01-01T05:00"})
    status = load_status(path, "G1")
    entry = status["steps"]["forcing:icon_ogd"]
    assert entry["state"] == "ok"
    assert entry["last_success"] == entry["last_attempt"]
    assert entry["details"] == {"end": "2026-01-01T05:00"}
    assert status["updated"] == entry["last_attempt"]

    record(path, "G1", "forcing:icon_ogd", "failed", message="HTTP 503")
    status = load_status(path, "G1")
    entry = status["steps"]["forcing:icon_ogd"]
    assert entry["state"] == "failed"
    assert entry["message"] == "HTTP 503"
    assert entry["last_success"] is not None  # kept from the earlier success
    assert entry["details"] == {}
    assert problems(status) == ["forcing:icon_ogd"]


def test_unknown_state_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="unknown state"):
        record(tmp_path / "s.json", "G", "x", "exploded")


def test_corrupt_file_is_moved_aside(tmp_path):
    path = tmp_path / "status.json"
    path.write_text("{not json")
    status = load_status(path, "G")
    assert status["steps"] == {}
    assert (tmp_path / "status.json.corrupt").read_text() == "{not json"
    assert not path.exists()
    path.write_text(json.dumps({"glacier": "G"}))  # valid JSON, wrong shape
    assert load_status(path, "G")["steps"] == {}


def test_summary(tmp_path):
    path = tmp_path / "status.json"
    text = summary(load_status(path, "G"))
    assert "no steps recorded" in text
    record(
        path,
        "G",
        "run:oggm__icon_ogd:historical",
        "waiting",
        message="forcing ends 03:00",
    )
    record(path, "G", "forcing:icon_ogd", "ok")
    text = summary(load_status(path, "G"))
    lines = text.splitlines()
    assert lines[0].startswith("G  (updated 20")
    assert "forcing:icon_ogd" in lines[1] and "ok" in lines[1]
    assert "waiting" in lines[2] and "forcing ends 03:00" in lines[2]
