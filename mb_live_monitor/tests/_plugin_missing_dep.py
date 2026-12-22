"""Helper for test_registry: a plugin module whose dependency is missing."""

from mb_live_monitor.exceptions import MissingDependencyError

raise MissingDependencyError("needs the 'nothing' extra")
