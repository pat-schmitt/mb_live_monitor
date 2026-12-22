# Forcing source `icon_ogd`: ICON-CH1 via MeteoSwiss Open Government Data

> Placeholder; filled in by the ICON integration PR.

| | |
|---|---|
| Product | ICON-CH1 deterministic (control) forecast, 1 km, hourly |
| Runs | 00, 06, 12, 18 UTC (every 3 h for the short range), available about 1.5-2 h after run time |
| Default schedule | 03:00, 09:00, 15:00, 21:00 UTC; forecast (+5 days) once a day |
| Point extraction | nearest grid cell; cell latitude, longitude and surface height from the OGD horizontal-constants file (no static grid file in this repository) |
| Variables (first set) | `tas` (T_2M, K), `pr` (TOT_PREC de-accumulated to kg m-2 per hour, labelled at interval start) |
| Install | `mamba env update -n mb_live_monitor -f environment/forcing-icon_ogd.yml` |

Gap handling: a missed update is filled from older runs at the next
update (up to a limit, default 48 h); beyond that use an archive source.
A change of the grid or surface height at MeteoSwiss is detected and
reported instead of silently mixing data.

## Schedule: lessons from the first live experiment

A stand-alone precursor of this source has run in cron since
2026-11-03 without a missed update (checked 2026-12-22): four fetches a
day at 03, 09, 15 and 21 UTC, each taking lead hours 0-5 of the 00, 06,
12 and 18 UTC runs (ICON-CH1 is available about 1.5-2 h after its run
time). With that schedule the hourly file is a patchwork of lead hours
0-5, the data of a day is complete at 21:00 UTC, and the file lags real
time by up to 6 h.

Two options for the default schedule of this source, decided in the ICON
integration PR:

| | fetches/day | lead hours used | day complete at | lag behind real time |
|---|---|---|---|---|
| A: every 6 h at run + 3 h (as in the experiment) | 4 | 0-5 | 21:00 UTC | up to 6 h |
| B: every 3 h at run + 2:15 (02:15, 05:15, ..., 23:15 UTC) | 8 | 0-2 | 23:15 UTC | up to 3 h |

B uses shorter lead times (closer to the analysis) and halves the lag at
the cost of four more cheap fetches; in both cases a missed fetch is
repaired from older runs at the next one. The daily model run follows
the first update after midnight (the `daily_run_at` default). Whatever
the schedule, forcing for a day is only handed to a model once the day
is complete (see the gap policy in `architecture.md`).
