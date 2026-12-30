# Operations

## The commands cron calls

| Command | What it does | Status key |
|---|---|---|
| `mblm forcing update <glacier.yml> <source>` | fetch the newest data of a live source, extend `historical_climate.nc`, fetch the multi-day forecast in the `forecast_at` slot (or with `--forecast`, or when the stored forecast is older than a day), derive the daily files, report remaining gaps; when the fetch fails, bridge the hours up to now from the stored forecasts (`waiting`) | `forcing:<source>`, `forcing:<source>:forecast` |
| `mblm forcing backfill <glacier.yml> <source>` | close the gaps of `historical_climate.nc` from the source's archive, from `forcing.<source>.start` (or `--from`) on; skipped when `backfill_interval_days` has not passed (`--force` overrides) | `forcing:<source>:backfill` |
| `mblm run daily <glacier.yml>` | for every run: historical run then forecast run (computed) or import (imported), then the figures of all runs and their publication; `--run <key>` restricts the runs | `run:<key>:historical`, `run:<key>:forecast`, `run:<key>:import`, `figures`, `publish` |

All of them take `--data-dir` (default `$MBLM_DATA_DIR`) and `--log-level`,
print one line per outcome and exit non-zero only when a step `failed`.
`waiting` is a normal outcome: the forcing is not complete yet, or no new
model step is possible.

The single steps are also available for hand use: `mblm run historical`
(with `--from-date` to rerun from an older state), `mblm run forecast`,
`mblm run import`, `mblm figures` (rebuild and publish, `--no-publish` to
only rebuild), and `mblm smb <glacier.yml>` validates and summarizes the
smb files of every run. `mblm setup <glacier.yml>` prepares a new glacier
(see `setup_glacier.md`).

## A run in another environment

A model whose dependencies conflict with the rest can live in its own
environment: set `python` of that run in `glacier.yml` to the absolute
path of the interpreter (via `${VAR}` from the environment file). The
package must be installed in that environment too. `run daily` then
executes the run's steps in a subprocess with that interpreter (`mblm run
historical|forecast|import --run <key>`), which records its outcome in
`status.json` like any other step; the forcing steps, the figures and the
publication stay in the main environment. One cron entry and one lock
per glacier as before.

Plugins outside the package (a model or source from another repository)
are found through their entry points once their distribution is installed
in the environment (`mblm forcing list` shows them); code that is not
packaged is loaded through the environment variable `MBLM_PLUGINS`, a
comma-separated list of modules imported before any command runs, set in
the cron environment file. Their log messages go into the same log as
the package's own.

## Schedules

* Everything runs in **UTC**. The generated crontab starts with
  `CRON_TZ=UTC`.
* Each forcing source has its own `schedule` in `glacier.yml`, chosen from
  the product's update cycle (for ICON-CH1 via `icon_ogd`: runs every
  3 h, complete about 2 h later, so the default is eight updates a day at
  02:30, 05:30, ..., 23:30 UTC; the storage keeps a run for 24 h only, so
  frequent updates leave more chances to repair a missed one). Without a
  `schedule` the source's `default_schedule` is used.
* The forecast is fetched in the update that belongs to the `forecast_at`
  slot (the latest scheduled time at or before the invocation); without
  `forecast_at` every update fetches it.
* The daily model run (`run daily`) starts 30 minutes after the earliest
  update of a live source, or at `daily_run_at` if that is set.
* Backfill sources get one line per scheduled time; the step itself decides
  whether a backfill is due (`backfill_interval_days`, measured from the
  last success in `status.json`).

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
3. It runs `python -P -m mb_live_monitor.cli` with the remaining arguments
   (`-P` keeps cron's working directory off the module search path, so a
   checkout lying there cannot shadow the installed package).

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
  into `<glacier>/logs/mblm.log`.
* Overlapping runs: the wrapper script takes a lock file per glacier so a
  slow run is not started twice.

## Which sources, models and importers are available

```bash
mblm forcing list
mblm models list
mblm importers list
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

Optional: when `healthcheck_url` is set, `mblm run daily` signals its
outcome at the end (`monitoring/healthcheck.py`): a GET to the URL when no
step failed, a POST of the failed steps and their messages to `<url>/fail`
otherwise (the healthchecks.io convention; any service that accepts a
plain GET works for the success case). A `waiting` run step is not a
failure. The forcing steps run at their own times; their state in
`status.json` is read at the end of the daily run, and a live source
that is `failed`, or whose live update is `waiting` without a success
for more than a day (an outage bridged by the stored forecasts), is
posted as a failure too; a `waiting` backfill is normal and not posted.
The service raises the alarm when the daily ping stays away, which also
covers a crashed host or a broken crontab. A failed ping is logged and
never stops the pipeline. E-mail alerting is not decided yet.

Providing the URL in operation:

1. Create one check per glacier at the service (healthchecks.io: period
   1 day, grace long enough for a slow run, e.g. 2 h; the daily run time
   is `mblm cron render`'s `run daily` line). Each check has its own ping
   URL; the UUID in it is the secret.
2. Put the URLs into the cron environment file (`~/.config/mblm/env`,
   see `env.example`), one variable per glacier:
   `MBLM_HEALTHCHECK_URL_HEF=https://<health check service>/<uuid>`.
3. Reference the variable in that glacier's configuration:
   `healthcheck_url: ${MBLM_HEALTHCHECK_URL_HEF:-}`. The `:-` default
   keeps the configuration valid without the variable (then no ping is
   sent), e.g. for a hand run in a shell that did not source the
   environment file; without the default `mblm` refuses to start and
   names the missing variable.

The wrapper exports the file's variables before `mblm` starts, so the
substitution happens at every run. The URL never appears in the
repository, in the crontab or in the logs (they show only the host).
`glacier.yml` in the data directory is a copy made by `mblm setup` and
keeps the `${VAR}` reference, not the value. The failure endpoint
(`<url>/fail`) is the healthchecks.io convention; a service without it
still receives the success pings and alarms on their absence.

## Logs

Console output plus a rotating file per glacier under `logs/`; timestamps
in UTC.
