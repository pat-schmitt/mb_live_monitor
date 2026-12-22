"""Sphinx configuration of the mb_live_monitor documentation.

The narrative pages are the Markdown files in this directory (rendered by
MyST, so they stay readable on GitHub as they are); the API reference is
generated from the docstrings by autosummary. Build locally with

    sphinx-build -W --keep-going -b html docs docs/_build/html

after installing the ``docs`` extra (``environment/docs.yml``). The site
``https://pat-schmitt.github.io/mb_live_monitor/`` is built and deployed by
``.github/workflows/docs.yml`` on every push to ``main``.
"""

from __future__ import annotations

from importlib.metadata import version as _version

project = "mb_live_monitor"
author = "mb_live_monitor contributors"
copyright = "2026, mb_live_monitor contributors"  # noqa: A001 - Sphinx setting
release = _version("mb_live_monitor")
version = release

extensions = [
    "myst_nb",  # Markdown pages and (later) notebooks; includes myst_parser
    "sphinx.ext.autodoc",
    "sphinx.ext.autosummary",
    "sphinx.ext.napoleon",  # numpy-style docstrings
    "sphinx.ext.intersphinx",
    "sphinx.ext.viewcode",
    "sphinx_copybutton",
    "sphinx_design",
]

templates_path = ["_templates"]
exclude_patterns = [
    "_build",
    "_templates",
    "Thumbs.db",
    ".DS_Store",
    "**.ipynb_checkpoints",
]

# -- Markdown (MyST) ---------------------------------------------------------

myst_enable_extensions = ["colon_fence", "deflist", "fieldlist"]
myst_heading_anchors = 3  # `page.md#section-title` links between pages

# Notebooks are committed with their outputs and never executed by the build:
# executing them would need the model environments and the data.
nb_execution_mode = "off"

# -- API reference -----------------------------------------------------------

autosummary_generate = True
autodoc_member_order = "bysource"
autodoc_typehints = "description"
autodoc_default_options = {
    "members": True,
    "show-inheritance": True,
    # pydantic internals that carry docstrings of their own
    "exclude-members": (
        "model_config, model_fields, model_computed_fields, model_post_init"
    ),
}
napoleon_google_docstring = False
napoleon_numpy_docstring = True
napoleon_use_rtype = False

intersphinx_mapping = {
    "python": ("https://docs.python.org/3", None),
    "numpy": ("https://numpy.org/doc/stable", None),
    "pandas": ("https://pandas.pydata.org/docs", None),
    "xarray": ("https://docs.xarray.dev/en/stable", None),
}

# -- HTML --------------------------------------------------------------------

html_theme = "pydata_sphinx_theme"
html_title = "mb_live_monitor"
html_static_path: list[str] = []
html_show_sourcelink = False
html_theme_options = {
    "github_url": "https://github.com/pat-schmitt/mb_live_monitor",
    "navbar_align": "left",
    "show_toc_level": 2,
    "navigation_with_keys": False,
    "footer_start": ["copyright"],
    "footer_end": ["sphinx-version"],
}
