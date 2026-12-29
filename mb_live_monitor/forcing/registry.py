"""Registry of forcing sources.

Built-in sources are imported on first use; add a new one here and under
``environment/`` and ``optional.EXTRAS``. Sources from other distributions
are found through the entry point group ``mb_live_monitor.forcing_sources``
(see docs/adding_a_forcing_source.md).
"""

from __future__ import annotations

from ..registry import PluginRegistry
from .base import ForcingSource

#: name -> module of the built-in sources (imported lazily)
BUILTIN: dict[str, str] = {
    "icon_ogd": "mb_live_monitor.forcing.icon_ogd",
    "era5": "mb_live_monitor.forcing.era5",
}

registry: PluginRegistry[ForcingSource] = PluginRegistry("forcing source", BUILTIN)

#: class decorator for sources
register = registry.register


def get_source(name: str) -> type[ForcingSource]:
    """Return the source class registered under ``name``."""
    return registry.get(name)
