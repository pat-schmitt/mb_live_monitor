"""Minimal forcing source and model used by the tests (and as templates).

``DummySource`` generates synthetic hourly ``tas``/``pr`` series without
any network access; ``DummyModel`` is a degree-day model with a JSON state.
Both register with the real registries, so the pipeline can be exercised
end to end with ``forcing: dummy_source`` and ``model: dummy_model``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import xarray as xr

from mb_live_monitor.exceptions import DataFileError
from mb_live_monitor.forcing.base import ForcingSource, GridPoint
from mb_live_monitor.forcing.registry import register as register_source
from mb_live_monitor.forcing.variables import K0
from mb_live_monitor.glacier.elevation_bands import ElevationBands
from mb_live_monitor.importers.base import ResultImporter
from mb_live_monitor.importers.registry import register as register_importer
from mb_live_monitor.models.base import BAND, TIME, MassBalanceModel, RunResult
from mb_live_monitor.models.registry import register as register_model
from mb_live_monitor.smb import build_smb_dataset

DEFAULT_NOW = "2026-06-10T12:00"


def synthetic_hourly(index: pd.DatetimeIndex, *, offset: float = 0.0) -> xr.Dataset:
    """Deterministic hourly ``tas`` (K) and ``pr`` (kg m-2) for ``index``.

    Temperature follows a daily cycle around 5 degC; 0.5 kg m-2 of
    precipitation falls every sixth hour.
    """
    hours = index.hour.values
    tas = K0 + 5.0 + 8.0 * np.sin(2 * math.pi * hours / 24.0) + offset
    pr = np.where(hours % 6 == 0, 0.5, 0.0)
    return xr.Dataset(
        {"tas": (TIME, tas.astype("float64")), "pr": (TIME, pr)},
        coords={TIME: index.values},
    )


@register_source
class DummySource(ForcingSource):
    """Synthetic hourly forcing, configurable through ``options``.

    Options: ``now`` (newest available hour, default 2026-06-10T12:00),
    ``lookback_hours`` (default 48), ``offset`` added to the temperature
    (default 0).
    """

    name = "dummy_source"
    description = "synthetic hourly data for tests"
    variables_available = frozenset({"tas", "pr"})
    time_step = "1h"
    latency = "0h"
    supports_forecast = True
    supports_archive = True
    default_schedule = ("03:00",)

    @property
    def now(self) -> pd.Timestamp:
        return pd.Timestamp(self.options.get("now", DEFAULT_NOW)).floor("h")

    def grid_point(self, lat: float, lon: float) -> GridPoint:
        return GridPoint(
            lat=round(lat, 1),
            lon=round(lon, 1),
            height=3000.0,
            index=0,
            distance_m=10.0,
        )

    def _make(self, index: pd.DatetimeIndex, variables: Iterable[str]) -> xr.Dataset:
        names = self.check_variables(variables)
        ds = synthetic_hourly(index, offset=float(self.options.get("offset", 0.0)))
        ds = ds[names]
        ds.attrs["source"] = self.name
        return self.check_output(ds, names)

    def fetch_latest(
        self,
        point: GridPoint,
        variables: Iterable[str],
        *,
        since: pd.Timestamp | None = None,
    ) -> xr.Dataset:
        lookback = int(self.options.get("lookback_hours", 48))
        start = (
            pd.Timestamp(since)
            if since is not None
            else self.now - pd.Timedelta(hours=lookback)
        )
        # the dummy's data end at `now`: asked for later hours it serves
        # its last hour again (a provider with nothing new yet)
        start = min(start, self.now)
        ds = self._make(pd.date_range(start, self.now, freq="1h"), variables)
        ds.attrs.update(point.as_attrs())
        return ds

    def fetch_forecast(
        self,
        point: GridPoint,
        variables: Iterable[str],
        *,
        horizon: pd.Timedelta | str = "5D",
    ) -> xr.Dataset:
        start = self.now + pd.Timedelta("1h")
        end = self.now + pd.Timedelta(horizon)
        ds = self._make(pd.date_range(start, end, freq="1h"), variables)
        ds.attrs.update(point.as_attrs())
        return ds

    def fetch_archive(
        self,
        point: GridPoint,
        variables: Iterable[str],
        t0: pd.Timestamp | str,
        t1: pd.Timestamp | str,
    ) -> xr.Dataset:
        ds = self._make(pd.date_range(t0, t1, freq="1h"), variables)
        ds.attrs.update(point.as_attrs())
        return ds


@register_model
class DummyModel(MassBalanceModel):
    """Degree-day model on daily forcing with a JSON state (snow per band).

    Options: ``ddf`` (kg m-2 K-1 d-1, default 5), ``lapse_rate`` (K m-1,
    default -0.0065), ``snow_threshold`` (degC, default 2).
    """

    name = "dummy_model"
    description = "degree-day toy model for tests"
    time_step = "1D"
    state_suffix = ".json"

    def setup(self, bands: ElevationBands) -> None:
        self.workdir.mkdir(parents=True, exist_ok=True)
        (self.workdir / "bands.json").write_text(json.dumps(bands.height.tolist()))

    def initial_state(self, bands: ElevationBands, when: Any) -> dict:
        return {"snow": [0.0] * bands.n, "valid_at": str(pd.Timestamp(when).date())}

    def load_state(self, path: Path) -> dict:
        return json.loads(Path(path).read_text())

    def save_state(self, state: dict, path: Path) -> None:
        Path(path).write_text(json.dumps(state))

    def check_state(self, state: dict) -> list[str]:
        problems = []
        snow = state.get("snow")
        if not isinstance(snow, list) or not snow:
            return ["state has no 'snow' list"]
        if any(not math.isfinite(v) for v in snow):
            problems.append("snow contains non-finite values")
        if any(v < 0 for v in snow):
            problems.append("snow is negative")
        return problems

    def run(
        self,
        state: dict,
        forcing: xr.Dataset,
        bands: ElevationBands,
        t0: pd.Timestamp,
        t1: pd.Timestamp,
    ) -> RunResult:
        ddf = float(self.options.get("ddf", 5.0))
        lapse = float(self.options.get("lapse_rate", -0.0065))
        threshold = float(self.options.get("snow_threshold", 2.0))
        ref_hgt = float(forcing.attrs.get("ref_hgt", float(np.mean(bands.height))))
        window = forcing.sel({TIME: slice(t0, t1 - pd.Timedelta("1D"))})
        temp_c = (
            window["tas"].values[:, None]
            - K0
            + lapse * (bands.height - ref_hgt)[None, :]
        )
        prcp = window["pr"].values[:, None]
        accumulation = np.where(temp_c < threshold, prcp, 0.0)
        melt = np.maximum(temp_c, 0.0) * ddf
        mb = accumulation - melt
        new_snow = np.maximum(np.asarray(state["snow"]) + mb.sum(axis=0), 0.0)
        coords = {TIME: window[TIME].values, BAND: np.arange(bands.n)}
        mb_bands = xr.DataArray(mb, dims=(TIME, BAND), coords=coords)
        new_state = {"snow": new_snow.tolist(), "valid_at": str(t1.date())}
        return RunResult(
            new_state,
            mb_bands,
            components={
                "acc": xr.DataArray(accumulation, dims=(TIME, BAND), coords=coords),
                "melt": xr.DataArray(melt, dims=(TIME, BAND), coords=coords),
            },
            diagnostics={"melt": float(melt.sum()), "acc": float(accumulation.sum())},
        )


@register_model
class DummyMonthlyModel(DummyModel):
    """The dummy model with monthly output (like PyGEM): daily forcing in,
    one value per calendar month out. Used to test time-step-aware runs."""

    name = "dummy_monthly"
    description = "monthly degree-day toy model for tests"
    time_step = "MS"

    def run(self, state, forcing, bands, t0, t1) -> RunResult:
        daily = super().run(state, forcing, bands, t0, t1)
        monthly = daily.mb_bands.resample({TIME: "MS"}).sum()
        components = {
            k: v.resample({TIME: "MS"}).sum() for k, v in daily.components.items()
        }
        return RunResult(daily.state, monthly, components=components)


@register_model
class DummyHourlyModel(DummyModel):
    """The dummy model on hourly forcing (like COSIPY): degree-hours in, one
    value per day out. It relies on the forcing covering exactly ``[t0, t1)``
    and aggregates everything it is given, as a real hourly model would."""

    name = "dummy_hourly"
    description = "hourly degree-day toy model for tests"
    forcing_step = "1h"
    time_step = "1D"

    def run(self, state, forcing, bands, t0, t1) -> RunResult:
        ddf = float(self.options.get("ddf", 5.0)) / 24.0
        lapse = float(self.options.get("lapse_rate", -0.0065))
        threshold = float(self.options.get("snow_threshold", 2.0))
        ref_hgt = float(forcing.attrs.get("ref_hgt", float(np.mean(bands.height))))
        temp_c = (
            forcing["tas"].values[:, None]
            - K0
            + lapse * (bands.height - ref_hgt)[None, :]
        )
        prcp = forcing["pr"].values[:, None]
        mb = np.where(temp_c < threshold, prcp, 0.0) - np.maximum(temp_c, 0.0) * ddf
        hourly = xr.DataArray(
            mb,
            dims=(TIME, BAND),
            coords={TIME: forcing[TIME].values, BAND: np.arange(bands.n)},
        )
        daily = hourly.resample({TIME: "1D"}).sum()
        new_snow = np.maximum(np.asarray(state["snow"]) + mb.sum(axis=0), 0.0)
        new_state = {"snow": new_snow.tolist(), "valid_at": str(t1.date())}
        return RunResult(new_state, daily)


@register_importer
class DummyImporter(ResultImporter):
    """Synthetic daily glacier-wide output, as a provider would deliver it.

    Options: ``now`` (first day that is not yet available, default the date
    of ``DEFAULT_NOW``), ``days`` (length of the series, default 30),
    ``area`` (m2, default 5e6).
    """

    name = "dummy_importer"
    description = "synthetic imported output for tests"

    def fetch(
        self, t0: pd.Timestamp | None = None, t1: pd.Timestamp | None = None
    ) -> xr.Dataset:
        end = pd.Timestamp(self.options.get("now", DEFAULT_NOW)).normalize()
        days = int(self.options.get("days", 30))
        time = pd.date_range(end - pd.Timedelta(days=days), periods=days, freq="1D")
        doy = time.dayofyear.values
        melt = np.maximum(0.0, 20.0 * np.sin(2 * math.pi * (doy - 80) / 365.0))
        acc = np.where(melt < 5.0, 3.0, 0.0)
        ds = build_smb_dataset(
            time,
            acc - melt,
            step="1D",
            area=float(self.options.get("area", 5e6)),
            components={"acc": acc, "melt": melt},
            attrs={"provider": "dummy provider"},
        )
        if t0 is not None or t1 is not None:
            ds = ds.sel({TIME: slice(t0, t1)})
        if ds[TIME].size == 0:
            raise DataFileError(f"{self.run_key}: no data for [{t0}, {t1}]")
        return self.check_output(ds)
