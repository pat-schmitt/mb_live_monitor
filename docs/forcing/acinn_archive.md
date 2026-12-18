# Forcing source `acinn_archive`: COSMO-1 / ICON-CH1 GRIB archive at ACINN

> Placeholder; the extraction script
> `mb_live_monitor/forcing/acinn_archive/build_dataset_from_acinn_server.py`
> is the original standalone version and is reviewed and turned into a
> `ForcingSource` in its own PR.

| | |
|---|---|
| Purpose | historical hourly series for calibration, and backfill when the live source missed data |
| Data | archived forecast GRIB files of COSMO-1 (until the switch to ICON) and ICON-CH1, on the ACINN server |
| Point extraction | nearest grid cell; needs the surface height of the cell for pressure reduction (COSMO-1 grid file is not available online any more, see the PR) |
| Role in `glacier.yml` | `backfill`, with `backfill_interval_days` |
| Install | `mamba env update -n mb_live_monitor -f environment/forcing-acinn_archive.yml` |

Open points for the review PR: time range selection (currently via file
name patterns), the COSMO to ICON transition, quality control thresholds,
and removal of hard-coded paths.
