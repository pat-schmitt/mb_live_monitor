"""Backup copies of data files.

Two kinds are used throughout the monitor:

* a single ``<name>_old<suffix>`` copy next to the file, replaced on every
  update (quick manual recovery of the previous version), and
* dated copies in an ``archive/`` directory, pruned to the last N
  (the "keep the forecasts of the last five days" idea of the concept).
"""

from __future__ import annotations

import logging
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

_STAMP_FORMAT = "%Y-%m-%dT%H%M%SZ"
_STAMP_RE = re.compile(r"_(\d{4}-\d{2}-\d{2}T\d{6}Z)$")


def old_path(path: str | Path) -> Path:
    """Return the ``_old`` companion of ``path``."""
    path = Path(path)
    return path.with_name(f"{path.stem}_old{path.suffix}")


def rotate_old(path: str | Path) -> Path | None:
    """Copy ``path`` to its ``_old`` companion (replacing a previous one).

    Returns the backup path, or None if ``path`` does not exist yet.
    """
    path = Path(path)
    if not path.exists():
        return None
    target = old_path(path)
    shutil.copy2(path, target)
    logger.debug("Backup of %s written to %s", path, target)
    return target


def dated_backup(
    path: str | Path, archive_dir: str | Path, when: datetime | None = None
) -> Path:
    """Copy ``path`` into ``archive_dir`` with a UTC time stamp in the name."""
    path = Path(path)
    archive_dir = Path(archive_dir)
    archive_dir.mkdir(parents=True, exist_ok=True)
    when = when or datetime.now(UTC)
    stamp = when.astimezone(UTC).strftime(_STAMP_FORMAT)
    target = archive_dir / f"{path.stem}_{stamp}{path.suffix}"
    shutil.copy2(path, target)
    logger.debug("Archived %s as %s", path, target)
    return target


def list_dated(archive_dir: str | Path, stem: str, suffix: str) -> list[Path]:
    """Dated backups of ``<stem><suffix>`` in ``archive_dir``, oldest first."""
    archive_dir = Path(archive_dir)
    if not archive_dir.is_dir():
        return []
    found = []
    for candidate in archive_dir.glob(f"{stem}_*{suffix}"):
        if _STAMP_RE.search(candidate.stem.removeprefix(stem)):
            found.append(candidate)
    return sorted(found)


def prune_dated(
    archive_dir: str | Path, stem: str, suffix: str, keep: int
) -> list[Path]:
    """Delete all but the newest ``keep`` dated backups; return what was removed."""
    if keep < 0:
        raise ValueError("keep must be >= 0")
    backups = list_dated(archive_dir, stem, suffix)
    to_remove = backups[: max(len(backups) - keep, 0)]
    for item in to_remove:
        item.unlink()
        logger.debug("Pruned old backup %s", item)
    return to_remove
