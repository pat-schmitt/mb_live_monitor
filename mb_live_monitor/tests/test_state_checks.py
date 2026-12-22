"""Tests for mb_live_monitor.state.checks."""

from __future__ import annotations

import numpy as np
import pytest
import xarray as xr

from mb_live_monitor.exceptions import StateError
from mb_live_monitor.state.checks import (
    assert_plausible,
    check_dtypes,
    check_finite,
    check_ranges,
    check_state,
    check_variables,
)


@pytest.fixture
def state():
    return xr.Dataset(
        {
            "swe": ("band", np.array([0.0, 120.5, 300.0], dtype="float32")),
            "temp": ("band", np.array([270.0, np.nan, 275.0])),
            "label": ("band", np.array(["a", "b", "c"])),
        }
    )


def test_check_variables(state):
    assert check_variables(state, ["swe", "temp"]) == []
    assert check_variables(state, ["swe", "rho"]) == ["missing variable 'rho'"]


def test_check_finite(state):
    assert check_finite(state, ["swe"]) == []
    assert check_finite(state) == ["'temp': 1 of 3 values are NaN or infinite"]
    assert check_finite(state, ["label", "nope"]) == []


def test_check_ranges(state):
    assert check_ranges(state, {"swe": (0, 1000), "temp": (None, 300)}) == []
    problems = check_ranges(
        state, {"swe": (10, 200), "temp": (280, None), "nope": (0, 1)}
    )
    assert problems == [
        "'swe': minimum 0 below allowed 10",
        "'swe': maximum 300 above allowed 200",
        "'temp': minimum 270 below allowed 280",
    ]


def test_check_dtypes(state):
    assert check_dtypes(state, {"swe": "f", "temp": "float64"}) == []
    assert check_dtypes(state, {"swe": "float64", "temp": "i"}) == [
        "'swe': dtype float32 but expected float64",
        "'temp': dtype float64 but expected i",
    ]


def test_check_state_and_assert(state):
    problems = check_state(state, required=["swe", "rho"], ranges={"swe": (0, 200)})
    assert problems == [
        "missing variable 'rho'",
        "'temp': 1 of 3 values are NaN or infinite",
        "'swe': maximum 300 above allowed 200",
    ]
    with pytest.raises(StateError) as info:
        assert_plausible(state, what="oggm state", required=["rho"])
    text = str(info.value)
    assert text.startswith("oggm state failed plausibility checks")
    assert "'rho'" in text and "'temp'" in text
    assert_plausible(state.drop_vars("temp"), ranges={"swe": (0, 1000)})
