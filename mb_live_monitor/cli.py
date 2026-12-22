"""Command line interface ``mblm``.

Available: ``config``, ``status``, ``cron render``, ``forcing list`` and
``models list``. The pipeline commands (``forcing update|backfill``,
``run daily|historical|forecast``, ``smb``, ``figures``, ``restart``) are
added together with the pipeline steps.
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

    models = sub.add_parser("models", help="mass balance models")
    models_sub = models.add_subparsers(dest="subcommand", required=True)
    models_sub.add_parser("list", help="list known models and their status")

    return parser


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


_COMMANDS = {
    ("config", "validate"): _cmd_config_validate,
    ("config", "show"): _cmd_config_show,
    ("config", "paths"): _cmd_config_paths,
    ("status", None): _cmd_status,
    ("cron", "render"): _cmd_cron_render,
    ("forcing", "list"): _cmd_forcing_list,
    ("models", "list"): _cmd_models_list,
}


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point; returns the process exit code."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    handler = _COMMANDS[(args.command, getattr(args, "subcommand", None))]
    try:
        return handler(args)
    except MBLMError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
