"""The daily orchestrator: every run of a glacier, then figures and publish.

For each computed run: historical run, then forecast run; for each imported
run: import. Runs are independent, a failing one does not stop the others.
A run with its own ``python`` interpreter (a separate environment for a
model whose dependencies conflict with the others) has its steps executed
in a subprocess with that interpreter; the step records its outcome in
``status.json`` like any other and the orchestrator reads it back from
there. Finally the figures of all runs are rebuilt and published, and the
outcome is signalled to ``healthcheck_url`` when one is configured.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from ..config import RunConfig
from ..exceptions import ConfigError
from ..io.timeseries import utc_now
from ..monitoring.healthcheck import ping
from .context import GlacierContext
from .figures import StepOutcome, make_figures, publish
from .runs import RunOutcome, import_results, run_forecast, run_historical

logger = logging.getLogger(__name__)

Outcome = RunOutcome | StepOutcome


@dataclass
class DailyOutcome:
    outcomes: list[Outcome] = field(default_factory=list)
    #: None: no health check configured; else whether the ping was received
    healthcheck: bool | None = None
    #: forcing steps in trouble (``key: message``), from ``status.json``
    forcing_problems: list[str] = field(default_factory=list)

    @property
    def failed(self) -> list[Outcome]:
        return [o for o in self.outcomes if o.state == "failed"]

    @property
    def waiting(self) -> list[Outcome]:
        return [o for o in self.outcomes if o.state == "waiting"]

    @property
    def ok(self) -> bool:
        return not self.failed and not self.forcing_problems

    def summary(self) -> str:
        lines = []
        for o in self.outcomes:
            text = f"{o.label}: {o.state}"
            if o.message:
                text += f" ({o.message})"
            lines.append(text)
        lines.extend(self.forcing_problems)
        return "\n".join(lines)


# ------------------------------------------------------- other interpreter


def needs_subprocess(run: RunConfig) -> bool:
    """True if the run's ``python`` is another interpreter than this one."""
    if run.python is None:
        return False
    return Path(run.python).resolve() != Path(sys.executable).resolve()


def run_step_in_subprocess(
    ctx: GlacierContext, run: RunConfig, step: str
) -> RunOutcome:
    """Execute ``mblm run <step> --run <key>`` with the run's interpreter.

    The outcome is read back from ``status.json``; a subprocess that ends
    without recording the step (crash, missing package) is reported as
    ``failed`` with the end of its output.
    """
    if ctx.config_path is None:
        raise ConfigError(
            f"run {run.key!r} needs its own interpreter, which requires a "
            "glacier.yml path (context built without one)"
        )
    # -P keeps the working directory off sys.path, so a stray
    # ``mb_live_monitor`` folder there cannot shadow the installed package
    cmd = [
        str(run.python),
        "-P",
        "-m",
        "mb_live_monitor.cli",
        "run",
        step,
        str(ctx.config_path),
        "--run",
        run.key,
        "--data-dir",
        str(ctx.paths.data_dir),
    ]
    key = f"run:{run.key}:{step}"
    before = ctx.status()["steps"].get(key)
    started = utc_now().floor("s")
    logger.info("%s: running in %s", run.key, run.python)
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, check=False, cwd=ctx.paths.root
        )
    except OSError as exc:
        message = f"cannot start interpreter {run.python}: {exc}"
        ctx.record(key, "failed", message=message)
        return RunOutcome(run.key, step, "failed", message)
    for line in proc.stdout.splitlines():
        logger.info("%s [subprocess] %s", run.key, line)
    entry = ctx.status()["steps"].get(key)
    # the step recorded itself if the entry changed; an unchanged entry only
    # counts when the CLI ended normally within the same second (timestamps
    # in status.json have second resolution)
    recorded = entry is not None and (
        entry != before
        or (
            proc.returncode in (0, 1)
            and bool(entry.get("last_attempt"))
            and pd.Timestamp(entry["last_attempt"]) >= started
        )
    )
    if not recorded:
        tail = "\n".join(proc.stderr.strip().splitlines()[-5:])
        message = f"interpreter exited with {proc.returncode} without recording: {tail}"
        logger.error("%s: %s", run.key, message)
        ctx.record(key, "failed", message=message)
        return RunOutcome(run.key, step, "failed", message)
    return RunOutcome(
        run.key,
        step,
        entry["state"],
        entry.get("message") or "",
        entry.get("details") or {},
    )


