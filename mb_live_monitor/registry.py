"""Plugin registry used for forcing sources, models and importers.

Built-in plugins are imported lazily by name, so importing the package
never pulls in optional dependencies. A plugin registers itself with the
``register`` decorator of its registry when its module is imported::

    from mb_live_monitor.forcing.registry import register

    @register
    class MySource(ForcingSource):
        name = "my_source"
        ...

Third-party plugins only need to be imported once before use.
"""

from __future__ import annotations

import importlib
from collections.abc import Mapping
from typing import Generic, TypeVar

from .exceptions import MissingDependencyError, PluginError

T = TypeVar("T")


class PluginRegistry(Generic[T]):
    """Name -> class mapping with lazy import of built-in plugins."""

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

    def names(self) -> list[str]:
        """All known names: registered plugins and built-ins (even if not loadable)."""
        return sorted(set(self._builtin) | set(self._plugins))

    def is_loaded(self, name: str) -> bool:
        return name in self._plugins

    def get(self, name: str) -> type[T]:
        """Return the class for ``name``, importing a built-in on first use.

        Raises :class:`PluginError` for unknown or not yet implemented names
        and lets :class:`MissingDependencyError` from the plugin's own
        imports pass through unchanged.
        """
        if name in self._plugins:
            return self._plugins[name]
        module = self._builtin.get(name)
        if module is None:
            known = ", ".join(self.names()) or "none"
            raise PluginError(f"Unknown {self.kind} {name!r}. Known: {known}")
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
