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
| forcing source | a provider of meteorological input (`icon_ogd`, `era5`, or one from another distribution plugged in through an entry point), configured per glacier with its own UTC schedule |
| model | a mass balance model adapter (`oggm`, `cosipy`), installed as a pinned dependency |
| importer | a reader of finished output produced elsewhere (`netcdf`), for runs that are only visualized here |
| run | one (model, forcing) combination for one glacier, key `<model>__<forcing>`; `kind: computed` (model runs here) or `kind: imported` (output fetched by an importer, model and forcing are labels) |
| state | whatever a model needs to continue the next step; stored per run and date |
| historical / future | data up to now (extended every update) / forecast (replaced every day) |

## The daily cycle

| Step | When (UTC, from `glacier.yml`) | Reads | Writes |
|---|---|---|---|
| 1 `forcing update <source>` | per source schedule (default of the source, e.g. eight times a day for `icon_ogd`) | source API | `forcing/<source>/historical_climate.nc` (extended, newest wins), `future_climate.nc` (in the `forecast_at` slot), daily aggregates |
| 1b `forcing backfill <source>` | per backfill schedule, when `backfill_interval_days` passed | source archive | the missing days of `historical_climate.nc` |
| 2 `run historical <run>` | in `run daily`, 30 min after the first live update | newest valid state, complete historical forcing | one state per model step, `runs/<run>/smb/historical_smb.nc` (extended) |
| 3 `run forecast <run>` | after 2 | newest state, historical + future forcing | `runs/<run>/smb/future_smb.nc` (replaced, previous archived) |
| 3b `run import <run>` | in `run daily`, imported runs only | the provider's output | both smb files of the run (past intervals historical, later ones future) |
| 4 `figures` | after 3 | smb files of all runs | `figures/`: PNG (matplotlib), standalone HTML and figure JSON (Plotly), CSV (`visualization.md`) |
| 5 `publish` | after 4 | `figures/` | atomic copies in `output_dir` (the web folder), previous version kept |

`mblm run daily` runs 2 to 5 for every run of a glacier (`pipeline/`),
the forcing steps run at their own times. Every step records its outcome
in `status.json` (`monitoring/status.py`) under `forcing:<source>`,
`forcing:<source>:forecast`, `forcing:<source>:backfill`,
`run:<key>:historical`, `run:<key>:forecast`,
`run:<key>:import`, `figures` or `publish` with one of the states `ok`,
`failed`, `waiting` (nothing to do yet: forcing incomplete, no new step;
not an error), `stale`. A run with its own `python` interpreter has its
steps executed in a subprocess of that interpreter (`pipeline/daily.py`);
the outcome is read back from `status.json`.

**Model steps.** A model declares its `time_step` (`1D` for daily models,
`MS` for monthly ones such as PyGEM, `YS` for annual) besides the
`forcing_step` it consumes (`1h` or `1D`). The historical run advances one
step at a time from the newest state, only for steps whose forcing is
complete without a gap, and saves the state at the end of every step, so
an interrupted run resumes at the last saved step and a daily model that
stood still for a week catches up in seven steps. The forecast run covers
the complete steps the forecast allows (a monthly model gets no forecast
from a five-day forecast). The first state of a run comes from
`initial_state` at the first step boundary covered by the forcing
(`forcing.<source>.start` if set).

## Failure handling

* A failing step leaves the files it would have written untouched (all
  writes are atomic: temp file + rename; see `io/atomic.py`).
* Forcing gaps are closed by `forcing backfill` from the source's archive;
  until then the models wait at the gap (gap policy below).
* A model state that fails the plausibility checks is not saved; the run
  is repeated from the newest valid retained state once data is complete.
  The last `retention.states` states are kept (`state/store.py`);
  `mblm run historical --from-date` reruns from an older one.
* Steps of different runs are independent; one failing run does not block
  the others. Errors of the package's own classes are recorded as `failed`
  and the next run continues; anything else is a bug and propagates.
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
* **The smb format** (`smb.py`) is the common output of every run,
  computed or imported, and the only thing figures read. It follows the
  **GlacierMIP4** protocol: `time` at interval start plus `time_bnds`
  (start and end, so daily, monthly and annual runs share one format),
  `smb` (glacier-wide specific balance, kg m-2 per interval, positive =
  gain), `smb_bands` per elevation band for static-geometry runs,
  components with GlacierMIP4 names and all positive (`acc`, `melt`,
  `refreeze`, `runoff_glac`, `precip`; `temp` in K; `snowline`, `ELA`,
  `AAR`), each also per band as `<name>_bands` where the model provides
  it, `area` (m2) per interval and `mass` (kg) for dynamic runs, CF
  `cell_methods`. Values are per unit area where GlacierMIP4 reports
  glacier totals; multiply by `area`. `smb.validate_smb` checks every
  dataset before it is written, including imported ones.
