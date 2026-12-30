# Test fixtures

Small real-data samples (a few kB each) for offline tests. They are the
only `.nc` files allowed in the repository (see `.gitignore`).

| File | Content | Made |
|---|---|---|
| `icon_ch1_hourly_sample.nc` | 108 hours (2026-12-09 00:00 to 2026-12-13 11:00 UTC, a snowy spell) of ICON-CH1 (MeteoSwiss OGD, control run) for the grid cell nearest to Hintereisferner, lead hours 0-5 of the 6-hourly runs; stored under the raw names `temp` (degC) and `prcp` (kg m-2 per hour, labelled at interval start) to exercise the standardisation | 2026-12-22 |
| `hef_oggm_grid.nc` | `topo_smoothed` and `glacier_mask` of the OGGM preprocessed directory of Hintereisferner (RGI60-11.00897, level 3, border 80, 50 m grid), cropped to the glacier plus one pixel | 2026-12-22, OGGM at the pinned commit |
| `hef_oggm_elevation_bands.csv` | OGGM's `elevation_band_flowline.csv` for the same directory (`bin_elevation`, `mean_elevation`, `area`), bottom to top, bin size 30 m | 2026-12-22, recomputed with `oggm.core.centerlines.elevation_band_flowline` |
| `icon_ogd/*.grib2.head` | the first 1024 bytes (sections 0 to 5, the start of the data) of real ICON-CH1 files of MeteoSwiss OGD, run 2026-12-29 18:00 UTC: `T_2M` lead 0, `TOT_PREC` lead 3, `ASOD_S` lead 3 (a constant field, 0 bits per value, 199 bytes in all), `CLCT` lead 1, `W_SNOW` lead 2, and the first message of the horizontal constants file | 2026-12-29 with `curl -r 0-1023`; the header values were checked against ecCodes |

Used by `test_forcing_files.py` (standardisation and daily aggregation of
real data), `test_glacier_bands.py` (our elevation bands versus OGGM's)
and `test_icon_ogd.py` (the GRIB2 header parser against real headers).
The network tests in `test_glacier_bands.py` and `test_icon_ogd.py`
repeat the comparisons with fresh downloads.
