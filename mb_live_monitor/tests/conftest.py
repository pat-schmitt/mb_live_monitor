"""Shared fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = REPO_ROOT / "examples" / "glaciers"


@pytest.fixture
def example_config_path() -> Path:
    return EXAMPLES / "hintereisferner.yml"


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
