"""Tests for mb_live_monitor.io.atomic."""

from __future__ import annotations

import json

import pytest

from mb_live_monitor.io.atomic import atomic_replace, write_json, write_text


def test_write_text_creates_parents_and_leaves_no_temp_files(tmp_path):
    target = tmp_path / "deep" / "file.txt"
    write_text(target, "hello")
    assert target.read_text() == "hello"
    assert sorted(p.name for p in target.parent.iterdir()) == ["file.txt"]


def test_failure_keeps_old_content(tmp_path):
    target = tmp_path / "file.txt"
    target.write_text("old")
    with pytest.raises(RuntimeError):
        with atomic_replace(target) as tmp:
            tmp.write_text("new")
            raise RuntimeError("crash while writing")
    assert target.read_text() == "old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["file.txt"]


def test_writer_that_writes_nothing_is_detected(tmp_path):
    target = tmp_path / "file.nc"
    with pytest.raises(FileNotFoundError):
        with atomic_replace(target):
            pass
    assert not target.exists()
    assert list(tmp_path.iterdir()) == []


def test_temporary_path_keeps_suffix_and_directory(tmp_path):
    target = tmp_path / "data.nc"
    with atomic_replace(target) as tmp:
        assert tmp.suffix == ".nc"
        assert tmp.parent == tmp_path
        tmp.write_bytes(b"x")
    assert target.read_bytes() == b"x"


def test_write_json_sorted_and_terminated(tmp_path):
    target = tmp_path / "s.json"
    write_json(target, {"b": 1, "a": [1, 2]})
    text = target.read_text()
    assert text.endswith("\n")
    assert text.index('"a"') < text.index('"b"')
    assert json.loads(text) == {"a": [1, 2], "b": 1}
