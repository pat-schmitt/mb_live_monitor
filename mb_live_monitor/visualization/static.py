"""PNG figures with matplotlib (no pyplot, so no display is needed).

Two figures per glacier:

* ``cumulative``: cumulative specific mass balance of the current
  hydrological year per run (solid), its forecast (dashed), and the
  previous years of every run in grey for context;
* ``recent``: the per-step values of the last N days per run plus the
  forecast, with the forecast period shaded.
"""

from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
import pandas as pd
from matplotlib.figure import Figure

from ..io.atomic import atomic_replace
from .series import (
    FORECAST,
    HISTORICAL,
    current_hydro_year,
    hydro_year_label,
    hydro_year_start,
    recent,
)

logger = logging.getLogger(__name__)

UNITS_LABEL = "kg m$^{-2}$"
PALETTE = [
    "#1f77b4",
    "#d62728",
    "#2ca02c",
    "#ff7f0e",
    "#9467bd",
    "#8c564b",
    "#e377c2",
    "#17becf",
]


def run_colors(runs: list[str]) -> dict[str, str]:
    return {run: PALETTE[i % len(PALETTE)] for i, run in enumerate(runs)}


def month_ticks(start_month: int) -> tuple[list[int], list[str]]:
    """Positions (day of hydrological year) and labels of the month starts."""
    ref = hydro_year_start(2001, start_month)  # a non-leap reference year
    positions, labels = [], []
    for i in range(12):
        month = (start_month - 1 + i) % 12 + 1
        year = 2001 if month >= start_month else 2002
        day = pd.Timestamp(year=year, month=month, day=1)
        positions.append(int((day - ref).days) + 1)
        labels.append(day.strftime("%b"))
    return positions, labels


def plot_cumulative(
    table: pd.DataFrame,
    *,
    title: str = "",
    start_month: int = 10,
    year: int | None = None,
) -> Figure:
    """Cumulative balance of ``year`` (default: the current one) per run."""
    fig = Figure(figsize=(10, 6))
    ax = fig.subplots()
    if table.empty:
        ax.text(0.5, 0.5, "no data yet", ha="center", va="center")
        ax.set_axis_off()
        return fig
    year = current_hydro_year(table) if year is None else year
    runs = list(dict.fromkeys(table["run"]))
    colors = run_colors(runs)
    shown_previous = False
    for run in runs:
        sub = table[table["run"] == run]
        for _year, group in sub[sub["hydro_year"] != year].groupby("hydro_year"):
            hist = group[group["kind"] == HISTORICAL]
            if hist.empty:
                continue
            ax.plot(
                hist["day"],
                hist["cumulative"],
                color="0.6",
                lw=1.0,
                alpha=0.7,
                zorder=1,
                label="previous years" if not shown_previous else None,
            )
            shown_previous = True
        this = sub[sub["hydro_year"] == year]
        hist = this[this["kind"] == HISTORICAL]
        fc = this[this["kind"] == FORECAST]
        if not hist.empty:
            ax.plot(
                hist["day"], hist["cumulative"], color=colors[run], lw=2.0, label=run
            )
        if not fc.empty:
            # join the dashed forecast to the last historical point
            x = fc["day"].to_numpy()
            y = fc["cumulative"].to_numpy()
            if not hist.empty:
                x = np.concatenate([[hist["day"].iloc[-1]], x])
                y = np.concatenate([[hist["cumulative"].iloc[-1]], y])
            ax.plot(
                x,
                y,
                color=colors[run],
                lw=2.0,
                ls="--",
                label=f"{run} forecast" if hist.empty else None,
            )
    positions, labels = month_ticks(start_month)
    ax.set_xticks(positions)
    ax.set_xticklabels(labels)
    ax.set_xlim(1, 366)
    ax.axhline(0, color="black", lw=0.8)
    ax.grid(True, alpha=0.3)
    ax.set_ylabel(f"cumulative specific mass balance ({UNITS_LABEL})")
    ax.set_xlabel("hydrological year" if start_month != 1 else "calendar year")
    label = hydro_year_label(year, start_month)
    ax.set_title(f"{title} {label}".strip())
    ax.legend(loc="best")
    fig.tight_layout()
    return fig


def plot_recent(table: pd.DataFrame, *, title: str = "", days: int = 90) -> Figure:
    """Per-step balance of the last ``days`` days plus the forecast per run."""
    fig = Figure(figsize=(10, 5))
    ax = fig.subplots()
    sub = recent(table, days)
    if sub.empty:
        ax.text(0.5, 0.5, "no data yet", ha="center", va="center")
        ax.set_axis_off()
        return fig
    runs = list(dict.fromkeys(sub["run"]))
    colors = run_colors(runs)
    for run in runs:
        rs = sub[sub["run"] == run]
        for kind, ls in ((HISTORICAL, "-"), (FORECAST, "--")):
            part = rs[rs["kind"] == kind]
            if part.empty:
                continue
            ax.step(
                part["end"],
                part["smb"],
                where="pre",
                color=colors[run],
                ls=ls,
                lw=1.5,
                label=run if kind == HISTORICAL else None,
            )
    fc = sub[sub["kind"] == FORECAST]
    if not fc.empty:
        ax.axvspan(
            fc["time"].min(), fc["end"].max(), color="0.9", zorder=0, label="forecast"
        )
    ax.axhline(0, color="black", lw=0.8)
    ax.grid(True, alpha=0.3)
    ax.set_ylabel(f"specific mass balance per step ({UNITS_LABEL})")
    ax.set_title(f"{title} last {days} days".strip())
    ax.legend(loc="best")
    fig.autofmt_xdate()
    fig.tight_layout()
    return fig


def save_figure(fig: Figure, path: str | Path, *, dpi: int = 120) -> Path:
    """Write ``fig`` atomically as PNG."""
    path = Path(path)
    with atomic_replace(path) as tmp:
        fig.savefig(tmp, dpi=dpi, format="png")
    return path


def write_static(
    table: pd.DataFrame,
    out_dir: str | Path,
    stem: str,
    *,
    title: str = "",
    start_month: int = 10,
    recent_days: int = 90,
) -> dict[str, Path]:
    """Write ``<stem>_cumulative.png`` and ``<stem>_recent.png`` into ``out_dir``."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = {
        "cumulative": save_figure(
            plot_cumulative(table, title=title, start_month=start_month),
            out_dir / f"{stem}_cumulative.png",
        ),
        "recent": save_figure(
            plot_recent(table, title=title, days=recent_days),
            out_dir / f"{stem}_recent.png",
        ),
    }
    logger.info("static figures written to %s", out_dir)
    return written
