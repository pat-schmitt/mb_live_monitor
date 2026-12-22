# Operations

> Work in progress: the `mblm forcing update|backfill` and `mblm run`
> commands arrive with the pipeline steps; `mblm cron render` already
> produces the crontab lines that call them.

## Schedules

* Everything runs in **UTC**. The generated crontab starts with
  `CRON_TZ=UTC`.
* Each forcing source has its own `schedule` in `glacier.yml`, chosen from
  the product's update cycle (for ICON-CH1: runs at 00/06/12/18 UTC,
  available about 1.5-2 h later, so updates at 03/09/15/21 UTC).
* The daily model run (`run daily`) starts 30 minutes after the earliest
  update of a live source, or at `daily_run_at` if that is set.
* Backfill sources get one line per scheduled time; the step itself decides
  whether a backfill is due (`backfill_interval_days`).

## The cron wrapper

All crontab lines call `scripts/cron/mblm_run.sh <lock name> <mblm args>`:

1. It reads `MBLM_PYTHON` (absolute path of the interpreter) and
   `MBLM_DATA_DIR` from an environment file, by default
   `~/.config/mblm/env` (override with `MBLM_ENV_FILE`). Copy
   `scripts/cron/env.example` there and adapt it; this keeps interpreter
   and data paths out of the crontab and out of the repository. Values
   referenced as `${VAR}` in `glacier.yml` (output folder, health check
   URL) go into the same file.
2. It takes a lock per glacier (`<data dir>/.locks/<id>.lock`); a run that
   finds the lock taken logs a line and exits 0, so a slow run is never
   started twice.
3. It runs `python -m mb_live_monitor.cli` with the remaining arguments.

Generate the crontab lines with

```bash
mblm cron render /path/to/hef.yml /path/to/other.yml --data-dir /path/to/data
```

(`--wrapper` points to `mblm_run.sh` if the package is not run from a
checkout) and paste the output into `crontab -e`. The output is a block
to add to the crontab, not a replacement for it: keep unrelated entries,
and keep `CRON_TZ=UTC` above the mb_live_monitor lines (it applies to
everything below it, so put entries that need local time above it).
Regenerate the block after every change of a schedule instead of editing
the lines by hand.

## Cron pitfalls (seen in practice)

* cron has a minimal environment: use the **absolute path of the Python
  interpreter** of the environment, never `conda activate` or `mamba`
  inside the cron line (the wrapper does this for you).
* Use absolute paths everywhere; do not rely on the working directory.
* Redirect stdout and stderr to a log file (`>> file.log 2>&1`, included
  in the generated lines); the monitor additionally writes rotating logs
  into `<glacier>/logs/`.
* Overlapping runs: the wrapper script takes a lock file per glacier so a
  slow run is not started twice.

## Which sources and models are available

```bash
mblm forcing list
mblm models list
```

list every known name with its status: `loaded`, `planned` (name reserved,
not implemented yet), `missing dependency` (install the extra named in the
message) or `incomplete`/`import error` (a bug in the plugin module).

## Status

`mblm status <glacier.yml>` prints `status.json`: for every step the last
attempt, the last success and the current state (`ok`, `failed`,
`waiting`, `stale`). The exit code is non-zero when any step is not `ok`,
which makes it usable from scripts. `recovery.md` lists what to do per
state.

## Health checks and alerting

Optional: when `healthcheck_url` is set, the daily run pings it on success
(and posts the error on failure). The URL is a secret and belongs into an
environment variable, never into the repository. E-mail alerting is not
decided yet.

## Logs

Console output plus a rotating file per glacier under `logs/`; timestamps
in UTC.
