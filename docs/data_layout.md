# Runtime data layout

All data lives **outside the repository** under one data directory, given
by `--data-dir` or the environment variable `MBLM_DATA_DIR`. The layout is
produced by `mb_live_monitor/paths.py`; `mblm config paths <glacier.yml>`
prints it for a configuration.

```
<data_dir>/<glacier_id>/
├── glacier.yml                      configuration (see setup_glacier.md)
├── static/
│   ├── elevation_bands.nc           band heights and areas (OGGM binning), provenance in attrs
│   └── oggm/<rgi_id>/               preprocessed OGGM glacier directory (DEM, mask, outline, calibration)
│                                    + <rgi_id>.tar.gz as fetched; provenance.json inside (URL, date)
├── forcing/<source>/
│   ├── historical_climate.nc        hourly, best guess, extended at every update
│   ├── historical_climate_old.nc    previous version
│   ├── future_climate.nc            hourly forecast, replaced once a day
│   ├── historical_climate_daily.nc  derived, complete days only
│   ├── future_climate_daily.nc
│   ├── cache/                       source specific (grid point selection, downloads)
│   └── archive/                     dated copies of future files, last N kept
├── runs/<model>__<source>/          one directory per run (computed or imported)
│   ├── calibration/                 calibrated parameters and the data used
│   ├── state/                       state_YYYY-MM-DD.<ext>, one per model step, last N kept; .invalid marks rejected states
│   ├── workdir/                     model specific scratch (e.g. OGGM glacier directory); imported runs: cache/ of the provider's file
│   └── smb/
│       ├── historical_smb.nc        smb format (architecture.md): smb, smb_bands, components, area, time_bnds; extended every step
│       ├── historical_smb_old.nc    previous version
│       ├── future_smb.nc            replaced with every forecast run
│       └── archive/                 dated copies of future_smb.nc, last N kept
├── figures/                         <id>_cumulative.png/.html/.json, <id>_recent.*, <id>_smb.csv (visualization.md);
│                                    published to output_dir after every daily run
├── logs/
│   └── mblm.log                     rotating log of all steps (plus cron.log from the crontab lines)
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
