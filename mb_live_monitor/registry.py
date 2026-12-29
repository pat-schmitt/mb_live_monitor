"""Plugin registry used for forcing sources, models and importers.

Built-in plugins are imported lazily by name, so importing the package
never pulls in optional dependencies. A plugin registers itself with the
``register`` decorator of its registry when its module is imported::

    from mb_live_monitor.forcing.registry import register

    @register
    class MySource(ForcingSource):
        name = "my_source"
        ...

Plugins from other distributions are found in two ways:

* through an **entry point** in the group of their kind
  (:data:`ENTRY_POINT_GROUPS`: ``mb_live_monitor.forcing_sources``,
  ``mb_live_monitor.models``, ``mb_live_monitor.importers``) whose name is
  the plugin name and whose value is the class, for example in the
  distribution's ``pyproject.toml``::

      [project.entry-points."mb_live_monitor.forcing_sources"]
      my_source = "my_package.source:MySource"

  Installing the distribution is enough; the class is imported on first use
  (``mblm forcing list`` shows it next to the built-in sources).
* through the environment variable :data:`PLUGINS_ENV` (``MBLM_PLUGINS``),
  a comma-separated list of modules imported before any command runs
  (for code that is not packaged).
"""

from __future__ import annotations

import importlib
import os
from collections.abc import Mapping
from importlib.metadata import EntryPoint, entry_points
from typing import Generic, TypeVar

from .exceptions import MissingDependencyError, PluginError

T = TypeVar("T")

#: entry point groups by plugin kind
ENTRY_POINT_GROUPS: dict[str, str] = {
    "forcing source": "mb_live_monitor.forcing_sources",
    "model": "mb_live_monitor.models",
    "importer": "mb_live_monitor.importers",
}

#: comma-separated modules to import before any command (plugins outside
#: the package register themselves on import)
PLUGINS_ENV = "MBLM_PLUGINS"


def load_external_plugins() -> list[str]:
    """Import the modules named in :data:`PLUGINS_ENV`; returns their names."""
    names = [n.strip() for n in os.environ.get(PLUGINS_ENV, "").split(",") if n.strip()]
    for name in names:
        try:
            importlib.import_module(name)
        except ImportError as exc:
            raise PluginError(f"{PLUGINS_ENV}: cannot import {name!r}: {exc}") from exc
    return names


def plugin_packages() -> list[str]:
    """Top-level packages of the plugins outside this package, sorted.

    Those named by an entry point of any group and those of the modules in
    :data:`PLUGINS_ENV`; used to give their loggers the handlers of the
    ``mb_live_monitor`` logger (``monitoring.logging.setup_logging``).
    """
    names: set[str] = set()
    for group in ENTRY_POINT_GROUPS.values():
        for ep in entry_points(group=group):
            names.add(ep.module.partition(".")[0])
    for name in os.environ.get(PLUGINS_ENV, "").split(","):
        if name.strip():
            names.add(name.strip().partition(".")[0])
    names.discard("mb_live_monitor")
    return sorted(names)


class PluginRegistry(Generic[T]):
    """Name -> class mapping with lazy import of built-in and entry-point plugins."""

    def __init__(self, kind: str, builtin: Mapping[str, str]) -> None:
        #: human readable kind, used in messages ("forcing source", "model")
        self.kind = kind
        self._builtin = dict(builtin)
        self._plugins: dict[str, type[T]] = {}

    def register(self, cls: type[T]) -> type[T]:
        """Class decorator: register ``cls`` under its ``name`` attribute."""
        name = getattr(cls, "name", None)
        if not isinstance(name, str) or not name:
            raise PluginError(f"{self.kind} class {cls.__name__} defines no 'name'")
        existing = self._plugins.get(name)
        if existing is not None and existing is not cls:
            raise PluginError(
                f"{self.kind} {name!r} is already registered by "
                f"{existing.__module__}.{existing.__qualname__}"
            )
        self._plugins[name] = cls
        return cls

    def entry_points(self) -> dict[str, EntryPoint]:
        """The installed entry points of this kind, by plugin name."""
        group = ENTRY_POINT_GROUPS.get(self.kind)
        if group is None:
            return {}
        return {ep.name: ep for ep in entry_points(group=group)}

    def names(self) -> list[str]:
        """All known names: registered plugins, built-ins (even if not
        loadable) and installed entry points."""
        return sorted(
            set(self._builtin) | set(self._plugins) | set(self.entry_points())
        )

    def is_loaded(self, name: str) -> bool:
        return name in self._plugins

    def get(self, name: str) -> type[T]:
        """Return the class for ``name``, importing a built-in or an entry
        point on first use.

        Raises :class:`PluginError` for unknown or not yet implemented names
        and lets :class:`MissingDependencyError` from the plugin's own
        imports pass through unchanged.
        """
        if name in self._plugins:
            return self._plugins[name]
        module = self._builtin.get(name)
        if module is None:
            return self._load_entry_point(name)
        try:
            importlib.import_module(module)
        except ModuleNotFoundError as exc:
            missing = exc.name or ""
            if missing == module or module.startswith(missing + "."):
                raise PluginError(
                    f"{self.kind} {name!r} is planned but not implemented yet "
                    f"(module {module} does not exist)"
                ) from exc
            raise
        if name not in self._plugins:
            raise PluginError(
                f"module {module} was imported but did not register "
                f"{self.kind} {name!r}"
            )
        return self._plugins[name]

    def _load_entry_point(self, name: str) -> type[T]:
        ep = self.entry_points().get(name)
        if ep is None:
            known = ", ".join(self.names()) or "none"
            raise PluginError(f"Unknown {self.kind} {name!r}. Known: {known}")
        obj = ep.load()  # ImportError / MissingDependencyError pass through
        if name not in self._plugins:
            # the class may register itself on import; if not, do it here
            if not isinstance(obj, type) or getattr(obj, "name", None) != name:
                raise PluginError(
                    f"entry point {ep.value!r} of group {ep.group!r} does not "
                    f"provide a {self.kind} class named {name!r}"
                )
            self.register(obj)
        return self._plugins[name]

    def describe(self) -> list[tuple[str, str]]:
        """``(name, status)`` for every known name.

        Status is ``loaded``, ``planned`` (built-in without module),
        ``missing dependency`` (module needs an extra that is not installed),
        ``incomplete`` (module exists but registers nothing) or
        ``import error`` (the module fails to import for another reason).
        """
        rows = []
        for name in self.names():
            try:
                self.get(name)
                status = "loaded"
            except MissingDependencyError:
                status = "missing dependency"
            except PluginError as exc:
                status = "planned" if "not implemented" in str(exc) else "incomplete"
            except ImportError as exc:
                status = f"import error ({exc})"
            rows.append((name, status))
        return rows
