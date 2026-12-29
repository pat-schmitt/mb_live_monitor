"""Pipeline steps per run: historical run, forecast run, import.

Time-step awareness: a model is run step by step
(``time_step``: days, months, ...) and only for steps whose forcing is
complete; the output of every step goes to ``historical_smb.nc`` together
with the state at its end, so an interrupted run resumes at the last saved
step. Forecast runs start from the newest state and cover the complete
steps the forecast allows; their output replaces ``future_smb.nc``.

Status keys: ``run:<key>:historical``, ``run:<key>:forecast``,
``run:<key>:import``. State ``waiting`` means "nothing to do yet" (forcing
incomplete, no new step), not an error.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import pandas as pd
import xarray as xr

from ..config import RunConfig
from ..exceptions import ForcingError, MBLMError
from ..io.netcdf import merge_by_time, open_checked, validate_timeseries
from ..io.timeseries import (
    TIME,
    add_step,
    ceil_step,
    floor_step,
    to_daily,
    to_index,
    utc_now,
)
from ..models.base import MassBalanceModel
from ..smb import TIME_BNDS, compute_smb
from .context import GlacierContext

logger = logging.getLogger(__name__)


@dataclass
class RunOutcome:
    """What a run step did (also written to ``status.json``)."""

    run: str
    step: str
    state: str
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.state == "ok"

    @property
    def label(self) -> str:
        return f"{self.run} {self.step}"


def _outcome(
    ctx: GlacierContext,
    run: RunConfig,
    kind: str,
    state: str,
    message: str = "",
    details: dict[str, Any] | None = None,
) -> RunOutcome:
    details = details or {}
    ctx.record(f"run:{run.key}:{kind}", state, message=message or None, details=details)
    return RunOutcome(run.key, kind, state, message, details)


# ------------------------------------------------------------- historical


def _first_start(
    model: MassBalanceModel, files, cfg_start: pd.Timestamp | None
) -> pd.Timestamp | None:
    """Where a run without any state begins: the configured ``start`` of the
    forcing or the first hour in the file, rounded up to a step boundary."""
    if cfg_start is not None:
        return ceil_step(pd.Timestamp(cfg_start), model.time_step)
    cov = files.coverage()
    if cov is None:
        return None
    return ceil_step(cov.start, model.time_step)


def _load_window(model: MassBalanceModel, files, t0: pd.Timestamp, t1: pd.Timestamp):
    """Complete forcing for ``[t0, t1)`` in the model's forcing step."""
    if model.daily:
        return files.load("historical", t0, t1 - pd.Timedelta("1D"), daily=True)
    step = pd.Timedelta(files.time_step)
    return files.load("historical", t0, t1 - step)


def run_historical(
    ctx: GlacierContext,
    run: RunConfig | str,
    *,
    from_date: pd.Timestamp | str | None = None,
    now: pd.Timestamp | None = None,
    max_steps: int | None = None,
) -> RunOutcome:
    """Advance a computed run step by step as far as the forcing is complete.

    Starts from the newest valid state (or, with ``from_date``, the newest
    state at or before that date, rerunning everything after it; the smb
    file is overwritten where it overlaps). Without any state the model is
    set up and ``initial_state`` is taken at the first step boundary the
    forcing covers. Each step: load the complete forcing window, run,
    check the result and the new state, save the state, append the smb.
    """
    if isinstance(run, str):
        run = ctx.run(run)
    now = pd.Timestamp(now) if now is not None else utc_now()
    details: dict[str, Any] = {}
    try:
        model = ctx.model(run)
        bands = ctx.bands
        files = ctx.files(run.forcing)
        smb_files = ctx.smb_files(run)
        cfg = ctx.forcing_config(run.forcing)
        step = model.time_step

        if from_date is not None:
            # the state saved for from_date itself is included
            limit = pd.Timestamp(from_date).normalize() + pd.Timedelta("1D")
            latest = model.load_latest(before=limit)
        else:
            latest = model.load_latest()
        if latest is None:
            if from_date is not None:
                raise ForcingError(
                    f"{run.key}: no stored state at or before {from_date}"
                )
            t0 = _first_start(model, files, cfg.start)
            if t0 is None:
                return _outcome(
                    ctx, run, "historical", "waiting", "no forcing data yet"
                )
            model.setup(bands)
            state = model.initial_state(bands, t0)
            model.save_checked(state, t0)
            logger.info("%s: initial state created for %s", run.key, t0.date())
        else:
            when, state = latest
            t0 = pd.Timestamp(when)
        details["start"] = str(t0.date())

        complete = files.complete_until(t0)
        if complete is None:
            return _outcome(
                ctx,
                run,
                "historical",
                "waiting",
                f"forcing of {run.forcing} does not cover {t0.date()} without a gap",
                details,
            )
        # the last hour covered belongs to the step [floor, floor+step)
        covered_until = complete + pd.Timedelta(files.time_step)
        t_end = floor_step(covered_until, step)
        details["forcing_complete_until"] = str(covered_until)[:16]
        if t_end <= t0:
            return _outcome(
                ctx,
                run,
                "historical",
                "waiting",
                f"no complete {step} step after {t0.date()} yet",
                details,
            )

        n_steps = 0
        t = t0
        while t < t_end and (max_steps is None or n_steps < max_steps):
            t1 = add_step(t, step)
            forcing = _load_window(model, files, t, t1)
            result = model.check_result(model.run(state, forcing, bands, t, t1), bands)
            state = result.state
            model.save_checked(state, t1)
            smb = compute_smb(result, bands, step=step, attrs=ctx.smb_attrs(run))
            smb_files.append_historical(smb)
            if result.diagnostics:
                logger.debug("%s: %s -> %s %s", run.key, t, t1, result.diagnostics)
            t = t1
            n_steps += 1
        model.state_store.prune()
        details.update({"steps_run": n_steps, "state_at": str(t.date())})
        return _outcome(ctx, run, "historical", "ok", "", details)
    except MBLMError as exc:
        logger.error("%s: historical run failed: %s", run.key, exc)
        return _outcome(ctx, run, "historical", "failed", str(exc), details)


