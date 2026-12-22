"""Dated model states with retention.

Files are named ``state_YYYY-MM-DD<suffix>``; the date is the instant the
state is valid for (00:00 UTC of that day, i.e. the end of the previous
day's run). A state that failed a plausibility check is renamed to
``state_YYYY-MM-DD.invalid<suffix>`` so that recovery skips it but a human
can still inspect it. The newest ``keep`` files are retained.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from ..exceptions import StateError
from ..io.atomic import atomic_replace

logger = logging.getLogger(__name__)

_FILE_RE = re.compile(
    r"^state_(\d{4}-\d{2}-\d{2})(?P<invalid>\.invalid)?(?P<suffix>\..+)$"
)

DateLike = date | datetime | str | pd.Timestamp


def normalize_date(value: DateLike) -> date:
    """Return ``value`` as a :class:`datetime.date`."""
    if isinstance(value, pd.Timestamp):
        return value.date()
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return pd.Timestamp(value).date()


@dataclass(frozen=True, order=True)
class StateRecord:
    """One retained state file."""

    date: date
    path: Path
    valid: bool


class StateStore:
    """Keep the last ``keep`` dated state files of one run in ``directory``."""

    def __init__(
        self, directory: str | Path, *, keep: int = 5, suffix: str = ".nc"
    ) -> None:
        if keep < 1:
            raise ValueError("keep must be >= 1")
        if not suffix.startswith("."):
            raise ValueError("suffix must start with '.'")
        self.directory = Path(directory)
        self.keep = keep
        self.suffix = suffix

    # ----------------------------------------------------------------- naming

    def path_for(self, when: DateLike, *, valid: bool = True) -> Path:
        day = normalize_date(when)
        marker = "" if valid else ".invalid"
        return self.directory / f"state_{day.isoformat()}{marker}{self.suffix}"

    def records(self) -> list[StateRecord]:
        """All retained states, oldest first."""
        if not self.directory.is_dir():
            return []
        found = []
        for path in self.directory.iterdir():
            match = _FILE_RE.match(path.name)
            if not match or match.group("suffix") != self.suffix:
                continue
            found.append(
                StateRecord(
                    date.fromisoformat(match.group(1)),
                    path,
                    match.group("invalid") is None,
                )
            )
        return sorted(found)

    def latest(
        self, *, before: DateLike | None = None, valid_only: bool = True
    ) -> StateRecord | None:
        """Newest state (optionally strictly before ``before``), or None."""
        limit = normalize_date(before) if before is not None else None
        candidates = [
            r
            for r in self.records()
            if (not valid_only or r.valid) and (limit is None or r.date < limit)
        ]
        return candidates[-1] if candidates else None

    def get(self, when: DateLike) -> StateRecord | None:
        day = normalize_date(when)
        for record in self.records():
            if record.date == day and record.valid:
                return record
        return None

    # ---------------------------------------------------------------- writing

    def save(self, when: DateLike, writer: Callable[[Path], None]) -> Path:
        """Store a state via ``writer(tmp_path)``; atomic, then prune.

        ``writer`` receives a temporary path with the configured suffix and
        must create that file. A state already stored for the same date is
        replaced; an ``.invalid`` marker of that date is removed.
        """
        target = self.path_for(when)
        try:
            with atomic_replace(target) as tmp:
                writer(tmp)
        except Exception as exc:
            raise StateError(f"Could not write state {target}: {exc}") from exc
        invalid = self.path_for(when, valid=False)
        invalid.unlink(missing_ok=True)
        logger.info("State saved: %s", target)
        self.prune()
        return target

    def invalidate(self, when: DateLike, reason: str = "") -> Path:
        """Mark the state of ``when`` as implausible (kept for inspection)."""
        source = self.path_for(when)
        if not source.exists():
            raise StateError(f"No state to invalidate: {source}")
        target = self.path_for(when, valid=False)
        source.replace(target)
        if reason:
            target.with_suffix(target.suffix + ".txt").write_text(reason + "\n")
        logger.warning(
            "State %s marked invalid: %s", source.name, reason or "(no reason)"
        )
        return target

    def prune(self) -> list[Path]:
        """Delete everything but the newest ``keep`` states; return removed files."""
        records = self.records()
        removed = []
        for record in records[: max(len(records) - self.keep, 0)]:
            record.path.unlink()
            note = record.path.with_suffix(record.path.suffix + ".txt")
            note.unlink(missing_ok=True)
            removed.append(record.path)
            logger.debug("Pruned state %s", record.path)
        return removed
