"""``status.json``: machine readable health of one glacier.

Every pipeline step records its outcome under a step key such as
``forcing:icon_ogd`` or ``run:oggm__icon_ogd:historical``::

    {
      "glacier": "RGI60-11.00897",
      "updated": "2026-12-18T03:12:44",
      "steps": {
        "forcing:icon_ogd": {
          "state": "ok",
          "last_attempt": "2026-12-18T03:12:40",
          "last_success": "2026-12-18T03:12:40",
          "message": null,
          "details": {"end": "2026-12-18T05:00:00"}
        }
      }
    }

States: ``ok`` (last attempt succeeded), ``failed`` (last attempt raised),
``waiting`` (could not run yet, e.g. forcing incomplete), ``stale`` (no
success for longer than expected). The file is written atomically; a
corrupt file is moved aside and started afresh instead of blocking the
pipeline.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Literal

from ..io.atomic import write_json
from ..io.timeseries import utc_now

logger = logging.getLogger(__name__)

State = Literal["ok", "failed", "waiting", "stale"]
STATES: tuple[str, ...] = ("ok", "failed", "waiting", "stale")


def _now_iso() -> str:
    return utc_now().isoformat(timespec="seconds")


def empty_status(glacier_id: str) -> dict[str, Any]:
    return {"glacier": glacier_id, "updated": None, "steps": {}}


def load_status(path: str | Path, glacier_id: str) -> dict[str, Any]:
    """Read ``status.json``; missing or corrupt files yield an empty status."""
    path = Path(path)
    if not path.exists():
        return empty_status(glacier_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "steps" not in data:
            raise ValueError("not a status document")
    except (ValueError, OSError) as exc:
        aside = path.with_suffix(path.suffix + ".corrupt")
        path.replace(aside)
        logger.error("Corrupt status file %s moved to %s (%s)", path, aside, exc)
        return empty_status(glacier_id)
    data.setdefault("glacier", glacier_id)
    return data


def record(
    path: str | Path,
    glacier_id: str,
    step: str,
    state: State,
    *,
    message: str | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record the outcome of ``step`` and write the file back atomically."""
    if state not in STATES:
        raise ValueError(f"unknown state {state!r}; expected one of {STATES}")
    status = load_status(path, glacier_id)
    now = _now_iso()
    entry = status["steps"].setdefault(
        step,
        {
            "state": None,
            "last_attempt": None,
            "last_success": None,
            "message": None,
            "details": {},
        },
    )
    entry["state"] = state
    entry["last_attempt"] = now
    if state == "ok":
        entry["last_success"] = now
    entry["message"] = message
    entry["details"] = details or {}
    status["updated"] = now
    write_json(path, status)
    log = logger.info if state == "ok" else logger.warning
    log(
        "status %s: %s = %s%s",
        glacier_id,
        step,
        state,
        f" ({message})" if message else "",
    )
    return status


def problems(status: dict[str, Any]) -> list[str]:
    """Step keys whose state is not ``ok``."""
    return [k for k, v in status["steps"].items() if v.get("state") != "ok"]


def summary(status: dict[str, Any]) -> str:
    """Plain text table of the status, for ``mblm status``."""
    lines = [f"{status.get('glacier')}  (updated {status.get('updated') or 'never'})"]
    if not status["steps"]:
        lines.append("  no steps recorded yet")
        return "\n".join(lines)
    width = max(len(k) for k in status["steps"])
    for key, entry in sorted(status["steps"].items()):
        state = entry.get("state") or "-"
        success = entry.get("last_success") or "never"
        message = entry.get("message") or ""
        lines.append(f"  {key:<{width}}  {state:<8} last ok {success}  {message}")
    return "\n".join(lines)