# --------------------------------------------------------------- forecast


def _forecast_forcing(
    model: MassBalanceModel, files, t0: pd.Timestamp
) -> xr.Dataset | None:
    """Hourly historical from ``t0`` joined with the forecast, aggregated to
    the model's forcing step. None when there is no forecast file."""
    if not files.future.exists():
        return None
    names = list(files.variables)
    merged = open_checked(files.future, required_vars=names)[names]
    if files.historical.exists():
        hist = open_checked(files.historical, required_vars=names)
        hist = hist[names].sel({TIME: slice(t0, None)})
        if hist[TIME].size:
            merged = merge_by_time(hist, merged, priority="old").dataset
    merged = merged.sel({TIME: slice(t0, None)})
    if merged[TIME].size == 0:
        return None
    validate_timeseries(
        merged, allow_gaps=False, step=files.time_step, source="forecast forcing"
    )
    if to_index(merged)[0] != t0:
        raise ForcingError(
            f"forecast forcing starts {to_index(merged)[0]}, state is valid at {t0}"
        )
    if model.daily:
        merged = to_daily(merged, how=files.daily_how)
    return merged


def run_forecast(
    ctx: GlacierContext, run: RunConfig | str, *, now: pd.Timestamp | None = None
) -> RunOutcome:
    """Run from the newest state over the forecast; replaces ``future_smb.nc``.

    The forcing is the historical file from the state's date on, joined
    with ``future_climate.nc`` (the forecast only fills what the analysis
    does not cover), cut to complete steps. The state is not saved.
    """
    if isinstance(run, str):
        run = ctx.run(run)
    details: dict[str, Any] = {}
    try:
        model = ctx.model(run)
        bands = ctx.bands
        files = ctx.files(run.forcing)
        smb_files = ctx.smb_files(run)
        latest = model.load_latest()
        if latest is None:
            return _outcome(ctx, run, "forecast", "waiting", "no state yet", details)
        when, state = latest
        t0 = pd.Timestamp(when)
        details["start"] = str(t0.date())
        forcing = _forecast_forcing(model, files, t0)
        if forcing is None:
            return _outcome(
                ctx,
                run,
                "forecast",
                "waiting",
                "no forecast forcing available",
                details,
            )
        forcing_step = (
            pd.Timedelta("1D") if model.daily else pd.Timedelta(files.time_step)
        )
        end = to_index(forcing)[-1] + forcing_step
        t1 = floor_step(end, model.time_step)
        if t1 <= t0:
            return _outcome(
                ctx,
                run,
                "forecast",
                "waiting",
                f"forecast shorter than one {model.time_step} step",
                details,
            )
        # the model gets exactly [t0, t1): what the forecast holds beyond the
        # last complete step would otherwise end up in a partial last step
        forcing = forcing.sel({TIME: slice(None, t1 - forcing_step)})
        result = model.check_result(model.run(state, forcing, bands, t0, t1), bands)
        smb = compute_smb(
            result,
            bands,
            step=model.time_step,
            attrs={**ctx.smb_attrs(run), "forecast_issued": str(utc_now())[:16]},
        )
        smb_files.replace_future(smb)
        details.update({"end": str(t1)[:16], "steps": int(result.mb_bands.sizes[TIME])})
        return _outcome(ctx, run, "forecast", "ok", "", details)
    except MBLMError as exc:
        logger.error("%s: forecast run failed: %s", run.key, exc)
        return _outcome(ctx, run, "forecast", "failed", str(exc), details)


# ----------------------------------------------------------------- import


def import_results(
    ctx: GlacierContext, run: RunConfig | str, *, now: pd.Timestamp | None = None
) -> RunOutcome:
    """Fetch an imported run's output and store it in the smb files.

    Intervals that end at or before ``now`` go to ``historical_smb.nc``
    (merged, newest wins), later ones replace ``future_smb.nc``.
    """
    if isinstance(run, str):
        run = ctx.run(run)
    now = pd.Timestamp(now) if now is not None else utc_now()
    details: dict[str, Any] = {}
    try:
        importer = ctx.importer(run)
        smb_files = ctx.smb_files(run)
        since = smb_files.last_time()
        ds = importer.fetch(since, None)
        ds.attrs.update(ctx.smb_attrs(run))
        ends = pd.DatetimeIndex(ds[TIME_BNDS].values[:, 1])
        past = ds.isel({TIME: ends <= now})
        future = ds.isel({TIME: ends > now})
        if past[TIME].size:
            result = smb_files.append_historical(past)
            details.update(
                {
                    "n_added": result.n_added,
                    "n_replaced": result.n_replaced,
                    "end": str(past[TIME].values[-1])[:16],
                }
            )
        if future[TIME].size:
            smb_files.replace_future(future)
            details["forecast_end"] = str(future[TIME].values[-1])[:16]
        if not past[TIME].size and not future[TIME].size:
            return _outcome(ctx, run, "import", "waiting", "nothing new", details)
        return _outcome(ctx, run, "import", "ok", "", details)
    except MBLMError as exc:
        logger.error("%s: import failed: %s", run.key, exc)
        return _outcome(ctx, run, "import", "failed", str(exc), details)
