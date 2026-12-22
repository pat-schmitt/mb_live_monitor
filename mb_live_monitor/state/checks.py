"""Generic plausibility checks for model states and model output.

Each ``check_*`` function returns a list of human readable problems (empty
means fine) so that all problems are reported at once. :func:`assert_plausible`
turns them into a :class:`StateError`. Models add their own checks on top.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

import numpy as np
import xarray as xr

from ..exceptions import StateError

Range = tuple[float | None, float | None]


def check_variables(ds: xr.Dataset, required: Iterable[str]) -> list[str]:
    """Required variables must exist."""
    return [
        f"missing variable {name!r}" for name in required if name not in ds.data_vars
    ]


def check_finite(ds: xr.Dataset, variables: Iterable[str] | None = None) -> list[str]:
    """Numeric variables must contain no NaN or infinite values."""
    problems = []
    for name in variables if variables is not None else ds.data_vars:
        if name not in ds.data_vars:
            continue
        values = ds[name].values
        if not np.issubdtype(values.dtype, np.number):
            continue
        n_bad = int((~np.isfinite(values)).sum())
        if n_bad:
            problems.append(
                f"{name!r}: {n_bad} of {values.size} values are NaN or infinite"
            )
    return problems


def check_ranges(ds: xr.Dataset, ranges: Mapping[str, Range]) -> list[str]:
    """Values must lie within ``(low, high)``; ``None`` disables one bound."""
    problems = []
    for name, (low, high) in ranges.items():
        if name not in ds.data_vars:
            continue
        values = ds[name].values
        finite = (
            values[np.isfinite(values)]
            if np.issubdtype(values.dtype, np.number)
            else values
        )
        if finite.size == 0:
            continue
        vmin, vmax = float(np.min(finite)), float(np.max(finite))
        if low is not None and vmin < low:
            problems.append(f"{name!r}: minimum {vmin:g} below allowed {low:g}")
        if high is not None and vmax > high:
            problems.append(f"{name!r}: maximum {vmax:g} above allowed {high:g}")
    return problems


def check_dtypes(ds: xr.Dataset, dtypes: Mapping[str, str]) -> list[str]:
    """Variables must have the given numpy dtype kind or name.

    ``"f"`` checks the kind (any float), ``"float32"`` the exact dtype.
    """
    problems = []
    for name, expected in dtypes.items():
        if name not in ds.data_vars:
            continue
        actual = ds[name].dtype
        if len(expected) == 1:
            ok = actual.kind == expected
        else:
            ok = actual == np.dtype(expected)
        if not ok:
            problems.append(f"{name!r}: dtype {actual} but expected {expected}")
    return problems


def check_state(
    ds: xr.Dataset,
    *,
    required: Iterable[str] = (),
    ranges: Mapping[str, Range] | None = None,
    dtypes: Mapping[str, str] | None = None,
) -> list[str]:
    """Run all generic checks and return the combined list of problems."""
    problems = check_variables(ds, required)
    problems += check_finite(ds)
    if ranges:
        problems += check_ranges(ds, ranges)
    if dtypes:
        problems += check_dtypes(ds, dtypes)
    return problems


def assert_plausible(ds: xr.Dataset, *, what: str = "state", **kwargs) -> None:
    """Raise :class:`StateError` listing every problem found by :func:`check_state`."""
    problems = check_state(ds, **kwargs)
    if problems:
        joined = "\n  - ".join(problems)
        raise StateError(f"{what} failed plausibility checks:\n  - {joined}")
