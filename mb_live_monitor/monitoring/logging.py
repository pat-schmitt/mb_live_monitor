"""Logging setup shared by the CLI and cron wrappers."""

from __future__ import annotations

import logging
import logging.handlers
import time
from pathlib import Path

from ..registry import plugin_packages

FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
DATE_FORMAT = "%Y-%m-%dT%H:%M:%S"


def setup_logging(
    log_file: str | Path | None = None,
    *,
    level: int | str = logging.INFO,
    max_bytes: int = 5_000_000,
    backup_count: int = 5,
) -> logging.Logger:
    """Configure the ``mb_live_monitor`` logger: console, plus a rotating file.

    The top-level loggers of installed plugin packages
    (:func:`~mb_live_monitor.registry.plugin_packages`) get the same
    handlers and level, so a source or model from another distribution
    logs like the package itself. Calling it twice replaces the handlers
    instead of duplicating them, so it is safe to call from tests and from
    every CLI invocation.
    """
    formatter = logging.Formatter(FORMAT, DATE_FORMAT)
    formatter.converter = time.gmtime  # timestamps in UTC
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_file is not None:
        log_file = Path(log_file)
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            logging.handlers.RotatingFileHandler(
                log_file, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
            )
        )
    for handler in handlers:
        handler.setFormatter(formatter)

    logger = logging.getLogger("mb_live_monitor")
    for name in ["mb_live_monitor", *plugin_packages()]:
        target = logging.getLogger(name)
        target.setLevel(level)
        for handler in list(target.handlers):
            target.removeHandler(handler)
            if target is logger:
                handler.close()
        for handler in handlers:
            target.addHandler(handler)
        target.propagate = False
    return logger
