# Forcing source `icon_ogd`: ICON-CH1 via MeteoSwiss Open Government Data

> Placeholder; filled in by the ICON integration PR.

| | |
|---|---|
| Product | ICON-CH1 deterministic (control) forecast, 1 km, hourly |
| Runs | 00, 06, 12, 18 UTC (every 3 h for the short range), available about 1.5-2 h after run time |
| Default schedule | 03:00, 09:00, 15:00, 21:00 UTC; forecast (+5 days) once a day |
| Point extraction | nearest grid cell; cell latitude, longitude and surface height from the OGD horizontal-constants file (no static grid file in this repository) |
| Variables (first set) | `temp` (T_2M, degC), `prcp` (TOT_PREC, kg m-2 per hour, labelled at interval start) |
| Install | `mamba env update -n mb_live_monitor -f environment/forcing-icon_ogd.yml` |

Gap handling: a missed update is filled from older runs at the next
update (up to a limit, default 48 h); beyond that use an archive source.
A change of the grid or surface height at MeteoSwiss is detected and
reported instead of silently mixing data.
