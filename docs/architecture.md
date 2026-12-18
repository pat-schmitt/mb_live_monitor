# Architecture

## Goals

1. One glacier = one runtime directory with one `glacier.yml`; adding a
   glacier needs no code change.
2. Forcing sources and models are plugins. Any model runs with any forcing;
   a glacier can run several (model, forcing) combinations side by side.
3. The daily cycle consists of **idempotent** steps: running a step again
   for the same day gives the same files, no duplicates. Any step can be
   rerun after a failure.
4. Recovery is built in: retained model states, retained forecasts,
   backfill from an archive source, and one documented procedure per
   failure class (`recovery.md`).
5. Everything is testable offline; network access only in tests marked
   `network`.
6. The repository holds no model code, no large data and no personal or
   machine-specific values.

## Vocabulary

| Term | Meaning |
|---|---|
| forcing source | a provider of meteorological input (`icon_ogd`, `acinn_archive`, `era5`), configured per glacier with its own UTC schedule |
| model | a mass balance model adapter (`oggm`, `cosipy`), installed as a pinned dependency |
| run | one (model, forcing) combination for one glacier, key `<model>__<forcing>` |
| state | whatever a model needs to continue the next day; stored per run and date |
| historical / future | data up to now (extended every update) / forecast (replaced every day) |

## The daily cycle

| Step | When (UTC, from `glacier.yml`) | Reads | Writes |
|---|---|---|---|
| 1 `update_forcing <source>` | per source schedule, e.g. 03/09/15/21 | source API or archive | `forcing/<source>/historical_climate.nc`, `future_climate.nc` (at `forecast_at`), daily aggregates |
| 2 `run_historical <run>` | after the first forcing update of the day | state of day t-1, historical forcing | state of day t (after plausibility check) |
| 3 `run_forecast <run>` | after 2 | state of day t, future forcing | nothing persistent |
| 4 `compute_smb <run>` | after 2 and 3 | model output per elevation band | `runs/<run>/smb/historical_smb.nc` (extended), `future_smb.nc` (replaced) |
| 5 `make_figures` | after 4 | smb files of all runs | figures in the configured output folder |

Every step records its outcome in `status.json` (`monitoring/status.py`)
under a key such as `forcing:icon_ogd` or `run:oggm__icon_ogd:historical`
with one of the states `ok`, `failed`, `waiting`, `stale`.

## Failure handling

* A failing step leaves the files it would have written untouched (all
  writes are atomic: temp file + rename; see `io/atomic.py`).
* Forcing gaps up to a source-specific limit are filled from older runs at
  the next update; longer gaps by `backfill` from an archive source.
* A model state that fails the plausibility checks is not saved; the run
  is repeated from the newest valid retained state once data is complete.
  The last `retention.states` states are kept (`state/store.py`).
* Steps of different runs are independent; one failing run does not block
  the others.
* The last good values stay published until a step succeeds again.

## File conventions

* Time: UTC, naive timestamps. Accumulated or averaged quantities are
  labelled at the **start** of their interval (the hourly value at 00:00
  covers 00:00-01:00; the daily value at a date covers that day).
* Canonical forcing files are **hourly**; daily files are derived
  (`io/timeseries.to_daily`, complete days only).
* Canonical variable names and units: `temp` (degC), `prcp` (kg m-2 per
  time step); more are defined in `forcing/variables.py`.
* Time series files are extended with `io/netcdf.append_timeseries`: the
  newest data wins on overlap, the previous version is kept as `_old`,
  nothing is written when nothing changed.
* Files being built may have gaps (until a backfill ran); data handed to a
  model may not. `io/netcdf.open_checked(..., allow_gaps=False)` enforces
  completeness, `io/timeseries.coverage` reports gaps.
* Dated backups live in `archive/` directories and are pruned to the last
  N (`io/backups.py`).

## Package map

```
mb_live_monitor/
  config.py        glacier.yml schema (pydantic)
  paths.py         runtime directory layout
  optional.py      descriptive errors for missing optional dependencies
  io/              atomic writes, netCDF merge/append, backups, time series
  forcing/         sources (one sub-package each) + shared file logic
  models/          model adapters (one sub-package each)
  glacier/         elevation bands and static data
  state/           retained states, plausibility checks
  pipeline/        the steps above and their orchestration
  monitoring/      status.json, logging, health checks
  visualization/   figures
  cli.py           the `mblm` command
```

Not everything above exists yet; the restructure PR adds the foundations,
the following PRs the sources, models and pipeline.
