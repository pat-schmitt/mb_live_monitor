# Setting up a glacier

> Work in progress: `mblm setup` and the model adapters are still to come;
> the pipeline steps of 3 to 5 exist.

## 1. Write `glacier.yml`

Start from `examples/glaciers/hintereisferner.yml`. Fields:

| Field | Meaning |
|---|---|
| `id` | directory-safe identifier, the RGI 6 id (used by the website) |
| `rgi7_id` | optional RGI 7 id, written into the smb files (imported output and newer models use it) |
| `name`, `lat`, `lon` | metadata and the point for which forcing is extracted |
| `elevation_bands` | where the glacier geometry comes from (see below); `band_height` in m (default 30, OGGM's bin size) |
| `forcing.<source>` | `schedule` (UTC times of updates), `forecast_at` (UTC time of the daily forecast fetch), `role` (`live` or `backfill`), `backfill_interval_days`, `start` (first day the historical file should cover; the backfill fills from here, the first model state is taken here), source `options`. The key is the source's plugin name. |
| `runs` | list of runs; `{model, forcing}` for a computed run (every combination gets its own directory), plus `kind: imported` and `source: {importer, url or path, options}` for output fetched from elsewhere (model and forcing are then labels); optional `options` for the model and `python` (interpreter of another environment for this run; accepted now, honoured by `run daily` once the per-run subprocess exists) |
| `retention` | how many model states and forecast files to keep |
| `output_dir` | where figures go (default `<data_dir>/<id>/figures`) |
| `healthcheck_url` | optional ping URL; keep it in an environment variable |
| `daily_run_at` | optional UTC time of the daily model run (default: 30 min after the earliest update of a live source, 04:00 without one) |

A computed run needs its forcing source under `forcing`, and at least one
source must have `role: live`; a glacier with imported runs only needs no
forcing at all. `mblm forcing list`, `mblm models list` and
`mblm importers list` show which names are available in the installation.

`${VAR}` and `${VAR:-default}` are expanded from the environment, so the
file can be shared without machine-specific values.

Validate with

```bash
mblm config validate my_glacier.yml
mblm config paths my_glacier.yml --data-dir /path/to/data
```

### Outline, DEM and elevation bands

The monitor needs the glacier's elevation bands (band height and area,
`static/elevation_bands.nc`). They are computed with OGGM's binning
(`glacier/elevation_bands.py`), so that bands derived from an OGGM glacier
directory are identical to OGGM's own. `elevation_bands.source` selects
where the geometry comes from:

| `source` | Input | Status |
|---|---|---|
| `oggm` | an OGGM glacier directory (preprocessed directories by RGI id, or a local one): `topo_smoothed` and `glacier_mask` from `gridded_data.nc`, or its `elevation_band_flowline.csv` directly | band computation and table reader exist; the fetch by RGI id comes with `glacier/sources.py` |
| `oggm_cluster` | outline (RGI) and DEM fetched from the OGGM data server, rasterised here | planned (`glacier/sources.py`; needs the `geo` extra for rasterising) |
| `file` | a ready bands file (`path`): netCDF written by `ElevationBands.save` or an OGGM `elevation_band_flowline.csv` | reader exists |

An own DEM (GeoTIFF) and outline (shapefile or GeoJSON) will be supported
as `source: local` with `dem` and `outline` paths, rasterised the same
way as `oggm_cluster`; until then convert them to a bands file.

## 2. Create the directory

`mblm setup my_glacier.yml` (coming with the visualization) creates
the tree, copies the configuration to `<data_dir>/<id>/glacier.yml`,
fetches the static data and computes the elevation bands. Until then any
pipeline command creates the tree, and the bands must be stored as
`<data_dir>/<id>/static/elevation_bands.nc` (`ElevationBands.save`).

## 3. Initial forcing

Set `forcing.<source>.start` to the first day the run should cover and
build `historical_climate.nc` with `mblm forcing backfill my_glacier.yml
<source> --force` (from the source's own archive, or a separate archive
source for runs driven by it); then let the live updates take over.

## 4. Calibrate and create the first state

Per run, following `docs/models/<model>.md`. Without a stored state the
first `mblm run daily` calls the model's `initial_state` at the first step
boundary the forcing covers from `start` on.

## 5. Schedule

`mblm cron render my_glacier.yml --data-dir /path/to/data` prints the
crontab lines derived from the schedules in the configuration; set up the
environment file of the cron wrapper first (see `operations.md`).
