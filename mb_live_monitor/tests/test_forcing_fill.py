"""Tests of the gap filling of hourly forcing series."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from mb_live_monitor.forcing.fill import (
    SUBSTITUTE,
    fill_flags,
    fill_gaps,
    fill_series,
    flag_name,
    infer_step,
    new_flag,
)


def _diurnal(n_hours: int, amplitude: float = 5.0, base: float = 270.0) -> np.ndarray:
    hours = np.arange(n_hours)
    return base + amplitude * np.sin(2 * np.pi * (hours - 9) / 24.0)


def _series(n_days: int = 10) -> xr.Dataset:
    n = 24 * n_days
    time = pd.date_range("2026-03-01", periods=n, freq="h", name="time")
    tas = _diurnal(n) + 0.01 * np.arange(n)  # a slow trend on top
    rsds = np.clip(400.0 * np.sin(2 * np.pi * (np.arange(n) - 6) / 24.0), 0, None)
    pr = np.zeros(n)
    pr[30:34] = 0.5
    ds = xr.Dataset(
        {
            "tas": ("time", tas),
            "rsds": ("time", rsds),
            "pr": ("time", pr),
            "model": ("time", np.full(n, 3, dtype=np.int8)),
            "lead": ("time", np.arange(n, dtype=np.int8) % 24),
            "model_height": ("time", np.full(n, 2967.0)),
        },
        coords={"time": time},
    )
    return ds


def test_infer_step():
    idx = pd.DatetimeIndex(["2026-01-01T00", "2026-01-01T03", "2026-01-01T04"])
    assert infer_step(idx) == pd.Timedelta("1h")
    assert infer_step(idx[:1]) == pd.Timedelta("1h")


def test_short_gap_is_interpolated():
    x = np.array([1.0, np.nan, np.nan, 4.0, 5.0])
    out, flag = fill_series(x, per_day=24, max_interp=6, search_days=7)
    np.testing.assert_allclose(out, [1, 2, 3, 4, 5])
    assert list(flag) == [0, 1, 1, 0, 0]


def test_long_gap_uses_the_diurnal_template_and_meets_the_edges():
    ds = _series()
    tas = ds["tas"].values.copy()
    truth = tas.copy()
    tas[100:140] = np.nan  # 40 hours, day 4 and 5
    out, flag = fill_series(tas, per_day=24, max_interp=6, search_days=7)
    assert set(flag[100:140]) == {3} and not flag[:100].any()
    # the template is the mean of the same hour one day before and after; the
    # anchoring takes the slow trend out: close to the truth everywhere
    np.testing.assert_allclose(out[100:140], truth[100:140], atol=0.3)
    # continuity at the gap edges
    assert abs(out[100] - out[99]) < 1.5 and abs(out[140] - out[139]) < 1.5


def test_template_without_anchor_keeps_zeros():
    rsds = _series()["rsds"].values.copy()
    rsds[48:80] = np.nan
    out, flag = fill_series(rsds, per_day=24, max_interp=6, search_days=7, anchor=False)
    assert set(flag[48:80]) == {3}
    assert (out[48:80] >= 0).all()
    night = out[48:54]  # 00..05 UTC
    np.testing.assert_allclose(night, 0.0)


def test_gap_beyond_the_search_stays_missing():
    x = np.ones(24 * 20)
    x[24 * 2 : 24 * 18] = np.nan  # 16 days
    out, flag = fill_series(x, per_day=24, max_interp=6, search_days=3)
    inner = slice(24 * 5, 24 * 15)
    assert np.isnan(out[inner]).all() and set(flag[inner]) == {4}
    assert set(flag[24 * 2 : 24 * 5]) == {3}
    assert not np.isnan(out[: 24 * 2]).any()


def test_gap_at_the_start_and_all_missing():
    x = np.array([np.nan, np.nan, 3.0, 4.0])
    out, flag = fill_series(x, per_day=2, max_interp=6, search_days=7)
    # unbounded gap: template from the same position one day later
    np.testing.assert_allclose(out, [3.0, 4.0, 3.0, 4.0])
    assert list(flag) == [3, 3, 0, 0]
    out, flag = fill_series(np.full(3, np.nan), per_day=24, max_interp=6, search_days=7)
    assert np.isnan(out).all() and set(flag) == {4}


def test_fill_gaps_completes_the_axis_and_flags_hours():
    ds = _series()
    # drop 3 hours (interpolation), a day and a half (template), and blank
    # the precipitation of one existing hour (partial fill)
    keep = np.ones(ds.time.size, dtype=bool)
    keep[50:53] = False
    keep[120:156] = False
    sparse = ds.isel(time=keep)
    sparse["pr"][10] = np.nan
    out = fill_gaps(sparse, max_interp=6, search_days=7)
    assert out.time.size == ds.time.size
    # one flag per filled variable
    assert fill_flags(out) == ["tas_filled", "rsds_filled", "pr_filled"]
    flag = out["tas_filled"].values
    assert set(flag[50:53]) == {1}
    assert set(flag[120:156]) == {3}
    assert int((flag == 0).sum()) == ds.time.size - 3 - 36
    # the blanked precipitation is flagged for pr only
    assert out["pr_filled"].values[10] == 1 and flag[10] == 0
    assert out["pr_filled"].values[9] == 0 and out["pr_filled"].values[11] == 0
    # values close to the truth (the interpolated hours sit on the minimum of
    # the sine curve, where a straight line is off by a fraction of a kelvin)
    np.testing.assert_allclose(
        out["tas"].values[50:53], ds["tas"].values[50:53], atol=1.0
    )
    np.testing.assert_allclose(
        out["tas"].values[120:156], ds["tas"].values[120:156], atol=0.5
    )
    assert (out["rsds"].values >= 0).all() and (out["pr"].values >= 0).all()
    # the integer flags: inserted hours get 0/-1, existing hours keep theirs
    assert out["model"].dtype == np.int8 and out["lead"].dtype == np.int8
    assert set(out["model"].values[120:156]) == {0}
    assert set(out["lead"].values[120:156]) == {-1}
    assert out["model"].values[10] == 3 and out["lead"].values[10] == 10
    # the model height is carried through
    assert np.isfinite(out["model_height"].values).all()
    assert "39 missing hours inserted" in out.attrs["gap_filling"]
    assert "values of 3 variables: 10 interpolated" in out.attrs["gap_filling"]
    assert out["tas_filled"].attrs["flag_values"].tolist() == [0, 1, 2, 3, 4]
    assert out["tas_filled"].attrs["flag_meanings"].split()[-1] == "missing"


def test_fill_gaps_without_gaps_adds_zero_flags():
    ds = _series(2)
    out = fill_gaps(ds)
    assert out.time.size == ds.time.size
    for name in ("tas", "rsds", "pr"):
        assert not out[flag_name(name)].values.any()
    xr.testing.assert_allclose(out["tas"], ds["tas"])


def test_fill_gaps_keeps_the_flags_of_the_source():
    """A source may mark values as coming from a substitute (4) before the
    filling; the filler keeps those marks and adds its own elsewhere."""
    ds = _series(3)
    new_flag(ds, "rsds")
    ds["rsds_filled"].values[30:40] = SUBSTITUTE
    ds["rsds"].values[41:43] = np.nan  # a short gap right after
    sparse = ds.isel(time=[i for i in range(ds.time.size) if i != 50])
    out = fill_gaps(sparse)
    flag = out["rsds_filled"].values
    assert set(flag[30:40]) == {SUBSTITUTE}
    assert list(flag[41:43]) == [1, 1] and flag[50] == 1
    assert not out["tas_filled"].values[30:40].any()
    assert "10 values from a substitute source" in out.attrs["gap_filling"]
    # a window cuts the result and the counts, the margin still serves the fill
    part = fill_gaps(sparse, window=(ds.time.values[35], ds.time.values[50]))
    assert part.time.size == 16 and part["rsds_filled"].values[-1] == 1
    assert "1 missing hours inserted" in part.attrs["gap_filling"]
    assert "5 values from a substitute source" in part.attrs["gap_filling"]


def test_fill_gaps_respects_the_valid_range():
    ds = _series(4)[["tas"]]
    ds["tas"].values[:] = 200.5  # at the lower end of the plausible range
    ds["tas"].values[40] = 215.0
    sparse = ds.isel(time=[i for i in range(ds.time.size) if i not in (41, 42)])
    out = fill_gaps(sparse)
    assert out["tas"].values[41] >= 200.0
    assert out.time.size == ds.time.size


def test_filled_snow_water_stays_non_negative():
    """The snow water equivalent is filled with the anchored template; the
    shift to the gap edges must not push it below zero."""
    ds = _series(10)[["tas"]]
    n = ds.time.size
    # a daily melt cycle: 10 kg m-2 at midday, nothing at night
    snw = np.clip(10.0 * np.sin(2 * np.pi * (np.arange(n) - 6) / 24.0), 0, None)
    ds["snw"] = ("time", snw)
    # a 36 h gap from noon on day 5 whose edges are snow-free
    gap = slice(5 * 24 + 12, 7 * 24)
    ds["snw"].values[gap.start - 1] = 0.0
    ds["snw"].values[gap.stop] = 0.0
    ds["snw"].values[gap] = np.nan
    unclipped, flag = fill_series(
        ds["snw"].values.copy(), per_day=24, max_interp=6, search_days=7
    )
    assert set(flag[gap]) == {3} and unclipped.min() < -1.0  # the hazard
    out = fill_gaps(ds)
    assert set(out["snw_filled"].values[gap]) == {3}
    assert (out["snw"].values >= 0).all()
    assert out["snw"].values[gap].max() > 1.0  # the template survives


def test_mask_implausible_drops_values_and_broken_hours():
    from mb_live_monitor.forcing.fill import mask_implausible

    ds = _series(2)
    ds["rlds"] = ("time", np.full(ds.time.size, 300.0))
    ds["rlds"].values[5] = -990000.0  # a missing-value sentinel
    ds["tas"].values[20] = 0.0  # an all-zero member
    ds["pr"].values[20] = 0.0
    out, n = mask_implausible(ds)
    assert n == 2
    assert np.isnan(out["rlds"].values[5]) and np.isfinite(out["tas"].values[5])
    # the broken hour loses every variable, the neighbours keep theirs
    assert np.isnan(out["tas"].values[20]) and np.isnan(out["pr"].values[20])
    assert np.isnan(out["rsds"].values[20]) and np.isnan(out["rlds"].values[20])
    assert np.isfinite(out["tas"].values[19]) and np.isfinite(out["pr"].values[21])
    assert "1 hours dropped entirely" in out.attrs["implausible_masked"]
    # nothing to mask: untouched, no attribute
    clean, n = mask_implausible(_series(1))
    assert n == 0 and "implausible_masked" not in clean.attrs
    # the masked values are filled and flagged afterwards
    filled = fill_gaps(out)
    assert filled["rlds_filled"].values[5] == 1 and filled["tas_filled"].values[5] == 0
    assert filled["tas_filled"].values[20] == 1 and filled["pr_filled"].values[20] == 1
    assert np.isfinite(filled["tas"].values).all()


def test_fill_gaps_window_extends_the_axis():
    """Hours of the requested window before the first or after the last
    stamp are inserted and filled (a hole of the source at the window
    edge), with the template of the neighbouring days."""
    index = pd.date_range("2026-06-03", periods=48, freq="1h")
    ds = xr.Dataset(
        {"tas": ("time", 280.0 + np.sin(np.arange(48) / 24 * 2 * np.pi))},
        coords={"time": index},
    )
    out = fill_gaps(ds, window=("2026-06-02T12", "2026-06-05T05"))
    assert out.time[0].values == np.datetime64("2026-06-02T12")
    assert out.time[-1].values == np.datetime64("2026-06-05T05")
    assert np.isfinite(out["tas"].values).all()
    assert set(out["tas_filled"].values[:12]) == {3}
    assert set(out["tas_filled"].values[-6:]) == {3}
    assert set(out["tas_filled"].values[12:60]) == {0}
    # a window inside the data changes nothing but the cut
    inner = fill_gaps(ds, window=("2026-06-03T06", "2026-06-03T10"))
    assert inner.time.size == 5 and not inner["tas_filled"].values.any()


def test_fill_gaps_empty():
    ds = _series(1).isel(time=slice(0, 0))
    out = fill_gaps(ds)
    assert out.time.size == 0 and "tas_filled" in out and "pr_filled" in out


@pytest.mark.parametrize("step", ["1h", "3h"])
def test_fill_gaps_other_steps(step):
    time = pd.date_range("2026-01-01", periods=48, freq=step, name="time")
    ds = xr.Dataset({"tas": ("time", 270.0 + np.arange(48.0))}, coords={"time": time})
    sparse = ds.isel(time=[i for i in range(48) if i not in (5, 6)])
    out = fill_gaps(sparse)
    assert out.time.size == 48
    np.testing.assert_allclose(out["tas"].values, ds["tas"].values)
    assert list(out["tas_filled"].values[5:7]) == [1, 1]
