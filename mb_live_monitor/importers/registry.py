"""Registry of importers (built-in names and lazy import)."""

from __future__ import annotations

from ..registry import PluginRegistry
from .base import ResultImporter

#: built-in importers: name -> module that registers it
BUILTIN = {
    "netcdf": "mb_live_monitor.importers.netcdf",
}

registry: PluginRegistry[ResultImporter] = PluginRegistry("importer", BUILTIN)
register = registry.register
get_importer = registry.get
