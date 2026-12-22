"""Tests for the plugin registry and the two concrete registries."""

from __future__ import annotations

import pytest

from mb_live_monitor.exceptions import MissingDependencyError, PluginError
from mb_live_monitor.registry import PluginRegistry

PREFIX = "mb_live_monitor.tests."


@pytest.fixture
def registry() -> PluginRegistry:
    return PluginRegistry(
        "thing",
        {
            "planned": "mb_live_monitor.no_such_module",
            "incomplete": "mb_live_monitor.exceptions",
            "missing": PREFIX + "_plugin_missing_dep",
            "broken": PREFIX + "_plugin_broken_import",
        },
    )


def test_register_and_get(registry):
    @registry.register
    class Thing:
        name = "thing_a"

    assert registry.get("thing_a") is Thing
    assert registry.is_loaded("thing_a")
    assert "thing_a" in registry.names()
    # registering the same class again is fine
    registry.register(Thing)


def test_register_requires_name(registry):
    class NoName:
        pass

    with pytest.raises(PluginError, match="no 'name'"):
        registry.register(NoName)


def test_duplicate_name_is_rejected(registry):
    @registry.register
    class A:
        name = "dup"

    class B:
        name = "dup"

    with pytest.raises(PluginError, match="already registered"):
        registry.register(B)


def test_unknown_name(registry):
    with pytest.raises(PluginError, match="Unknown thing 'nope'"):
        registry.get("nope")


def test_planned_builtin(registry):
    with pytest.raises(PluginError, match="not implemented yet"):
        registry.get("planned")


def test_module_that_registers_nothing(registry):
    with pytest.raises(PluginError, match="did not register"):
        registry.get("incomplete")


def test_missing_dependency_propagates(registry):
    with pytest.raises(MissingDependencyError):
        registry.get("missing")


def test_broken_import_propagates(registry):
    with pytest.raises(ModuleNotFoundError, match="this_package_does_not_exist"):
        registry.get("broken")


def test_describe(registry):
    @registry.register
    class Thing:
        name = "thing_a"

    described = dict(registry.describe())
    assert described.pop("broken").startswith("import error (")
    assert described == {
        "thing_a": "loaded",
        "planned": "planned",
        "incomplete": "incomplete",
        "missing": "missing dependency",
    }


def test_forcing_and_model_registries():
    from mb_live_monitor.forcing.registry import get_source
    from mb_live_monitor.forcing.registry import registry as sources
    from mb_live_monitor.models.registry import get_model
    from mb_live_monitor.models.registry import registry as models
    from mb_live_monitor.tests.dummies import DummyModel, DummySource

    assert get_source("dummy_source") is DummySource
    assert get_model("dummy_model") is DummyModel
    assert {"icon_ogd", "acinn_archive", "era5"} <= set(sources.names())
    assert {"oggm", "cosipy"} <= set(models.names())
    with pytest.raises(PluginError, match="not implemented yet"):
        get_source("era5")
    with pytest.raises(PluginError, match="not implemented yet"):
        get_model("oggm")
