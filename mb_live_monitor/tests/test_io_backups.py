"""Tests for mb_live_monitor.io.backups."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from mb_live_monitor.io.backups import (
    dated_backup,
    list_dated,
    old_path,
    prune_dated,
    rotate_old,
)


def test_old_path():
    from pathlib import Path

    assert old_path(Path("/x/historical_climate.nc")) == Path(
        "/x/historical_climate_old.nc"
    )


def test_rotate_old(tmp_path):
    src = tmp_path / "f.nc"
    assert rotate_old(src) is None  # nothing to back up yet
    src.write_text("v1")
    backup = rotate_old(src)
    assert backup == tmp_path / "f_old.nc"
    assert backup.read_text() == "v1"
    src.write_text("v2")
    rotate_old(src)
    assert backup.read_text() == "v2"
    assert src.read_text() == "v2"


def test_dated_backups_listed_oldest_first_and_pruned(tmp_path):
    src = tmp_path / "future_climate.nc"
    archive = tmp_path / "archive"
    t0 = datetime(2026, 1, 1, 12, tzinfo=UTC)
    made = []
    for day in range(7):
        src.write_text(f"day{day}")
        made.append(dated_backup(src, archive, when=t0 + timedelta(days=day)))
    assert made[0].name == "future_climate_2026-01-01T120000Z.nc"
    assert list_dated(archive, "future_climate", ".nc") == made
    # unrelated files are ignored
    (archive / "future_climate_notes.nc").write_text("x")
    (archive / "other_2026-01-01T120000Z.nc").write_text("x")
    assert list_dated(archive, "future_climate", ".nc") == made

    removed = prune_dated(archive, "future_climate", ".nc", keep=5)
    assert removed == made[:2]
    assert list_dated(archive, "future_climate", ".nc") == made[2:]
    assert prune_dated(archive, "future_climate", ".nc", keep=5) == []
    assert prune_dated(archive, "future_climate", ".nc", keep=0) == made[2:]
    with pytest.raises(ValueError):
        prune_dated(archive, "future_climate", ".nc", keep=-1)


def test_dated_backup_converts_to_utc(tmp_path):
    src = tmp_path / "f.nc"
    src.write_text("x")
    local = datetime(2026, 6, 1, 14, 30, tzinfo=timezone(timedelta(hours=2)))
    backup = dated_backup(src, tmp_path / "a", when=local)
    assert backup.name == "f_2026-06-01T123000Z.nc"


def test_list_dated_missing_dir(tmp_path):
    assert list_dated(tmp_path / "nope", "f", ".nc") == []
