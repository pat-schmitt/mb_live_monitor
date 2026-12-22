"""Tests for mb_live_monitor.optional."""

from __future__ import annotations

import pytest

from mb_live_monitor.exceptions import MBLMError, MissingDependencyError
from mb_live_monitor.optional import EXTRAS, install_hint, is_available, require


def test_require_returns_installed_module():
    import json

    assert require("json", extra="oggm") is json


def test_require_missing_module_raises_descriptive_error():
    with pytest.raises(MissingDependencyError) as info:
        require("mblm_not_a_real_module_xyz", extra="cosipy", purpose="Running COSIPY")
    message = str(info.value)
    assert "Running COSIPY" in message
    assert "model 'cosipy'" in message
    assert "environment/model-cosipy.yml" in message
    assert "pip install 'mb_live_monitor[cosipy]'" in message
    # usable both as package error and as plain ImportError
    assert isinstance(info.value, ImportError)
    assert isinstance(info.value, MBLMError)


def test_unknown_extra():
    with pytest.raises(ValueError, match="Unknown extra"):
        install_hint("nope")


def test_is_available():
    assert is_available("json")
    assert not is_available("mblm_not_a_real_module_xyz")


def test_every_extra_has_an_environment_file():
    from mb_live_monitor.tests.conftest import REPO_ROOT

    for extra, (_, env_file) in EXTRAS.items():
        assert (REPO_ROOT / env_file).is_file(), f"{extra}: {env_file} missing"
