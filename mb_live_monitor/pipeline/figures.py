"""Pipeline steps ``figures`` and ``publish``.

``make_figures`` reads the smb files of every run and writes the PNG,
HTML, JSON and CSV products into the glacier's ``figures/`` directory;
``publish`` copies them atomically into ``output_dir`` (a web folder, for
example) so the website always sees either the old or the new complete
file. Both record under the status keys ``figures`` and ``publish``.
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..exceptions import MBLMError, MissingDependencyError
from ..io.atomic import atomic_replace
from ..io.backups import rotate_old
from ..visualization import interactive, static
from ..visualization.series import load_run_series, plot_table
from .context import GlacierContext

logger = logging.getLogger(__name__)

#: suffixes of the files that are published
PUBLISHED_SUFFIXES = (".png", ".html", ".json", ".csv")


@dataclass
class StepOutcome:
    """Outcome of a glacier-wide step (figures, publish)."""

    step: str
    state: str
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.state == "ok"

    @property
    def label(self) -> str:
        return self.step


def figure_stem(ctx: GlacierContext) -> str:
    """File name stem of the products: the glacier id (what the website uses)."""
    return ctx.config.id


def make_figures(ctx: GlacierContext) -> StepOutcome:
    """Write all figures of a glacier into ``<glacier>/figures/``.

    Runs without smb files are skipped; without any data the step is
    ``waiting``. Missing Plotly only skips the interactive products.
    """
    details: dict[str, Any] = {}
    try:
        series = [load_run_series(ctx.smb_files(run)) for run in ctx.config.runs]
        series = [s for s in series if not s.empty]
        cfg = ctx.config.figures
        table = plot_table(series, start_month=cfg.hydro_year_start_month)
        if table.empty:
            return _record(ctx, "figures", "waiting", "no smb data yet", details)
        out_dir = ctx.paths.default_output_dir
        stem = figure_stem(ctx)
        title = ctx.config.name
        written = static.write_static(
            table,
            out_dir,
            stem,
            title=title,
            start_month=cfg.hydro_year_start_month,
            recent_days=cfg.recent_days,
        )
        message = ""
        try:
            written.update(
                interactive.write_interactive(
                    table,
                    out_dir,
                    stem,
                    title=title,
                    start_month=cfg.hydro_year_start_month,
                    recent_days=cfg.recent_days,
                    plotlyjs=cfg.plotlyjs,
                )
            )
        except MissingDependencyError as exc:
            message = "interactive figures skipped: plotly not installed"
            logger.warning("%s (%s)", message, str(exc).splitlines()[0])
        hist = table[table["kind"] == "historical"]
        details.update(
            {
                "runs": sorted(s.run for s in series),
                "files": len(written),
                "end": str(hist["end"].max())[:16] if not hist.empty else None,
            }
        )
        return _record(ctx, "figures", "ok", message, details)
    except MBLMError as exc:
        logger.error("figures failed: %s", exc)
        return _record(ctx, "figures", "failed", str(exc), details)


def publish(ctx: GlacierContext) -> StepOutcome:
    """Copy the products of ``figures/`` atomically into ``output_dir``.

    The previous version of every file is kept as ``<name>_old<suffix>``
    next to it. Without ``output_dir`` the step is skipped (the figures
    stay in the glacier directory).

    Order per file: the new version is first copied to a temporary name in
    the target folder, then the current file is copied to ``_old``, then
    the temporary file is renamed over the current one. The current file
    therefore exists at every moment, and a failed copy (disk full, ...)
    leaves both the current and the ``_old`` version untouched.
    """
    target = ctx.config.output_dir
    if target is None:
        logger.info("publish: no output_dir configured, figures stay local")
        return StepOutcome("publish", "skipped", "no output_dir configured")
    source = ctx.paths.default_output_dir
    details: dict[str, Any] = {"output_dir": str(target)}
    try:
        files = (
            sorted(
                p
                for p in source.iterdir()
                if p.is_file()
                and p.suffix in PUBLISHED_SUFFIXES
                and not p.stem.endswith("_old")
            )
            if source.is_dir()
            else []
        )
        if not files:
            return _record(ctx, "publish", "waiting", "no figures to publish", details)
        Path(target).mkdir(parents=True, exist_ok=True)
        for path in files:
            dest = Path(target) / path.name
            with atomic_replace(dest) as tmp:
                shutil.copy2(path, tmp)
                rotate_old(dest)
        details["files"] = len(files)
        logger.info("published %d file(s) to %s", len(files), target)
        return _record(ctx, "publish", "ok", "", details)
    except (OSError, MBLMError) as exc:
        logger.error("publish failed: %s", exc)
        return _record(ctx, "publish", "failed", str(exc), details)


def _record(
    ctx: GlacierContext,
    step: str,
    state: str,
    message: str,
    details: dict[str, Any],
) -> StepOutcome:
    ctx.record(step, state, message=message or None, details=details)
    return StepOutcome(step, state, message, details)
