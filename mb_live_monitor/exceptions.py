"""Exception hierarchy of mb_live_monitor.

All package exceptions derive from :class:`MBLMError`, so callers (the CLI,
the pipeline runner) can distinguish expected failures from bugs.
"""

from __future__ import annotations


class MBLMError(Exception):
    """Base class for all mb_live_monitor errors."""


class ConfigError(MBLMError):
    """A configuration file is missing, unreadable or invalid."""


class MissingDependencyError(MBLMError, ImportError):
    """An optional dependency is required but not installed.

    The message tells the user which extra to install and how.
    """


class DataFileError(MBLMError):
    """A data file (netCDF, JSON, ...) is missing, unreadable or inconsistent."""


class ForcingError(MBLMError):
    """A forcing source could not deliver or store data."""


class ForcingNotYetAvailable(ForcingError):
    """The source has no data for the requested period yet (an archive that
    has not moved past it); the caller should try again later rather than
    treat it as a failure."""


class ModelError(MBLMError):
    """A mass balance model failed to set up, load, run or save."""


class StateError(MBLMError):
    """A model state is missing, unreadable or implausible."""


class PluginError(MBLMError):
    """A forcing source or model is unknown, not implemented or misregistered."""
