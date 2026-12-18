"""Tests for mb_live_monitor.state.store."""

from __future__ import annotations

from datetime import date, datetime

import pandas as pd
import pytest

from mb_live_monitor.exceptions import StateError
from mb_live_monitor.state.store import StateRecord, StateStore, normalize_date


def writer(text):
    def _write(path):
        path.write_text(text)

    return _write


def test_normalize_date():
    expected = date(2026, 1, 2)
    assert normalize_date("2026-01-02") == expected
    assert normalize_date("2026-01-02T05:00") == expected
    assert normalize_date(datetime(2026, 1, 2, 23)) == expected
    assert normalize_date(pd.Timestamp("2026-01-02")) == expected
    assert normalize_date(expected) == expected


def test_save_latest_and_prune(tmp_path):
    store = StateStore(tmp_path / "state", keep=3)
    assert store.records() == []
    assert store.latest() is None
    for day in range(1, 6):
        path = store.save(f"2026-01-0{day}", writer(f"day {day}"))
        assert path.name == f"state_2026-01-0{day}.nc"
    records = store.records()
    assert [r.date.day for r in records] == [3, 4, 5]  # pruned to keep=3
    assert all(isinstance(r, StateRecord) and r.valid for r in records)
    assert store.latest().path.read_text() == "day 5"
    assert store.latest(before="2026-01-05").date.day == 4
    assert store.latest(before="2026-01-03") is None
    assert store.get("2026-01-04").date.day == 4
    assert store.get("2026-01-01") is None


def test_save_replaces_same_date(tmp_path):
    store = StateStore(tmp_path)
    store.save("2026-02-01", writer("first"))
    store.save("2026-02-01", writer("second"))
    assert len(store.records()) == 1
    assert store.latest().path.read_text() == "second"


def test_failed_writer_leaves_nothing_behind(tmp_path):
    store = StateStore(tmp_path)
    store.save("2026-02-01", writer("good"))

    def bad(path):
        path.write_text("half")
        raise RuntimeError("model crashed")

    with pytest.raises(StateError, match="model crashed"):
        store.save("2026-02-02", bad)
    with pytest.raises(StateError, match="did not create"):
        store.save("2026-02-03", lambda path: None)
    assert [r.date.isoformat() for r in store.records()] == ["2026-02-01"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state_2026-02-01.nc"]


def test_invalidate_is_skipped_by_latest(tmp_path):
    store = StateStore(tmp_path)
    store.save("2026-03-01", writer("ok"))
    store.save("2026-03-02", writer("implausible"))
    marked = store.invalidate("2026-03-02", reason="temp 400 K")
    assert marked.name == "state_2026-03-02.invalid.nc"
    assert (
        (tmp_path / "state_2026-03-02.invalid.nc.txt")
        .read_text()
        .startswith("temp 400")
    )
    assert store.latest().date == date(2026, 3, 1)
    assert store.latest(valid_only=False).date == date(2026, 3, 2)
    assert store.get("2026-03-02") is None
    with pytest.raises(StateError, match="No state"):
        store.invalidate("2026-03-09")
    # saving a new state for that day clears the invalid marker
    store.save("2026-03-02", writer("fixed"))
    assert not marked.exists()
    assert store.latest().date == date(2026, 3, 2)


def test_prune_removes_invalid_notes_and_ignores_foreign_files(tmp_path):
    store = StateStore(tmp_path, keep=1)
    (tmp_path / "README.txt").write_text("not a state")
    (tmp_path / "state_2026-01-01.json").write_text("other suffix")
    store.save("2026-01-01", writer("a"))
    store.invalidate("2026-01-01", "bad")
    store.save("2026-01-02", writer("b"))
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["README.txt", "state_2026-01-01.json", "state_2026-01-02.nc"]


def test_constructor_validation(tmp_path):
    with pytest.raises(ValueError):
        StateStore(tmp_path, keep=0)
    with pytest.raises(ValueError):
        StateStore(tmp_path, suffix="nc")
