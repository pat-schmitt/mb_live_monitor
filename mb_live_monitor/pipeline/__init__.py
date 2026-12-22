"""The daily cycle: forcing update and backfill, model runs, imports.

* ``context.py``: configuration, paths and plugin instances of one glacier;
* ``forcing.py``: ``update_forcing`` (live) and ``backfill`` (gaps);
* ``runs.py``: ``run_historical``, ``run_forecast``, ``import_results``,
  each writing the smb files of its run;
* ``daily.py``: ``run_daily``, all runs of a glacier in one go;
* ``schedule.py``: crontab lines from the per-source schedules.

Figures and publishing follow in the visualization steps.
"""
