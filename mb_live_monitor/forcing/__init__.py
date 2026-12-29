"""Forcing: all meteorological input of the monitor.

Each sub-package is one source (``icon_ogd``, ``era5``) behind the common
interface defined in ``base.py``; sources maintained in other
distributions (an institute's own archive, for example) plug in through
an entry point (see :mod:`mb_live_monitor.registry`). ``files.py`` manages
the per-source files, ``variables.py`` the canonical variables, ``fill.py``
the gap filling with flags and ``height.py`` the adjustment of a series
to another height. Sources are optional extras; importing one that is
not installed raises a descriptive error (see :mod:`mb_live_monitor.optional`).
"""
