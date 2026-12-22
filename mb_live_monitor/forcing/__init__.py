"""Forcing: all meteorological input of the monitor.

Each sub-package is one source (``icon_ogd``, ``acinn_archive``, ``era5``)
behind the common interface defined in ``base.py``; ``files.py`` manages
the per-source files and ``variables.py`` the canonical variables. Sources
are optional extras; importing one that is not installed raises a
descriptive error (see :mod:`mb_live_monitor.optional`).
"""
