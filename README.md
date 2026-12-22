# mb_live_monitor

Live daily surface mass balance monitor for single glaciers.

Every day the monitor fetches the newest numerical weather prediction data
for a glacier (currently ICON-CH1 from MeteoSwiss), runs one or more mass
balance models for the past day starting from the saved model state, adds a
forecast for the coming days, computes the specific surface mass balance and
updates the figures. Models (OGGM, COSIPY) and forcing sources are plugins
and are installed as optional extras; any model can be combined with any
forcing source.

**Status: under construction.** The repository is being restructured; the
pipeline, the forcing sources and the model adapters arrive in the
following pull requests. See `docs/architecture.md` for the target design.

## Quick start

```bash
mamba env create -f environment/base.yml
mamba activate mb_live_monitor
pip install -e . --no-deps

# optional parts, pick what you need (see docs/installation.md)
mamba env update -n mb_live_monitor -f environment/forcing-icon_ogd.yml
mamba env update -n mb_live_monitor -f environment/model-oggm.yml

mblm config validate examples/glaciers/hintereisferner.yml
mblm config paths examples/glaciers/hintereisferner.yml --data-dir /path/to/data
mblm forcing list            # which forcing sources this installation provides
mblm models list             # which models
mblm importers list          # which importers of external output
mblm cron render examples/glaciers/hintereisferner.yml --data-dir /path/to/data

# a new glacier (see docs/setup_glacier.md)
mblm setup hef.yml --data-dir /path/to/data --bands elevation_band_flowline.csv

# the steps the crontab calls (see docs/operations.md)
mblm forcing update   hef.yml icon_ogd --data-dir /path/to/data
mblm forcing backfill hef.yml acinn_archive --data-dir /path/to/data
mblm run daily        hef.yml --data-dir /path/to/data   # runs, figures, publish
mblm status           hef.yml --data-dir /path/to/data
```

## Documentation

The pages below are also published at
<https://pat-schmitt.github.io/mb_live_monitor/> (rebuilt on every push to
`main`), together with the API reference generated from the docstrings.

| Page | Content |
|---|---|
| [docs/installation.md](docs/installation.md) | mamba environment, choosing forcing sources and models, pinned versions |
| [docs/architecture.md](docs/architecture.md) | the daily cycle, runs (model x forcing), file conventions |
| [docs/data_layout.md](docs/data_layout.md) | the per-glacier runtime directory |
| [docs/setup_glacier.md](docs/setup_glacier.md) | adding a glacier |
| [docs/operations.md](docs/operations.md) | cron, schedules, logs, status, runs in other environments |
| [docs/visualization.md](docs/visualization.md) | figures, publishing, embedding on a website |
| [docs/recovery.md](docs/recovery.md) | what to do when a glacier stops updating |
| [docs/adding_a_forcing_source.md](docs/adding_a_forcing_source.md), [docs/adding_a_model.md](docs/adding_a_model.md), [docs/adding_an_importer.md](docs/adding_an_importer.md) | extending the monitor |
| [docs/forcing/](docs/forcing), [docs/models/](docs/models) | one page per source and per model |

## Development

```bash
ruff check . && ruff format --check .
pytest
python scripts/check_no_personal_data.py
```

The repository contains no model code (models are pinned dependencies), no
large data files and no personal or machine-specific data; CI enforces the
last point.

## License

BSD 3-Clause, see `LICENSE`.
