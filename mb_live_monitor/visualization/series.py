"""The plot table: smb files of all runs as one tidy DataFrame.

Columns: ``run``, ``model``, ``forcing``, ``kind`` (``historical`` or
``forecast``), ``time`` (interval start), ``end`` (interval end), ``smb``
(kg m-2 per interval), ``hydro_year`` (start year of the hydrological year
the interval ends in), ``day`` (day of the hydrological year at the
interval end, 1-based), ``cumulative`` (kg m-2, sum from the start of the
hydrological year; the forecast continues the historical sum).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import xarray as xr

from ..exceptions import DataFileError
from ..smb import SMB, TIME_BNDS, SmbFiles

logger = logging.getLogger(__name__)

HISTORICAL = "historical"
FORECAST = "forecast"
COLUMNS = [
    "run",
    "model",
    "forcing",
    "kind",
    "time",
    "end",
    "smb",
    "hydro_year",
    "day",
    "cumulative",
]


@dataclass
class RunSeries:
    """The two smb files of one run, as frames with ``time``, ``end``, ``smb``."""

    run: str
    model: str
    forcing: str
    historical: pd.DataFrame | None = None
    forecast: pd.DataFrame | None = None
    attrs: dict = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return self.historical is None and self.forecast is None


def _frame(ds: xr.Dataset) -> pd.DataFrame:
    end = ds[TIME_BNDS].values[:, 1] if TIME_BNDS in ds else ds["time"].values
    return pd.DataFrame(
        {
            "time": pd.DatetimeIndex(ds["time"].values),
            "end": pd.DatetimeIndex(end),
            "smb": ds[SMB].values.astype("float64"),
        }
    )


def load_run_series(files: SmbFiles) -> RunSeries:
    """Read what exists of a run's smb files (a corrupt file is logged, not raised)."""
    series = RunSeries(files.run_key, files.model, files.forcing)
    for which, attr in ((HISTORICAL, "historical"), ("future", "forecast")):
        if not files.path(which).exists():
            continue
        try:
            ds = files.load(which)
        except DataFileError as exc:
            logger.error(
                "%s: %s smb file unusable, skipped in figures: %s",
                series.run,
                which,
                exc,
            )
            continue
        setattr(series, attr, _frame(ds))
        if not series.attrs:
            series.attrs = dict(ds.attrs)
    if series.forecast is not None and series.historical is not None:
        # the forecast never repeats intervals the historical file already has
        last_end = series.historical["end"].iloc[-1]
        series.forecast = series.forecast[series.forecast["time"] >= last_end]
        if series.forecast.empty:
            series.forecast = None
    return series


# ------------------------------------------------------------ hydro years


def hydro_year(when: pd.DatetimeIndex | pd.Series, start_month: int = 10) -> np.ndarray:
    """Start year of the hydrological year (beginning on ``start_month`` 1)
    that each timestamp falls into; with ``start_month=1`` the calendar year."""
    index = pd.DatetimeIndex(when)
    return np.where(index.month >= start_month, index.year, index.year - 1)


def hydro_year_start(year: int | np.ndarray, start_month: int = 10):
    """1 ``start_month`` of the hydrological year starting in ``year``."""
    if np.ndim(year) == 0:
        return pd.Timestamp(year=int(year), month=start_month, day=1)
    return pd.to_datetime(pd.DataFrame({"year": year, "month": start_month, "day": 1}))


def hydro_year_label(year: int, start_month: int = 10) -> str:
    return str(year) if start_month == 1 else f"{year}/{year + 1}"


def day_of_hydro_year(
    when: pd.DatetimeIndex | pd.Series, start_month: int = 10
) -> np.ndarray:
    """Days since the start of the hydrological year, 1-based.

    Computed on the interval *end* this is the number of days accumulated
    so far: a daily value for 1 October ends on 2 October and counts as
    day 1.
    """
    index = pd.DatetimeIndex(when)
    # the end of an interval that closes a year still belongs to that year
    shifted = index - pd.Timedelta("1ns")
    years = hydro_year(shifted, start_month)
    starts = pd.DatetimeIndex(hydro_year_start(years, start_month))
    # integer floor division keeps the nanosecond (a float would round it away)
    days = (shifted - starts) // pd.Timedelta("1D")
    return np.asarray(days, dtype="int64") + 1


# --------------------------------------------------------------- the table


def plot_table(series: list[RunSeries], *, start_month: int = 10) -> pd.DataFrame:
    """Combine the runs into the tidy table described in the module docstring."""
    parts = []
    for item in series:
        frames = []
        if item.historical is not None:
            frames.append(item.historical.assign(kind=HISTORICAL))
        if item.forecast is not None:
            frames.append(item.forecast.assign(kind=FORECAST))
        if not frames:
            continue
        df = pd.concat(frames, ignore_index=True).sort_values("time")
        df["run"] = item.run
        df["model"] = item.model
        df["forcing"] = item.forcing
        closing = df["end"] - pd.Timedelta("1ns")
        df["hydro_year"] = hydro_year(closing, start_month)
        df["day"] = day_of_hydro_year(df["end"], start_month)
        df["cumulative"] = df.groupby("hydro_year")["smb"].cumsum()
        parts.append(df)
    if not parts:
        return pd.DataFrame(columns=COLUMNS)
    table = pd.concat(parts, ignore_index=True)
    return table[COLUMNS]


def current_hydro_year(table: pd.DataFrame) -> int | None:
    """The newest hydrological year with historical data (None if empty)."""
    hist = table[table["kind"] == HISTORICAL]
    if hist.empty:
        return int(table["hydro_year"].max()) if not table.empty else None
    return int(hist["hydro_year"].max())


def recent(table: pd.DataFrame, days: int = 90) -> pd.DataFrame:
    """The last ``days`` days of historical data plus the whole forecast."""
    if table.empty:
        return table
    hist = table[table["kind"] == HISTORICAL]
    if hist.empty:
        return table
    cutoff = hist["end"].max() - pd.Timedelta(days=days)
    return table[(table["end"] > cutoff)]
