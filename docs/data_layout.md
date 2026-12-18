# Runtime data layout

All data lives **outside the repository** under one data directory, given
by `--data-dir` or the environment variable `MBLM_DATA_DIR`. The layout is
produced by `mb_live_monitor/paths.py`; `mblm config paths <glacier.yml>`
prints it for a configuration.

```
<data_dir>/<glacier_id>/
├── glacier.yml                      configuration (see setup_glacier.md)
├── static/                          outline, DEM, elevation bands (fetched, cached, provenance in attrs)
├── forcing/<source>/
│   ├── historical_climate.nc        hourly, best guess, extended at every update
│   ├── historical_climate_old.nc    previous version
│   ├── future_climate.nc            hourly forecast, replaced once a day
│   ├── historical_climate_daily.nc  derived, complete days only
│   ├── future_climate_daily.nc
│   └── archive/                     dated copies of future files, last N kept
├── runs/<model>__<source>/          one directory per (model, forcing) combination
│   ├── calibration/                 calibrated parameters and the data used
│   ├── state/                       state_YYYY-MM-DD.<ext>, last N kept; .invalid marks rejected states
│   ├── workdir/                     model specific scratch (e.g. OGGM glacier directory)
│   └── smb/
│       ├── historical_smb.nc        per band and specific, extended daily
│       ├── future_smb.nc            replaced daily
│       └── archive/
├── figures/                         default output folder (override with output_dir)
├── logs/
└── status.json                      health of every step; `mblm status`
```

Rules:

* Every component of a path (glacier id, source name, model name) must be
  a plain directory name; `paths.py` rejects anything else, so a bad
  configuration can never write outside the glacier directory.
* Two runs never share a directory, so models and forcings can be mixed
  freely.
* Nothing in this tree is needed to rebuild the monitor: it can be
  recreated from `glacier.yml`, the external data sources and the
  calibration inputs.
