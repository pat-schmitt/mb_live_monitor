"""Registry of model adapters.

Built-in adapters are imported on first use; add a new one here and under
``environment/`` and ``optional.EXTRAS`` (see docs/adding_a_model.md).
"""

from __future__ import annotations

from ..registry import PluginRegistry
from .base import MassBalanceModel

#: name -> module of the built-in adapters (imported lazily)
BUILTIN: dict[str, str] = {
    "oggm": "mb_live_monitor.models.oggm",
    "cosipy": "mb_live_monitor.models.cosipy",
}

registry: PluginRegistry[MassBalanceModel] = PluginRegistry("model", BUILTIN)

#: class decorator for adapters
register = registry.register


def get_model(name: str) -> type[MassBalanceModel]:
    """Return the adapter class registered under ``name``."""
    return registry.get(name)
