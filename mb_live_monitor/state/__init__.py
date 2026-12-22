"""Model states: retained copies and plausibility checks.

A model state is whatever a model needs to continue the next day (for a
temperature index model a few numbers, for an energy balance model a
snow/ice column). The package does not interpret it; :mod:`.store` keeps
dated files and :mod:`.checks` offers generic tests models can apply to an
xarray representation of their state.
"""
