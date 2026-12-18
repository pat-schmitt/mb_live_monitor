# Setting up a glacier

> Work in progress: steps 3 to 5 need the pipeline and model PRs.

## 1. Write `glacier.yml`

Start from `examples/glaciers/hintereisferner.yml`. Fields:

| Field | Meaning |
|---|---|
| `id` | directory-safe identifier, e.g. the RGI id |
| `name`, `lat`, `lon` | metadata and the point for which forcing is extracted |
| `elevation_bands` | `source: oggm_cluster` (own bands from outline + DEM fetched from the OGGM data server), `oggm` (bands from an OGGM glacier directory, needs the `oggm` option) or `file`; `band_height` in m |
| `forcing.<source>` | `schedule` (UTC times of updates), `forecast_at` (UTC time of the daily forecast fetch), `role` (`live` or `backfill`), `backfill_interval_days`, source `options` |
| `runs` | list of `{model, forcing}` combinations to run; every combination gets its own directory |
| `retention` | how many model states and forecast files to keep |
| `output_dir` | where figures go (default `<data_dir>/<id>/figures`) |
| `healthcheck_url` | optional ping URL; keep it in an environment variable |

`${VAR}` and `${VAR:-default}` are expanded from the environment, so the
file can be shared without machine-specific values.

Validate with

```bash
mblm config validate my_glacier.yml
mblm config paths my_glacier.yml --data-dir /path/to/data
```

## 2. Create the directory

`mblm setup my_glacier.yml` (coming with the pipeline PR) creates the tree,
copies the configuration to `<data_dir>/<id>/glacier.yml`, fetches the
static data and computes the elevation bands.

## 3. Initial forcing

Build `historical_climate.nc` for the calibration period from an archive
source (`mblm forcing backfill`), then let the live source take over.

## 4. Calibrate and create the first state

Per run, following `docs/models/<model>.md`.

## 5. Schedule

`mblm cron render my_glacier.yml` prints the crontab lines derived from the
schedules in the configuration; see `operations.md`.
