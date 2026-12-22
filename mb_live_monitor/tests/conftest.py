"""Shared fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = REPO_ROOT / "examples" / "glaciers"
#: small real-data fixtures (a few kB each; see the README in that folder)
DATA = Path(__file__).resolve().parent / "data"


@pytest.fixture(autouse=True)
def _reset_package_logger():
    """Drop handlers the CLI attached during a test (they point at the
    captured streams of that test, which pytest closes afterwards)."""
    yield
    import logging

    logger = logging.getLogger("mb_live_monitor")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.propagate = True


@pytest.fixture
def example_config_path() -> Path:
    return EXAMPLES / "hintereisferner.yml"


@pytest.fixture
def data_dir() -> Path:
    return DATA


@pytest.fixture
def minimal_config() -> dict:
    """Smallest valid configuration as a dict."""
    return {
        "id": "TEST-01",
        "name": "Test Glacier",
        "lat": 47.0,
        "lon": 11.0,
        "forcing": {"src": {"schedule": ["03:00"]}},
        "runs": [{"model": "dummy", "forcing": "src"}],
    }
