"""Import optional dependencies with a helpful error message.

Forcing sources and models are optional extras. When code needs one of them
it calls :func:`require` instead of a bare ``import``; if the package is
missing the user gets an error that names the extra and the exact install
commands, instead of a bare ``ModuleNotFoundError``.

Example::

    from mb_live_monitor.optional import require

    oggm = require("oggm", extra="oggm")
"""

from __future__ import annotations

import importlib
import importlib.util
from types import ModuleType

from .exceptions import MissingDependencyError

#: extra name -> (human readable description, mamba environment file)
#: Keep in sync with pyproject.toml, environment/ and docs/installation.md.
EXTRAS: dict[str, tuple[str, str]] = {
    "icon_ogd": (
        "forcing source 'icon_ogd' (ICON-CH1 via MeteoSwiss OGD)",
        "environment/forcing-icon_ogd.yml",
    ),
    "acinn_archive": (
        "forcing source 'acinn_archive' (COSMO/ICON GRIB archive)",
        "environment/forcing-acinn_archive.yml",
    ),
    "era5": ("forcing source 'era5'", "environment/forcing-era5.yml"),
    "oggm": ("model 'oggm'", "environment/model-oggm.yml"),
    "cosipy": ("model 'cosipy'", "environment/model-cosipy.yml"),
    "viz": ("interactive figures (Plotly)", "environment/viz.yml"),
}


def install_hint(extra: str) -> str:
    """Return the install instructions for ``extra`` as a multi-line string."""
    if extra not in EXTRAS:
        raise ValueError(
            f"Unknown extra {extra!r}. Known extras: {', '.join(sorted(EXTRAS))}"
        )
    description, env_file = EXTRAS[extra]
    return (
        f"The {description} is not installed. Install it into your environment "
        f"with one of\n"
        f"    mamba env update -n mb_live_monitor -f {env_file}\n"
        f"    pip install 'mb_live_monitor[{extra}]'\n"
        f"See docs/installation.md for the full guide."
    )


def is_available(module: str) -> bool:
    """Return True if ``module`` can be imported, without importing it."""
    return importlib.util.find_spec(module) is not None


def require(module: str, extra: str, purpose: str | None = None) -> ModuleType:
    """Import ``module`` or raise :class:`MissingDependencyError`.

    Parameters
    ----------
    module : str
        Importable module name, e.g. ``"oggm"`` or ``"eccodes"``.
    extra : str
        Name of the extra that provides the module (key of :data:`EXTRAS`).
    purpose : str, optional
        What the caller needs the module for; prepended to the message.
    """
    try:
        return importlib.import_module(module)
    except ImportError as exc:
        hint = install_hint(extra)
        message = f"{purpose}: {hint}" if purpose else hint
        raise MissingDependencyError(message) from exc
