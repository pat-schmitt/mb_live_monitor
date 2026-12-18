"""Generic, model-agnostic file handling.

* :mod:`.atomic` – write files so that a crash never leaves a half-written
  file behind
* :mod:`.netcdf` – open with validation, merge time series, append to a file
* :mod:`.backups` – ``_old`` copies, dated archives, pruning
* :mod:`.timeseries` – hourly to daily aggregation, gaps, coverage
"""
