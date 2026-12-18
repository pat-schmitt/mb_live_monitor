# Operations

> Work in progress: the `mblm forcing`, `mblm run` and `mblm cron` commands
> arrive with the pipeline PR. The conventions below already apply.

## Schedules

* Everything runs in **UTC**. Put `CRON_TZ=UTC` at the top of the crontab.
* Each forcing source has its own `schedule` in `glacier.yml`, chosen from
  the product's update cycle (for ICON-CH1: runs at 00/06/12/18 UTC,
  available about 1.5-2 h later, so updates at 03/09/15/21 UTC).
* The daily model run follows the first forcing update of the day.
* `mblm cron render` turns the schedules of all configured glaciers into
  crontab lines, so the crontab never has to be edited by hand.

## Cron pitfalls (seen in practice)

* cron has a minimal environment: use the **absolute path of the Python
  interpreter** of the environment, never `conda activate` or `mamba`
  inside the cron line.
* Use absolute paths everywhere; do not rely on the working directory.
* Redirect stdout and stderr to a log file (`>> file.log 2>&1`); the
  monitor additionally writes rotating logs into `<glacier>/logs/`.
* Overlapping runs: the wrapper script takes a lock file per glacier so a
  slow run is not started twice.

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
