# Recovery: a glacier stopped updating

Start with

```bash
mblm status <glacier.yml>
```

and look at the state of each step. Then follow the section below.
Everything the monitor writes is atomic and backed up, so no step can be
made worse by running it again. All commands take `--data-dir` unless
`MBLM_DATA_DIR` is set.

## `forcing:<source>` is `failed` or `stale`

The source could not be reached or delivered nothing new.

1. Check `<glacier>/logs/mblm.log` for the error (network, API change,
   credentials).
2. Run the update by hand: `mblm forcing update <glacier.yml> <source>`
   (add `--forecast` if the forecast of the day was missed).
3. Hours that the live source no longer offers are gaps:
   `mblm forcing backfill <glacier.yml> <source> --force` fetches them from
   the source's archive (or from a separate archive source, if that is
   what fills this file). The update reports the number of missing days
   in its details; models wait at the first gap until it is closed.
4. The previous version of the file is in `historical_climate_old.nc` if
   the new one looks wrong.

## `forcing:<source>` is `waiting`

Either the live fetch failed (the message names the error) and the hours
up to now were taken from the stored forecasts, flagged `2` in
`<variable>_filled`, or the fetch succeeded but the file still ends
before the current hour (`N step(s) behind`: the provider is late). The
models keep running on what is there. Nothing to do while the provider
is down: the next update asks again from the first substituted hour and
replaces the values once the provider is back. If the state stays
`waiting` for longer than the provider keeps its runs (a day for
ICON-CH1), the oldest substituted hours keep the forecast values for
good. The stored forecast reaches 33 h with ICON-CH1 alone and about five
days with `forecast_collection: icon-ch2` (the `model` variable of a
bridged hour names the collection that predicted it). `failed` means the
hours could not be bridged either: a hole, the
models wait at it until it is closed. A source with an archive closes it
with its backfill; a source without one (`icon_ogd`) fills a hole older
than `refetch_hours` by interpolation or diurnal template (flags `1`/`3`,
`N old hour(s) filled` in the message) at the next update, so the models
go on after a day at the latest.

## `forcing:<source>:forecast` is `failed`

The multi-day forecast could not be fetched in its slot. Every later
update tries again until one succeeds (a stored forecast older than a day
counts as missing), so a transient failure heals itself within one
update interval; `mblm forcing update <glacier.yml> <source> --forecast`
fetches it at once. The historical data is unaffected (see
`forcing:<source>`). With a `forecast_collection` the forecast fails only
when neither collection has a usable run; one of them missing gives a
shorter forecast, a warning in the log and the message "reduced
forecast: ..." on the `ok` entry (`mblm status`), not a failure.

## `forcing:<source>:backfill` is `waiting` or `failed`

`waiting`: days are still missing after the backfill, typically because
the archive does not have them yet; nothing to do, the next scheduled
backfill retries. `failed`: a request raised; the message names the first
failing range, the log has the details. `--from <date>` extends the period
to check, `--force` ignores the interval.

## `run:<run>:historical` is `waiting`

Normal between the first forcing update of a day and the complete day, or
while a gap waits for the backfill; the message says which. If it stays
`waiting` for days, look at the forcing of that run (`mblm status`,
`forcing:<source>` details: `missing_days`, `first_missing_day`).

## `run:<run>:historical` is `failed` (model error)

1. Read the traceback in the log.
2. The states at the end of every step are kept (last `retention.states`):
   `ls runs/<run>/state/`.
3. Rerun from a known good state:
   `mblm run historical <glacier.yml> --run <run> --from-date <date>`
   reruns every step since the newest valid state at or before that date
   and overwrites the smb file where it overlaps.

## State rejected (plausibility check)

The model produced a state outside the plausible ranges; the run stops
there with `failed`, the state is not saved and the step is not written
to the smb file. Inspect the forcing of that step and the calibration,
fix the cause, then run `mblm run daily` again (it resumes at the last
valid state) or `--from-date` as above.

## No state at all

After a fresh setup the first `run historical` creates the initial state
at the first complete step of the forcing (`forcing.<source>.start` if
set); nothing to do by hand unless `docs/models/<model>.md` says otherwise
(calibration, spin-up).

## `run:<run>:forecast` is `waiting` or `failed`

`waiting`: no `future_climate.nc` yet, or the forecast is shorter than one
model step. `failed`: the model raised; rerun with
`mblm run forecast <glacier.yml> --run <run>` after fixing the cause. The
last good forecast is in `runs/<run>/smb/archive/`.

## `run:<run>:import` is `failed`

The provider's file could not be fetched or converted; the message says
which. Check the `source` entry of the run (`url`/`path`, `options.rename`)
and `mblm run import <glacier.yml> --run <run>`.

## Corrupt files

* `status.json` corrupt: it is moved to `status.json.corrupt` and started
  afresh automatically.
* A netCDF file does not open: replace it by its `_old` companion or by the
  newest file in the matching `archive/`, then rerun the step.
  `mblm smb <glacier.yml>` validates the smb files of every run.

## `mblm run daily` failed but no alert arrived

The health check ping is sent by `run daily` itself. If the process
never ran (crontab broken, host down, lock held by a hanging run), no
ping is sent at all and the service alarms after its grace period: check
`cron.log` and the lock files under `<data_dir>/.locks/`. If the ping was
sent but the service shows nothing, `mblm.log` has a line "health check
... not reachable" or "answered <code>"; the URL in the environment file
may be wrong or the host may lack outbound HTTPS.
