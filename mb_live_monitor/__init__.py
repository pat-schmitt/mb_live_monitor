"""mb_live_monitor: live daily surface mass balance monitor for single glaciers.

The package is organised along the daily cycle of the monitor:

``forcing``        meteorological input (pluggable sources)
``models``         mass balance models (pluggable, installed as pinned deps)
``glacier``        static glacier data such as elevation bands
``state``          retained model states and plausibility checks
``pipeline``       the daily steps, each rerunnable for any day
``monitoring``     status, logging, health checks
``visualization``  figures written to a configured output folder

Everything the monitor writes lives in a per-glacier runtime directory
outside the repository (see :mod:`mb_live_monitor.paths`).
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("mb_live_monitor")
except PackageNotFoundError:  # pragma: no cover - not installed
    __version__ = "0+unknown"

__all__ = ["__version__"]