def _step(
    ctx: GlacierContext,
    run: RunConfig,
    step: str,
    now: pd.Timestamp | None,
    force_subprocess: bool,
) -> RunOutcome:
    if force_subprocess or needs_subprocess(run):
        return run_step_in_subprocess(ctx, run, step)
    if step == "historical":
        return run_historical(ctx, run, now=now)
    if step == "forecast":
        return run_forecast(ctx, run, now=now)
    return import_results(ctx, run, now=now)


# ------------------------------------------------------------ orchestrator


def run_daily(
    ctx: GlacierContext,
    *,
    runs: list[str] | None = None,
    now: pd.Timestamp | None = None,
    figures: bool = True,
    force_subprocess: bool = False,
    healthcheck: bool = True,
) -> DailyOutcome:
    """Run the model steps of all (or the given) runs, then figures and publish.

    With ``healthcheck`` (default) and a configured ``healthcheck_url`` the
    outcome is pinged at the end: a success ping when no step failed, the
    summary posted to the failure endpoint otherwise.
    """
    outcome = DailyOutcome()
    selected = [ctx.run(k) for k in runs] if runs else list(ctx.config.runs)
    for run in selected:
        if run.imported:
            outcome.outcomes.append(_step(ctx, run, "import", now, force_subprocess))
            continue
        hist = _step(ctx, run, "historical", now, force_subprocess)
        outcome.outcomes.append(hist)
        if hist.state == "failed":
            logger.warning("%s: skipping forecast after failed historical run", run.key)
            continue
        outcome.outcomes.append(_step(ctx, run, "forecast", now, force_subprocess))
    if figures:
        fig = make_figures(ctx)
        outcome.outcomes.append(fig)
        if fig.ok:
            pub = publish(ctx)
            if pub.state != "skipped":
                outcome.outcomes.append(pub)
    outcome.forcing_problems = forcing_problems(ctx)
    url = ctx.config.healthcheck_url
    if healthcheck and url:
        failed = [f"{o.label}: {o.message}" for o in outcome.failed]
        failed += outcome.forcing_problems
        outcome.healthcheck = ping(
            url, ok=outcome.ok, message="\n".join(failed) or None
        )
    return outcome


#: a live source may be bridged by its stored forecasts for this long
#: before the daily health check reports it
FORCING_GRACE = pd.Timedelta("1D")


def forcing_problems(ctx: GlacierContext, now: pd.Timestamp | None = None) -> list[str]:
    """Forcing steps that the daily health check should report.

    The forcing steps run at their own times and record their state in
    ``status.json``; the models still run on bridged hours, so without
    this the daily ping would stay green through a provider outage. A
    forcing step counts when it is ``failed``, or when it is the live
    update (``forcing:<source>``, no suffix) in ``waiting`` with no
    success for longer than :data:`FORCING_GRACE` before ``now`` (the
    wall clock by default, like the recorded times). A ``waiting``
    backfill is normal (the archive lags) and not reported.
    """
    now = utc_now() if now is None else pd.Timestamp(now)
    problems = []
    for key, entry in sorted(ctx.status()["steps"].items()):
        if not key.startswith("forcing:"):
            continue
        state = entry.get("state")
        if state == "failed":
            pass
        elif state == "waiting" and key.count(":") == 1:
            success = entry.get("last_success")
            if success and pd.Timestamp(success) >= now - FORCING_GRACE:
                continue
        else:
            continue
        message = entry.get("message") or state
        problems.append(f"{key}: {message}")
    return problems
