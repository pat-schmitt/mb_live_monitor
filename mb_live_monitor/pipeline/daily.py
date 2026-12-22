"""The daily orchestrator: every run of a glacier, one after the other.

For each computed run: historical run, then forecast run; for each imported
run: import. Runs are independent, a failing one does not stop the others.
Figures and publishing follow in the visualization steps and are called
from here once they exist.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import pandas as pd

from .context import GlacierContext
from .runs import RunOutcome, import_results, run_forecast, run_historical

logger = logging.getLogger(__name__)


@dataclass
class DailyOutcome:
    outcomes: list[RunOutcome] = field(default_factory=list)

    @property
    def failed(self) -> list[RunOutcome]:
        return [o for o in self.outcomes if o.state == "failed"]

    @property
    def waiting(self) -> list[RunOutcome]:
        return [o for o in self.outcomes if o.state == "waiting"]

    @property
    def ok(self) -> bool:
        return not self.failed

    def summary(self) -> str:
        lines = []
        for o in self.outcomes:
            text = f"{o.run} {o.step}: {o.state}"
            if o.message:
                text += f" ({o.message})"
            lines.append(text)
        return "\n".join(lines)


def run_daily(
    ctx: GlacierContext,
    *,
    runs: list[str] | None = None,
    now: pd.Timestamp | None = None,
) -> DailyOutcome:
    """Run the model steps of all (or the given) runs."""
    outcome = DailyOutcome()
    selected = [ctx.run(k) for k in runs] if runs else list(ctx.config.runs)
    for run in selected:
        if run.imported:
            outcome.outcomes.append(import_results(ctx, run, now=now))
            continue
        hist = run_historical(ctx, run, now=now)
        outcome.outcomes.append(hist)
        if hist.state == "failed":
            logger.warning("%s: skipping forecast after failed historical run", run.key)
            continue
        outcome.outcomes.append(run_forecast(ctx, run, now=now))
    return outcome
