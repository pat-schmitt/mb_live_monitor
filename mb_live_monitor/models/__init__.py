"""Mass balance model adapters.

The models themselves (OGGM, COSIPY) are pinned dependencies, never part of
this package. Each sub-package adapts one of them to the interface in
``base.py``; the registry imports them on first use.
"""
