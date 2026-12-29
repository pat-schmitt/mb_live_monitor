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
    assert {"icon_ogd", "era5"} <= set(sources.names())
    assert {"oggm", "cosipy"} <= set(models.names())
    with pytest.raises(PluginError, match="not implemented yet"):
        get_source("era5")
    with pytest.raises(PluginError, match="not implemented yet"):
        get_model("oggm")


def _fake_entry_points(monkeypatch, *specs: tuple[str, str, str]):
    """Replace the installed entry points by ``(name, value, group)`` ones."""
    from importlib.metadata import EntryPoint

    import mb_live_monitor.registry as module

    eps = [EntryPoint(*spec) for spec in specs]
    monkeypatch.setattr(
        module, "entry_points", lambda group: [e for e in eps if e.group == group]
    )


def test_entry_point_plugins(monkeypatch):
    from mb_live_monitor.tests.dummies import DummySource

    group = "mb_live_monitor.forcing_sources"
    _fake_entry_points(
        monkeypatch,
        (
            "ep_source",
            "mb_live_monitor.tests._plugin_entry_point:EntryPointSource",
            group,
        ),
        ("dummy_source", "mb_live_monitor.tests.dummies:DummySource", group),
        ("wrong_name", "mb_live_monitor.tests.dummies:DummySource", group),
        ("not_a_class", "mb_live_monitor.tests.dummies:register_source", group),
        ("broken", "mb_live_monitor.tests.no_such_module:Thing", group),
        ("missing", "mb_live_monitor.tests._plugin_missing_dep:Thing", group),
    )
    registry = PluginRegistry("forcing source", {"planned": "mb_live_monitor.nope"})
    assert registry.names() == [
        "broken",
        "dummy_source",
        "ep_source",
        "missing",
        "not_a_class",
        "planned",
        "wrong_name",
    ]
    # a class that registers itself on import is found under its name ...
    assert registry.get("dummy_source") is DummySource
    # ... and one that does not is registered by the registry
    cls = registry.get("ep_source")
    assert cls.name == "ep_source" and registry.is_loaded("ep_source")
    assert registry.get("ep_source") is cls
    with pytest.raises(PluginError, match="does not provide a forcing source class"):
        registry.get("wrong_name")
    with pytest.raises(PluginError, match="does not provide"):
        registry.get("not_a_class")
    with pytest.raises(PluginError, match="Unknown forcing source 'nope'"):
        registry.get("nope")
    with pytest.raises(MissingDependencyError):
        registry.get("missing")
    with pytest.raises(ImportError):
        registry.get("broken")
    described = dict(registry.describe())
    assert described["dummy_source"] == "loaded"
    assert described["ep_source"] == "loaded"
    assert described["missing"] == "missing dependency"
    assert described["broken"].startswith("import error (")
    assert described["wrong_name"] == "incomplete"
    # a registry of another kind does not see the group
    assert PluginRegistry("model", {}).names() == []


def test_plugin_packages(monkeypatch):
    from mb_live_monitor.registry import plugin_packages

    _fake_entry_points(
        monkeypatch,
        (
            "a",
            "mb_live_monitor.tests.dummies:DummySource",
            "mb_live_monitor.forcing_sources",
        ),
        ("b", "some_plugin.models.adapter:Model", "mb_live_monitor.models"),
        ("c", "other_plugin:Importer", "mb_live_monitor.importers"),
        ("d", "unrelated:Thing", "console_scripts"),
    )
    monkeypatch.setenv("MBLM_PLUGINS", " env_plugin.module ,, ")
    assert plugin_packages() == ["env_plugin", "other_plugin", "some_plugin"]
    monkeypatch.delenv("MBLM_PLUGINS")
    assert plugin_packages() == ["other_plugin", "some_plugin"]
