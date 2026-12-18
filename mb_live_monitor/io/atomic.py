"""Atomic file replacement.

A file is first written under a temporary name in the same directory and
then moved over the target with :func:`os.replace`, which is atomic on POSIX
file systems. Readers therefore see either the complete old file or the
complete new file, never a partially written one, and a crash while writing
leaves the old file untouched.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any


@contextmanager
def atomic_replace(path: str | Path) -> Iterator[Path]:
    """Yield a temporary path; on success move it over ``path``.

    The temporary file keeps the suffix of ``path`` (some writers choose the
    format from it) and lives in the same directory (so the final move is a
    rename, not a copy). If the block raises, the temporary file is removed
    and ``path`` is left as it was.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(
        prefix=f".{path.stem}.", suffix=f".tmp{path.suffix}", dir=path.parent
    )
    os.close(fd)
    tmp = Path(name)
    # mkstemp only reserved the name; the writer must create the file, so a
    # writer that silently writes nothing is detected instead of producing
    # an empty target file.
    tmp.unlink()
    try:
        yield tmp
        if not tmp.exists():
            raise FileNotFoundError(f"writer did not create {tmp}")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_text(path: str | Path, text: str, *, encoding: str = "utf-8") -> Path:
    """Atomically write ``text`` to ``path``."""
    path = Path(path)
    with atomic_replace(path) as tmp:
        tmp.write_text(text, encoding=encoding)
    return path


def write_json(path: str | Path, data: Any, *, indent: int = 2) -> Path:
    """Atomically write ``data`` as JSON to ``path``."""
    return write_text(path, json.dumps(data, indent=indent, sort_keys=True) + "\n")
