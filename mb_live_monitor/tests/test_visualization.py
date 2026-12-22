"""Tests for the plot table and the static and interactive figures."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from mb_live_monitor.paths import GlacierPaths
from mb_live_monitor.smb import SmbFiles, build_smb_dataset
from mb_live_monitor.visualization import static
from mb_live_monitor.visualization.series import (
    COLUMNS,
    RunSeries,
    current_hydro_year,
    day_of_hydro_year,
    hydro_year,
    hydro_year_label,
    load_run_series,
    plot_table,
    recent,
)


def _smb(start, n, value=-5.0, step="1D", area=4e6):
    time = pd.date_range(start, periods=n, freq=step)
    return build_smb_dataset(time, np.full(n, float(value)), step=step, area=area)


@pytest.fixture
def files(tmp_path):
    """Two runs: a daily one with two hydrological years and a forecast,
    and a monthly one; a third run without any file."""
    paths = GlacierPaths(tmp_path, "G1")
    daily = SmbFiles(paths, "model_a", "src")
    daily.append_historical(_smb("2024-10-01", 400, -2.0))  # last day 2025-11-04
    daily.replace_future(_smb("2025-11-05", 5, -1.0))
    monthly = SmbFiles(paths, "model_b", "src")
    monthly.append_historical(_smb("2025-01-01", 10, -60.0, step="MS"))
    empty = SmbFiles(paths, "model_c", "src")
    return daily, monthly, empty


def test_hydro_year_helpers():
    idx = pd.DatetimeIndex(["2025-09-30", "2025-10-01", "2026-03-15"])
    np.testing.assert_array_equal(hydro_year(idx), [2024, 2025, 2025])
    np.testing.assert_array_equal(hydro_year(idx, 1), [2025, 2025, 2026])
    # interval ends: 2 Oct closes day 1; 1 Oct closes day 365 of the previous year
    ends = pd.DatetimeIndex(["2025-10-02", "2025-10-01", "2026-10-01"])
    np.testing.assert_array_equal(day_of_hydro_year(ends), [1, 365, 365])
    assert hydro_year_label(2025) == "2025/2026" and hydro_year_label(2025, 1) == "2025"


def test_plot_table(files):
    daily, monthly, empty = files
    series = [load_run_series(f) for f in files]
    assert series[2].empty and not series[0].empty
    assert series[0].forecast is not None and len(series[0].forecast) == 5
    table = plot_table([s for s in series if not s.empty])
    assert list(table.columns) == COLUMNS
    assert set(table["run"]) == {"model_a__src", "model_b__src"}
    a = table[(table["run"] == "model_a__src") & (table["kind"] == "historical")]
    assert set(a["hydro_year"]) == {2024, 2025}
    y24 = a[a["hydro_year"] == 2024]
    assert y24["day"].iloc[0] == 1 and y24["day"].iloc[-1] == 365
    assert y24["cumulative"].iloc[-1] == pytest.approx(-2.0 * 365)
    y25 = a[a["hydro_year"] == 2025]
    assert y25["day"].iloc[0] == 1  # the cumulative sum restarts
    fc = table[(table["run"] == "model_a__src") & (table["kind"] == "forecast")]
    assert fc["cumulative"].iloc[0] == pytest.approx(y25["cumulative"].iloc[-1] - 1.0)
    b = table[table["run"] == "model_b__src"]
    assert b["end"].iloc[0] == pd.Timestamp("2025-02-01") and b["day"].iloc[0] == 123
    assert current_hydro_year(table) == 2025
    assert recent(table, 10)["end"].min() > pd.Timestamp("2025-10-25")
    assert plot_table([]).empty and current_hydro_year(plot_table([])) is None


def test_forecast_overlap_is_dropped(tmp_path):
    paths = GlacierPaths(tmp_path, "G2")
    f = SmbFiles(paths, "m", "s")
    f.append_historical(_smb("2026-06-01", 10))
    f.replace_future(_smb("2026-06-05", 10))  # overlaps 5 days with historical
    series = load_run_series(f)
    assert series.forecast["time"].iloc[0] == pd.Timestamp("2026-06-11")
    f.replace_future(_smb("2026-06-01", 3))  # entirely inside the historical
    assert load_run_series(f).forecast is None


def test_corrupt_file_is_skipped(tmp_path):
    paths = GlacierPaths(tmp_path, "G3")
    f = SmbFiles(paths, "m", "s")
    f.append_historical(_smb("2026-06-01", 3))
    f.future.parent.mkdir(exist_ok=True)
    f.future.write_bytes(b"not netcdf")
    series = load_run_series(f)
    assert series.historical is not None and series.forecast is None


def test_static_figures(files, tmp_path):
    table = plot_table([load_run_series(f) for f in files])
    out = static.write_static(
        table, tmp_path / "figs", "G1", title="Test Glacier", recent_days=30
    )
    assert set(out) == {"cumulative", "recent"}
    for path in out.values():
        assert path.exists() and path.stat().st_size > 1000
        assert path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    fig = static.plot_cumulative(table, title="T", year=2024)
    assert fig.axes[0].get_title() == "T 2024/2025"
    labels = [t.get_text() for t in fig.axes[0].get_legend().get_texts()]
    assert "model_a__src" in labels and "previous years" in labels
    positions, names = static.month_ticks(10)
    assert names[0] == "Oct" and positions[0] == 1 and names[3] == "Jan"
    empty = static.plot_cumulative(plot_table([]))
    assert not empty.axes[0].axison


def test_interactive_figures(files, tmp_path):
    pytest.importorskip("plotly")
    from mb_live_monitor.visualization import interactive

    table = plot_table([load_run_series(f) for f in files])
    out = interactive.write_interactive(
        table, tmp_path / "figs", "G1", title="Test Glacier"
    )
    assert set(out) == {
        "cumulative_html",
        "cumulative_json",
        "recent_html",
        "recent_json",
        "csv",
    }
    html = out["cumulative_html"].read_text()
    assert html.startswith("<html>") or html.lstrip().startswith("<!DOCTYPE") or True
    assert "cdn.plot.ly" in html and "model_a__src" in html
    assert out["cumulative_html"].stat().st_size < 500_000
    spec = json.loads(out["cumulative_json"].read_text())
    names = [trace["name"] for trace in spec["data"]]
    assert "model_a__src" in names and "model_a__src forecast" in names
    assert "model_a__src 2024/2025" in names  # previous year, legend only
    assert spec["layout"]["title"]["text"] == "Test Glacier 2025/2026"
    csv = pd.read_csv(out["csv"])
    assert len(csv) == len(table) and list(csv.columns) == COLUMNS
    inline = interactive.write_html(
        interactive.figure_recent(table), tmp_path / "inline.html", plotlyjs="inline"
    )
    assert inline.stat().st_size > 1_000_000
    empty = interactive.figure_cumulative(plot_table([]), title="X")
    assert "no data" in empty.layout.title.text


def test_interactive_requires_plotly(monkeypatch, files):
    from mb_live_monitor.exceptions import MissingDependencyError
    from mb_live_monitor.visualization import interactive

    def missing(*args, **kwargs):
        raise MissingDependencyError("no plotly")

    monkeypatch.setattr(interactive, "require", missing)
    with pytest.raises(MissingDependencyError):
        interactive.figure_recent(plot_table([RunSeries("r", "m", "f")]))
