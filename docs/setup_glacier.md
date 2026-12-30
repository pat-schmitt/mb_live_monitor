# Setting up a glacier

> Work in progress: the forcing sources and the model adapters are still
> to come; the setup, the pipeline and the figures work with the dummies.

## 1. Write `glacier.yml`

Start from `examples/glaciers/hintereisferner.yml`. Fields:

| Field | Meaning |
|---|---|
| `id` | directory-safe identifier, the RGI 6 id (used by the website) |
| `rgi7_id` | optional RGI 7 id, written into the smb files (imported output and newer models use it) |
| `name`, `lat`, `lon` | metadata and the point for which forcing is extracted |
| `elevation_bands` | where the glacier geometry comes from (see below); `band_height` in m (default 30, OGGM's bin size) |
| `forcing.<source>` | `schedule` (UTC times of updates), `forecast_at` (UTC time of the daily forecast fetch), `role` (`live` or `backfill`), `backfill_interval_days`, `start` (first day the historical file should cover; the backfill fills from here, the first model state is taken here), source `options`. The key is the source's plugin name. |
| `runs` | list of runs; `{model, forcing}` for a computed run (every combination gets its own directory), plus `kind: imported` and `source: {importer, url or path, options}` for output fetched from elsewhere (model and forcing are then labels); optional `options` for the model and `python` (absolute path of another environment's interpreter in which this run's steps are executed; see `operations.md`) |
| `retention` | how many model states and forecast files to keep |
| `figures` | `hydro_year_start_month` (default 10), `recent_days` (default 90), `plotlyjs` (`cdn` or `inline`); see `visualization.md` |
| `output_dir` | where the figures are published (copied atomically after every daily run), e.g. a web folder; unset: they stay in `<data_dir>/<id>/figures` |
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

| `source` | Input |
|---|---|
| `oggm_cluster` (default) | the glacier's preprocessed OGGM directory, fetched from the OGGM data server by RGI id (`glacier/sources.py`) into `static/oggm/`, or an OGGM directory already on disk (`path`); bands binned here from `gridded_data.nc` (`topo_smoothed`, `glacier_mask`) with `band_height` |
| `oggm` | the same directory, but OGGM's own `elevation_band_flowline.csv` as is (its bin size wins over `band_height`) |
| `file` | a ready bands file (`path`): netCDF written by `ElevationBands.save` or an OGGM `elevation_band_flowline.csv` |

The fetch needs no OGGM installation. The directories are published in
bundles per RGI region; the glacier's bundle (a few hundred MB for the
1000-glacier bundles) is downloaded once, the glacier's own archive (half
a MB) extracted and the bundle deleted. `url` (default: OGGM's current
default set, RGI 6), `border` (80) and `level` (3) select the set; `rgi_id`
overrides the glacier `id` for the lookup, e.g. for a glacier whose `id`
is not an RGI id. The directory also holds the DEM, the outline, the
flowlines and OGGM's per-glacier parameters (`settings.yml`; older
preprocessed sets still carry the mass balance calibration as
`mb_calib.json`, which OGGM reads as a fallback), which the OGGM adapter
will reuse.

An own DEM (GeoTIFF) and outline (shapefile or GeoJSON) will be supported
as `source: local`, rasterised to the same binning; until then convert
them to a bands file.

## 2. Create the directory

```bash
mblm setup my_glacier.yml --data-dir /path/to/data [--bands bands.nc|elevation_band_flowline.csv]
```

creates the tree, copies the configuration to `<data_dir>/<id>/glacier.yml`
(the previous copy is kept as `glacier_old.yml` when it changed), fetches
the OGGM directory if the source asks for one and stores the elevation
bands as `static/elevation_bands.nc` (previous version kept as
`elevation_bands_old.nc`). `--bands FILE` overrides the configured source
with a bands file. Existing bands are kept unless `--force` (recomputes
from the data on disk) or `--refetch` (downloads the OGGM directory
again). The command is safe to repeat.

## 3. Initial forcing

For a source with an archive, set `forcing.<source>.start` to the first
day the run should cover and build `historical_climate.nc` with `mblm
forcing backfill my_glacier.yml <source> --force`; then let the live
updates take over. For a live-only source (`icon_ogd`: the provider keeps
a day of data) leave `start` unset: the file and the runs driven by it
begin with the first live update, a `start` before that would leave the
runs waiting for days no one can deliver.

## 4. Calibrate and create the first state

Per run, following `docs/models/<model>.md`. Without a stored state the
first `mblm run daily` calls the model's `initial_state` at the first step
boundary the forcing covers from `start` on.

## 5. Schedule

`mblm cron render my_glacier.yml --data-dir /path/to/data` prints the
crontab lines derived from the schedules in the configuration; set up the
environment file of the cron wrapper first (see `operations.md`). After
the first `mblm run daily` the figures are in `<data_dir>/<id>/figures/`
and, with `output_dir` set, published (see `visualization.md`).