* Geometry: a model either returns mass balance per static elevation band
  (the monitor weights it with the band areas) or, for a dynamic model,
  glacier-wide mass change and area directly from its own evolving
  geometry (no weighting in the monitor; `RunResult.mass`/`area`). The
  adapter is the layer that reads and converts the model's native output;
  the monitor only specifies the result format. No dynamic adapter exists
  yet.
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
  forcing. An hour whose value of a variable is missing (a gap the source
  flagged as not fillable) is a hole like a missing time step. For a
  source with role `backfill`, whose file no live update extends, the
  days up to yesterday count as missing too, so its file grows with the
  archive. The daily files contain complete days only.
  `ForcingFiles.load` refuses a window with missing time steps or missing
  values when it is loaded for a model (holes elsewhere in the file do
  not matter), `io/timeseries.coverage` reports gaps.
* **Outage of a live source.** The live update asks the source from the
  first hour of the last `refetch_hours` (a source attribute, default
  48 h) that is missing or holds a substitute (flag `2`), so a missed
  update is repaired by the next one. When the fetch fails, the hours
  up to now are taken from the stored forecasts (`future_climate.nc`
  and its archived copies, the newest forecast covering an hour wins;
  `ForcingFiles.fill_from_forecasts`) and flagged `2`; the update is
  then `waiting` with a message (visible in `mblm status`, the last
  success stays the last real fetch), the models keep running on
  forecast values, and the next successful fetch replaces the flagged
  hours (`ForcingFiles.refetch_from`). When no forecast reaches the
  current hour the update is `failed` and the hours stay missing for
  the moment. A source with an archive gets them from its backfill; for
  a source without one, the live update closes gaps older than
  `refetch_hours` (which the provider cannot serve any more) by
  interpolation or diurnal template (`ForcingFiles.fill_old_gaps`,
  `forcing/fill.py`, flags `1`/`3`), so that a hole does not stop the
  models for good. The forecast has its own status key
  `forcing:<source>:forecast`; a failed forecast fetch makes the update
  `failed` too, and the forecast is fetched again at every update while
  the stored one is missing or older than a day
  (`ForcingFiles.forecast_stale`), not only in the `forecast_at` slot.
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

Three plugin kinds, each a class registered under a name
(`forcing/registry.py`, `models/registry.py`, `importers/registry.py`,
shared logic in `registry.py`): forcing sources, models and importers.
Built-in plugins are imported lazily on first use, so the package imports
without any optional dependency; a missing extra is reported with an
installation hint, a planned but unimplemented name with a clear message.
`tests/dummies.py` contains a synthetic source, a daily and a monthly
degree-day model and an importer used to test the pipeline end to end
offline.

**Imported runs** (`kind: imported`, `source: {importer, url|path,
options}`) exist for output that another group produces with a model we do
not run here (GloGEM, IGM, ...). The importer fetches the provider's file,
converts it to the smb format and the pipeline stores it like any other
run; no forcing is needed, so a glacier may consist of imported runs only.
The generic `netcdf` importer handles files that already are (or can be
renamed to) the smb format; a provider with another layout gets its own
importer (`docs/adding_an_importer.md`).

## Package map

```
mb_live_monitor/
  config.py        glacier.yml schema (pydantic)
  paths.py         runtime directory layout
  optional.py      descriptive errors for missing optional dependencies
  registry.py      plugin registry (lazy import of built-ins)
  io/              atomic writes, netCDF merge/append, backups, time series
                   and step arithmetic (floor/ceil to a model step)
  forcing/         base class, canonical variables, per-source files,
                   registry, sources (one sub-package each)
  models/          base class (RunResult), registry, adapters (one sub-package each)
  importers/       base class, registry, the generic netcdf importer
  glacier/         elevation bands (OGGM binning), fetch of OGGM's
                   preprocessed glacier directories
  smb.py           the smb format: build, validate, read and extend the files
  state/           retained states, plausibility checks
  pipeline/        context (config -> plugins), forcing update and backfill,
                   historical/forecast/import runs, figures and publish,
                   daily orchestrator (incl. runs in another interpreter),
                   setup of a glacier, crontab
  monitoring/      status.json, logging, health checks
  visualization/   plot table from the smb files, matplotlib PNGs, Plotly
                   HTML/JSON/CSV
  cli.py           the `mblm` command
scripts/cron/      cron wrapper and environment file template
```

The forcing sources and the model adapters follow in their own PRs.
