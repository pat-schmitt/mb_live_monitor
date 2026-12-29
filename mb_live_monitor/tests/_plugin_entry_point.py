"""A forcing source that does not register itself: the registry does it
when the class is found through an entry point (used by the tests)."""

from __future__ import annotations

from mb_live_monitor.tests.dummies import DummySource


class EntryPointSource(DummySource):
    name = "ep_source"
    description = "dummy source provided by an entry point"
