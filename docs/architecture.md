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
* Canonical forcing variables follow the **CF conventions** for the
  attributes (`standard_name`, `units`, `cell_methods`) and the **CMIP**
  vocabulary for the short names, in SI units: `tas` (K), `pr` (kg m-2
  per time step, an amount rather than a flux), `prsn`, `hurs`, `sfcWind`,
  `ps` (Pa), `rsds`, `rlds`, `clt` (%); defined in `forcing/variables.py`.
  Model adapters convert to what their model expects (OGGM climate files:
  `temp` in degC, `prcp` in kg m-2).
* Model output and the smb files follow the **GlacierMIP4** protocol
  (short names `acc`, `melt`, `refreeze`, `runoff_glac`, `precip`, `temp`,
  `area`, `mass`, `ELA`, `AAR`, `snowline`; all components positive; CF
  `cell_methods`; time at interval start). Applied when the smb format is
  written.
* Geometry: a model either returns mass balance per static elevation band
  (the monitor weights it with the band areas) or, for a dynamic model,
  glacier-wide mass change and area directly from its own evolving
  geometry (no weighting in the monitor). The adapter is the layer that
  reads and converts the model's native output; the monitor only
  specifies the result format. The dynamic mode is planned, not built.
* Time series files are extended with `io/netcdf.append_timeseries`: the
  newest data wins on overlap, the previous version is kept as `_old`,
  nothing is written when nothing changed.
* **Gap policy.** Files being built may have gaps; data handed to a model
  may not. The live update always appends the newest data, even when
  older hours are still missing (typical case: an archive delivers a day
  only one day later, the live source already has today, so one day is
  missing in between). `ForcingFiles.gaps` / `missing_days` report the
  holes for the backfill step, which keeps trying at its schedule until
  all gaps are closed; `ForcingFiles.complete_until(start)` gives the last
  hour covered without a gap, and a model is only run up to that hour,
  never across a hole, so no figure ever shows the artefacts of incomplete
  forcing. The daily files contain complete days only.
  `io/netcdf.open_checked(..., allow_gaps=False)` enforces completeness
  when a window is loaded for a model, `io/timeseries.coverage` reports
  gaps.
* Dated backups live in `archive/` directories and are pruned to the last
  N (`io/backups.py`). Archived forecasts are stamped with the start of
  the forecast they contain.
* Elevation bands are static per glacier (`static/elevation_bands.nc`,
  `glacier/elevation_bands.py`) and binned exactly as OGGM's
  elevation-band flowlines (edges at multiples of the band height, bins
  `[lower, upper)`, empty bins dropped, band height = mean elevation of
  the band's pixels): computed from an OGGM glacier directory's
  `topo_smoothed` and `glacier_mask` they reproduce OGGM's
  `elevation_band_flowline.csv` to the pixel (checked in the tests against
  a stored OGGM table of Hintereisferner), and that table can be read
  directly (`ElevationBands.from_oggm_table`). The specific mass balance
  is the area-weighted mean of the band values (`smb.py`).

## Plugins

Forcing sources and models are classes registered under a name
(`forcing/registry.py`, `models/registry.py`, shared logic in
`registry.py`). Built-in plugins are imported lazily on first use, so the
package imports without any optional dependency; a missing extra is
reported with an installation hint, a planned but unimplemented name with
a clear message. `tests/dummies.py` contains a synthetic source and a
degree-day model used to test the pipeline end to end offline.

## Package map

```
mb_live_monitor/
  config.py        glacier.yml schema (pydantic)
  paths.py         runtime directory layout
  optional.py      descriptive errors for missing optional dependencies
  registry.py      plugin registry (lazy import of built-ins)
  io/              atomic writes, netCDF merge/append, backups, time series
  forcing/         base class, canonical variables, per-source files,
                   registry, sources (one sub-package each)
  models/          base class, registry, model adapters (one sub-package each)
  glacier/         elevation bands and static data
  smb.py           specific mass balance from per-band output
  state/           retained states, plausibility checks
  pipeline/        schedule (crontab rendering); the steps above follow
  monitoring/      status.json, logging, health checks
  visualization/   figures
  cli.py           the `mblm` command
scripts/cron/      cron wrapper and environment file template
```

Not everything above exists yet; the restructure PR adds the foundations,
the following PRs the sources, models, pipeline steps and figures.
