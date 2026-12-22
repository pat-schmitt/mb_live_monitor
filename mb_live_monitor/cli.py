"""Command line interface ``mblm``.

Inspection: ``config validate|show|paths``, ``status``, ``cron render``,
``forcing list``, ``models list``, ``importers list``, ``smb``.
Setting up a glacier: ``setup``. Pipeline steps (what the crontab calls):
``forcing update|backfill``, ``run daily|historical|forecast|import``,
``figures`` (rebuild and publish by hand).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .config import GlacierConfig
from .exceptions import MBLMError
from .monitoring.status import load_status, problems, summary
from .paths import GlacierPaths, resolve_data_dir

#: wrapper script shipped with the repository (used when installed editable)
DEFAULT_WRAPPER = (
    Path(__file__).resolve().parents[1] / "scripts" / "cron" / "mblm_run.sh"
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mblm", description="mb_live_monitor: live glacier mass balance monitor"
    )
    parser.add_argument("--version", action="version", version=f"mblm {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    config = sub.add_parser("config", help="inspect glacier configuration files")
    config_sub = config.add_subparsers(dest="subcommand", required=True)

    validate = config_sub.add_parser("validate", help="validate a glacier.yml")
    validate.add_argument("path", help="path to glacier.yml")

    show = config_sub.add_parser(
        "show", help="print the resolved configuration as JSON"
    )
    show.add_argument("path", help="path to glacier.yml")

    paths = config_sub.add_parser("paths", help="print the runtime directory layout")
    paths.add_argument("path", help="path to glacier.yml")
    paths.add_argument("--data-dir", help="data directory (default: $MBLM_DATA_DIR)")

    status = sub.add_parser("status", help="print status.json of a glacier")
    status.add_argument("path", help="path to glacier.yml")
    status.add_argument("--data-dir", help="data directory (default: $MBLM_DATA_DIR)")

    cron = sub.add_parser("cron", help="crontab generation")
    cron_sub = cron.add_subparsers(dest="subcommand", required=True)
    render = cron_sub.add_parser(
        "render", help="print crontab lines for one or more glacier.yml files"
    )
    render.add_argument("paths", nargs="+", help="glacier.yml files")
    render.add_argument("--data-dir", help="data directory (default: $MBLM_DATA_DIR)")
    render.add_argument(
        "--wrapper",
        help="path of mblm_run.sh (default: scripts/cron/mblm_run.sh of the checkout)",
    )

    forcing = sub.add_parser("forcing", help="forcing sources")
    forcing_sub = forcing.add_subparsers(dest="subcommand", required=True)
    forcing_sub.add_parser("list", help="list known forcing sources and their status")
    update = forcing_sub.add_parser(
        "update", help="fetch the newest data of a source (cron step)"
    )
    _glacier_args(update)
    update.add_argument("source", help="forcing source name from glacier.yml")
    update.add_argument(
        "--forecast",
        action="store_true",
        help="fetch the multi-day forecast now, regardless of forecast_at",
    )
    backfill = forcing_sub.add_parser(
        "backfill", help="close gaps of the historical file from the archive"
    )
    _glacier_args(backfill)
    backfill.add_argument("source", help="forcing source name from glacier.yml")
    backfill.add_argument(
        "--from", dest="start", help="first day to cover (default: source start)"
    )
    backfill.add_argument(
        "--force", action="store_true", help="run even if the interval has not passed"
    )

    models = sub.add_parser("models", help="mass balance models")
    models_sub = models.add_subparsers(dest="subcommand", required=True)
    models_sub.add_parser("list", help="list known models and their status")

    importers = sub.add_parser("importers", help="importers of external output")
    importers_sub = importers.add_subparsers(dest="subcommand", required=True)
    importers_sub.add_parser("list", help="list known importers and their status")

    run = sub.add_parser("run", help="model runs")
    run_sub = run.add_subparsers(dest="subcommand", required=True)
    daily = run_sub.add_parser(
        "daily", help="historical + forecast run (or import) of every run (cron step)"
    )
    _glacier_args(daily)
    daily.add_argument("--run", action="append", help="only this run key (repeatable)")
    historical = run_sub.add_parser(
        "historical", help="advance a run as far as the forcing is complete"
    )
    _glacier_args(historical)
    historical.add_argument("--run", action="append", help="run key (repeatable)")
    historical.add_argument(
        "--from-date",
        help="rerun from the newest state at or before this date (recovery)",
    )
    forecast = run_sub.add_parser("forecast", help="forecast run from the newest state")
    _glacier_args(forecast)
    forecast.add_argument("--run", action="append", help="run key (repeatable)")
    imp = run_sub.add_parser("import", help="fetch the output of imported runs")
    _glacier_args(imp)
    imp.add_argument("--run", action="append", help="run key (repeatable)")

    smb = sub.add_parser("smb", help="check and summarize the smb files of the runs")
    _glacier_args(smb)
    smb.add_argument("--run", action="append", help="run key (repeatable)")

    figures = sub.add_parser("figures", help="rebuild the figures and publish them")
    _glacier_args(figures)
    figures.add_argument(
        "--no-publish", action="store_true", help="write the figures, do not publish"
    )

    setup = sub.add_parser(
        "setup", help="create the runtime directory of a glacier from its glacier.yml"
    )
    _glacier_args(setup)
    setup.add_argument(
        "--bands",
        help="elevation bands file (netCDF or OGGM elevation_band_flowline.csv); "
        "default: elevation_bands.path of the configuration",
    )
    setup.add_argument(
        "--force", action="store_true", help="replace existing elevation bands"
    )
    setup.add_argument(
        "--refetch",
        action="store_true",
        help="download the OGGM glacier directory again (implies --force)",
    )

    return parser


def _glacier_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("path", help="path to glacier.yml")
    parser.add_argument("--data-dir", help="data directory (default: $MBLM_DATA_DIR)")
    parser.add_argument(
        "--log-level", default="INFO", help="DEBUG, INFO (default), WARNING, ERROR"
    )


def _context(args: argparse.Namespace):
    """Build the glacier context and start logging into its log directory."""
    from .monitoring.logging import setup_logging
    from .pipeline.context import GlacierContext

    ctx = GlacierContext.load(args.path, args.data_dir)
    setup_logging(ctx.paths.logs_dir / "mblm.log", level=args.log_level.upper())
    return ctx


def _selected_runs(ctx, keys: list[str] | None) -> list:
    return [ctx.run(k) for k in keys] if keys else list(ctx.config.runs)


def _report(outcomes) -> int:
    """Print one line per outcome; exit code 1 if anything failed."""
    failed = False
    for o in outcomes:
        text = f"{o.label}: {o.state}"
        if o.message:
            text += f" ({o.message})"
        print(text)
        failed = failed or o.state == "failed"
    return 1 if failed else 0


def _cmd_figures(args: argparse.Namespace) -> int:
    from .pipeline.figures import make_figures, publish

    ctx = _context(args)
    outcomes = [make_figures(ctx)]
    if outcomes[0].ok and not args.no_publish:
        outcomes.append(publish(ctx))
    return _report(outcomes)


def _cmd_setup(args: argparse.Namespace) -> int:
    from .monitoring.logging import setup_logging
    from .pipeline.setup import setup_glacier

    setup_logging(level=args.log_level.upper())
    ctx, report = setup_glacier(
        args.path,
        args.data_dir,
        bands_file=args.bands,
        force=args.force,
        refetch=args.refetch,
    )
    print(report.summary())
    print(
        f"next: mblm forcing backfill/update, then mblm run daily ({ctx.config_path})"
    )
    return 0


def _cmd_forcing_update(args: argparse.Namespace) -> int:
    from .pipeline.forcing import update_forcing

    ctx = _context(args)
    forecast = True if args.forecast else None
    return _report([update_forcing(ctx, args.source, forecast=forecast)])


def _cmd_forcing_backfill(args: argparse.Namespace) -> int:
    from .pipeline.forcing import backfill

    ctx = _context(args)
    return _report([backfill(ctx, args.source, start=args.start, force=args.force)])


def _cmd_run_daily(args: argparse.Namespace) -> int:
    from .pipeline.daily import run_daily

    ctx = _context(args)
    return _report(run_daily(ctx, runs=args.run).outcomes)


def _cmd_run_historical(args: argparse.Namespace) -> int:
    from .pipeline.runs import run_historical

    ctx = _context(args)
    runs = [r for r in _selected_runs(ctx, args.run) if not r.imported]
    return _report([run_historical(ctx, r, from_date=args.from_date) for r in runs])


def _cmd_run_forecast(args: argparse.Namespace) -> int:
    from .pipeline.runs import run_forecast

    ctx = _context(args)
    runs = [r for r in _selected_runs(ctx, args.run) if not r.imported]
    return _report([run_forecast(ctx, r) for r in runs])


def _cmd_run_import(args: argparse.Namespace) -> int:
    from .pipeline.runs import import_results

    ctx = _context(args)
    runs = [r for r in _selected_runs(ctx, args.run) if r.imported]
    return _report([import_results(ctx, r) for r in runs])


def _cmd_smb(args: argparse.Namespace) -> int:
    from .exceptions import DataFileError
    from .pipeline.context import GlacierContext

    ctx = GlacierContext.load(args.path, args.data_dir)
    code = 0
    for run in _selected_runs(ctx, args.run):
        files = ctx.smb_files(run)
        for which in ("historical", "future"):
            path = files.path(which)
            if not path.exists():
                print(f"{run.key} {which}: no file")
                continue
            try:
                ds = files.load(which)
            except DataFileError as exc:
                print(f"{run.key} {which}: INVALID ({exc})")
                code = 1
                continue
            start = str(ds.time.values[0])[:10]
            end = str(ds.time_bnds.values[-1, 1])[:10]
            total = float(ds["smb"].sum())
            print(
                f"{run.key} {which}: {ds.time.size} step(s) {start} to {end}, "
                f"sum {total:.0f} kg m-2"
            )
    return code


def _cmd_status(args: argparse.Namespace) -> int:
    config = GlacierConfig.from_yaml(args.path)
    paths = GlacierPaths.for_config(config, args.data_dir)
    status = load_status(paths.status_file, config.id)
    print(summary(status))
    return 1 if problems(status) else 0


def _cmd_config_validate(args: argparse.Namespace) -> int:
    config = GlacierConfig.from_yaml(args.path)
    runs = ", ".join(config.run_keys)
    print(f"OK: {args.path} ({config.id}, {len(config.runs)} run(s): {runs})")
    return 0


def _cmd_config_show(args: argparse.Namespace) -> int:
    config = GlacierConfig.from_yaml(args.path)
    print(json.dumps(config.model_dump(mode="json"), indent=2))
    return 0


def _cmd_config_paths(args: argparse.Namespace) -> int:
    config = GlacierConfig.from_yaml(args.path)
    paths = GlacierPaths.for_config(config, args.data_dir)
    print(paths.root)
    print(f"  {paths.config_file.name}")
    print(f"  {paths.static_dir.name}/")
    for source in config.forcing:
        print(f"  forcing/{source}/")
    for run in config.runs:
        print(f"  runs/{run.key}/")
    print(f"  {paths.logs_dir.name}/")
    print(f"  {paths.status_file.name}")
    output = config.output_dir or paths.default_output_dir
    print(f"output_dir: {output}")
    return 0


def _cmd_cron_render(args: argparse.Namespace) -> int:
    from .pipeline.schedule import render_crontab

    data_dir = resolve_data_dir(args.data_dir)
    wrapper = Path(args.wrapper) if args.wrapper else DEFAULT_WRAPPER
    if not wrapper.is_file():
        raise MBLMError(
            f"cron wrapper {wrapper} not found; pass --wrapper with the location of "
            "scripts/cron/mblm_run.sh"
        )
    entries = [(GlacierConfig.from_yaml(p), Path(p)) for p in args.paths]
    print(render_crontab(entries, wrapper=wrapper, data_dir=data_dir), end="")
    return 0


def _print_plugins(registry) -> int:
    width = max(len(name) for name, _ in registry.describe()) if registry.names() else 0
    for name, status in registry.describe():
        line = f"{name:<{width}}  {status}"
        if status == "loaded":
            cls = registry.get(name)
            extra = getattr(cls, "extra", None)
            description = getattr(cls, "description", "")
            line += f"  [{extra or 'base'}]"
            if description:
                line += f"  {description}"
        print(line)
    return 0


def _cmd_forcing_list(args: argparse.Namespace) -> int:
    from .forcing.registry import registry

    return _print_plugins(registry)


def _cmd_models_list(args: argparse.Namespace) -> int:
    from .models.registry import registry

    return _print_plugins(registry)


def _cmd_importers_list(args: argparse.Namespace) -> int:
    from .importers.registry import registry

    return _print_plugins(registry)


_COMMANDS = {
    ("config", "validate"): _cmd_config_validate,
    ("config", "show"): _cmd_config_show,
    ("config", "paths"): _cmd_config_paths,
    ("status", None): _cmd_status,
    ("cron", "render"): _cmd_cron_render,
    ("forcing", "list"): _cmd_forcing_list,
    ("forcing", "update"): _cmd_forcing_update,
    ("forcing", "backfill"): _cmd_forcing_backfill,
    ("models", "list"): _cmd_models_list,
    ("importers", "list"): _cmd_importers_list,
    ("run", "daily"): _cmd_run_daily,
    ("run", "historical"): _cmd_run_historical,
    ("run", "forecast"): _cmd_run_forecast,
    ("run", "import"): _cmd_run_import,
    ("smb", None): _cmd_smb,
    ("figures", None): _cmd_figures,
    ("setup", None): _cmd_setup,
}


#: comma-separated modules to import before any command (plugins outside
#: the package register themselves on import)
PLUGINS_ENV = "MBLM_PLUGINS"


def load_external_plugins() -> list[str]:
    """Import the modules named in :data:`PLUGINS_ENV`; returns their names."""
    import importlib
    import os

    names = [n.strip() for n in os.environ.get(PLUGINS_ENV, "").split(",") if n.strip()]
    for name in names:
        try:
            importlib.import_module(name)
        except ImportError as exc:
            raise MBLMError(f"{PLUGINS_ENV}: cannot import {name!r}: {exc}") from exc
    return names


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point; returns the process exit code."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    handler = _COMMANDS[(args.command, getattr(args, "subcommand", None))]
    try:
        load_external_plugins()
        return handler(args)
    except MBLMError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
