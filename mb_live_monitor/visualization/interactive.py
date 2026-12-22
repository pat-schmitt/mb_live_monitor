"""Interactive figures with Plotly: standalone HTML, figure JSON and CSV.

The HTML files are complete pages that a website embeds with an
``<iframe>``; by default they load plotly.js from the CDN (small files),
``plotlyjs="inline"`` embeds the library for offline use (several MB).
The figure JSON lets a page with its own plotly.js render the figure
natively; the CSV is the plot table for anyone who wants the numbers.

Plotly is an optional dependency (extra ``viz``); the pipeline skips these
files with a log message when it is not installed.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pandas as pd

from ..io.atomic import atomic_replace, write_text
from ..optional import require
from .series import (
    FORECAST,
    HISTORICAL,
    current_hydro_year,
    hydro_year_label,
    recent,
)
from .static import month_ticks, run_colors

logger = logging.getLogger(__name__)

UNITS_LABEL = "kg m<sup>-2</sup>"


def _go():
    return require("plotly.graph_objects", extra="viz", purpose="interactive figures")


def _layout(title: str, ytitle: str, **kwargs: Any) -> dict:
    return {
        "title": {"text": title, "x": 0.02},
        "yaxis": {"title": ytitle, "zeroline": True, "zerolinewidth": 1},
        "legend": {"orientation": "h", "y": -0.2},
        "margin": {"l": 60, "r": 20, "t": 50, "b": 60},
        "template": "plotly_white",
        "hovermode": "x unified",
        **kwargs,
    }


def figure_cumulative(
    table: pd.DataFrame, *, title: str = "", start_month: int = 10, year=None
):
    """Cumulative balance per run; previous years selectable from the legend."""
    go = _go()
    fig = go.Figure()
    if table.empty:
        fig.update_layout(_layout(f"{title} (no data yet)", ""))
        return fig
    year = current_hydro_year(table) if year is None else year
    runs = list(dict.fromkeys(table["run"]))
    colors = run_colors(runs)
    for run in runs:
        sub = table[table["run"] == run]
        for other, group in sub[sub["hydro_year"] != year].groupby("hydro_year"):
            hist = group[group["kind"] == HISTORICAL]
            if hist.empty:
                continue
            fig.add_trace(
                go.Scatter(
                    x=hist["day"],
                    y=hist["cumulative"],
                    mode="lines",
                    name=f"{run} {hydro_year_label(int(other), start_month)}",
                    line={"color": "#999999", "width": 1},
                    opacity=0.7,
                    visible="legendonly",
                    legendgroup="previous",
                    customdata=hist["end"].dt.strftime("%Y-%m-%d"),
                    hovertemplate="%{customdata}: %{y:.0f}",
                )
            )
        this = sub[sub["hydro_year"] == year]
        hist = this[this["kind"] == HISTORICAL]
        fc = this[this["kind"] == FORECAST]
        if not hist.empty:
            fig.add_trace(
                go.Scatter(
                    x=hist["day"],
                    y=hist["cumulative"],
                    mode="lines",
                    name=run,
                    line={"color": colors[run], "width": 2.5},
                    customdata=hist["end"].dt.strftime("%Y-%m-%d"),
                    hovertemplate="%{customdata}: %{y:.0f}",
                )
            )
        if not fc.empty:
            x = list(fc["day"])
            y = list(fc["cumulative"])
            dates = list(fc["end"].dt.strftime("%Y-%m-%d"))
            if not hist.empty:
                x = [hist["day"].iloc[-1]] + x
                y = [hist["cumulative"].iloc[-1]] + y
                dates = [hist["end"].iloc[-1].strftime("%Y-%m-%d")] + dates
            fig.add_trace(
                go.Scatter(
                    x=x,
                    y=y,
                    mode="lines",
                    name=f"{run} forecast",
                    line={"color": colors[run], "width": 2.5, "dash": "dash"},
                    customdata=dates,
                    hovertemplate="%{customdata}: %{y:.0f}",
                )
            )
    positions, labels = month_ticks(start_month)
    fig.update_layout(
        _layout(
            f"{title} {hydro_year_label(year, start_month)}".strip(),
            f"cumulative specific mass balance ({UNITS_LABEL})",
            xaxis={
                "tickvals": positions,
                "ticktext": labels,
                "range": [1, 366],
                "title": "hydrological year" if start_month != 1 else "calendar year",
            },
        )
    )
    return fig


def figure_recent(table: pd.DataFrame, *, title: str = "", days: int = 90):
    """Per-step balance of the last ``days`` days plus the forecast per run."""
    go = _go()
    fig = go.Figure()
    sub = recent(table, days)
    if sub.empty:
        fig.update_layout(_layout(f"{title} (no data yet)", ""))
        return fig
    runs = list(dict.fromkeys(sub["run"]))
    colors = run_colors(runs)
    for run in runs:
        rs = sub[sub["run"] == run]
        for kind, dash in ((HISTORICAL, "solid"), (FORECAST, "dash")):
            part = rs[rs["kind"] == kind]
            if part.empty:
                continue
            fig.add_trace(
                go.Scatter(
                    x=part["end"],
                    y=part["smb"],
                    mode="lines",
                    line={"color": colors[run], "dash": dash, "shape": "vh"},
                    name=run if kind == HISTORICAL else f"{run} forecast",
                    hovertemplate="%{y:.1f}",
                )
            )
    fc = sub[sub["kind"] == FORECAST]
    layout = _layout(
        f"{title} last {days} days".strip(),
        f"specific mass balance per step ({UNITS_LABEL})",
        xaxis={"rangeslider": {"visible": True}},
    )
    fig.update_layout(layout)
    if not fc.empty:
        fig.add_vrect(
            x0=fc["time"].min(),
            x1=fc["end"].max(),
            fillcolor="#e5e5e5",
            opacity=0.5,
            layer="below",
            line_width=0,
            annotation_text="forecast",
            annotation_position="top left",
        )
    return fig


def write_html(fig, path: str | Path, *, plotlyjs: str = "cdn") -> Path:
    """Write a standalone HTML page atomically (``plotlyjs``: cdn or inline)."""
    include = True if plotlyjs == "inline" else "cdn"
    html = fig.to_html(
        include_plotlyjs=include, full_html=True, config={"responsive": True}
    )
    return write_text(path, html)


def write_json(fig, path: str | Path) -> Path:
    return write_text(path, fig.to_json())


def write_csv(table: pd.DataFrame, path: str | Path) -> Path:
    path = Path(path)
    with atomic_replace(path) as tmp:
        table.to_csv(tmp, index=False, date_format="%Y-%m-%dT%H:%M")
    return path


def write_interactive(
    table: pd.DataFrame,
    out_dir: str | Path,
    stem: str,
    *,
    title: str = "",
    start_month: int = 10,
    recent_days: int = 90,
    plotlyjs: str = "cdn",
) -> dict[str, Path]:
    """Write ``<stem>_cumulative.html/.json``, ``<stem>_recent.html/.json``
    and ``<stem>_smb.csv`` into ``out_dir``."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cumulative = figure_cumulative(table, title=title, start_month=start_month)
    rec = figure_recent(table, title=title, days=recent_days)
    written = {
        "cumulative_html": write_html(
            cumulative, out_dir / f"{stem}_cumulative.html", plotlyjs=plotlyjs
        ),
        "cumulative_json": write_json(cumulative, out_dir / f"{stem}_cumulative.json"),
        "recent_html": write_html(
            rec, out_dir / f"{stem}_recent.html", plotlyjs=plotlyjs
        ),
        "recent_json": write_json(rec, out_dir / f"{stem}_recent.json"),
        "csv": write_csv(table, out_dir / f"{stem}_smb.csv"),
    }
    logger.info("interactive figures written to %s", out_dir)
    return written
