"""The daily cycle: forcing update, model runs, mass balance, figures.

``schedule.py`` turns the per-source schedules of the glacier
configurations into crontab lines. The step implementations
(``update_forcing``, ``run_historical``, ``run_forecast``, ``compute_smb``,
``make_figures``, ``daily``, ``backfill``) follow in the next PR.
"""
