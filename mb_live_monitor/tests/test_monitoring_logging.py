"""Tests for mb_live_monitor.monitoring.logging."""

from __future__ import annotations

import logging

from mb_live_monitor.monitoring.logging import setup_logging


def test_setup_logging_is_idempotent_and_writes_file(tmp_path):
    log_file = tmp_path / "logs" / "mblm.log"
    setup_logging(log_file, level="DEBUG")
    logger = setup_logging(log_file, level="DEBUG")  # second call must not duplicate
    assert len(logger.handlers) == 2
    logging.getLogger("mb_live_monitor.tests").debug("hello from test")
    for handler in logger.handlers:
        handler.flush()
    text = log_file.read_text()
    assert "hello from test" in text
    assert "DEBUG" in text
    assert "mb_live_monitor.tests" in text
    # reset to console only so later tests do not write into tmp_path
    setup_logging(None)


def test_setup_logging_console_only():
    logger = setup_logging(None, level=logging.WARNING)
    assert len(logger.handlers) == 1
    assert logger.level == logging.WARNING
