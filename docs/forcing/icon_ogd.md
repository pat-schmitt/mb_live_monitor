# Forcing source `icon_ogd`: ICON-CH1 via MeteoSwiss Open Government Data

| | |
|---|---|
| Product | ICON-CH1-EPS control run (deterministic member), 1 km, hourly output; the forecast optionally continued with the ICON-CH2-EPS control run (2 km, 120 h) |
| Provider | MeteoSwiss Open Government Data (OGD): STAC API `https://data.geo.admin.ch/api/stac/v1`, collection `ch.meteoschweiz.ogd-forecasting-icon-ch1` (`-icon-ch2`) |
| Runs | ICON-CH1 every 3 h (00, 03, ..., 21 UTC), 33 h horizon (the 03 UTC run is uploaded to 45 h; the source reads leads 0 to 33 of every run); ICON-CH2 every 6 h (00, 06, 12, 18 UTC), 120 h horizon. A run is uploaded field by field: ICON-CH1 from about 1:15 h after its reference time, complete after about 2 h; ICON-CH2 from about 2 h, complete after about 3 h. Every file stays on the storage for 24 h after its upload, so an old run loses its first leads first |
| Default schedule | 8 updates a day at 02:30, 05:30, ..., 23:30 UTC (run + 2:30); forecast in the `forecast_at` slot |
| Point extraction | one grid cell, read with HTTP range requests straight from the GRIB2 files (no download of whole fields); the cell is the nearest centre of the native ICON grid |
| Install | nothing beyond the base environment; `environment/forcing-icon_ogd.yml` adds ecCodes as an optional fallback decoder |
| Status | first version (December 2026) |

## What the source delivers

Every hour is taken from the **newest run that covers it**. An
instantaneous field (temperature, pressure, ...) is read at lead
`hour - run`; an accumulated or averaged field (precipitation, radiation)
needs the leads `hour - run` and `hour - run + 1` and is de-accumulated
to the hour, labelled at the interval start. A run that is still being
uploaded, or whose files already expired, is skipped for the hours it
cannot serve: the previous run fills them with a longer lead. With the
default schedule the hours of a day come from leads 0 to 2, apart from
hours repaired after a missed update, which come from older runs with
longer leads (up to 33 h for ICON-CH1, 120 h for ICON-CH2); the `lead`
variable records it per hour.

| Canonical | OGD fields | Derivation |
|---|---|---|
| `tas` (K) | `T_2M` | as is |
| `pr` (kg m-2 per hour) | `TOT_PREC` | difference of two consecutive leads (accumulated since the run start); never negative |
| `prsn` (kg m-2 per hour) | `SNOW_GSP` + `GRAU_GSP` | snow plus graupel, de-accumulated like `pr` |
| `hurs` (%) | `T_2M`, `TD_2M` | from dew point (Magnus), 0 to 100 |
| `sfcWind` (m s-1) | `U_10M`, `V_10M` | vector norm |
| `ps` (Pa) | `PS` | as is |
| `rsds` (W m-2) | `ASOD_S` | hourly mean from two averages since the run start, floored at 0 |
| `rlds` (W m-2) | `ATHD_S` | hourly mean, like `rsds` |
| `clt` (%) | `CLCT` | clipped to 0 to 100 |

The extras `snw` (`W_SNOW`, kg m-2, the model's snow water equivalent),
`lead` (hours), `model` (the collection the hour comes from: 1 ICON-CH1,
2 ICON-CH2, 0 an hour the source did not deliver) and `model_height` (the
cell's surface height, m) are added by default (`extras: false` turns
them off). An extra never
decides whether an hour is delivered: when its field is missing on the
storage the hour keeps its canonical variables and the extra is missing
with flag 4. Every canonical variable and `snw` come with a flag
`<variable>_filled`, 0 (a source value) when the source writes them;
the pipeline sets 2 when an hour is taken from a stored forecast (next
section). The same names and units as the archive-based sources, so a
monitor can switch between them.

## The forecast

The forecast (`fetch_forecast`) is the whole horizon of the newest run
whose files are complete from lead 0 on, cut to the requested horizon
(five days by default). With ICON-CH1 that is 33 h, which gives a daily
model little more than the rest of the current day. The option
`forecast_collection: icon-ch2` continues it with the ICON-CH2 control
run, whose horizon is 120 h:

* The live update and the outage repair stay on ICON-CH1; ICON-CH2 is
  read for the forecast only.
* The forecast is the ICON-CH1 run as far as it reaches, followed by the
  hours of the newest ICON-CH2 run after it (about 85 hours). Only those
  hours are read, and only they have to be complete; of several runs the
  newest that reaches the horizon wins, else the one reaching furthest.
  `model` records the collection per hour, `lead` the lead within its
  run.
* The ICON-CH2 grid is coarser (about 2 km), so its nearest cell is
  another one at another height. Its values are moved to the reference
  height of the ICON-CH1 cell with the standard gradients
  (`adjust_heights`), so the series stay comparable across the seam; a
  small jump in the other variables remains, because a 2 km cell sees
  different terrain. `forecast_cell_index` pins the ICON-CH2 cell.
  The ICON-CH2 grid and cell are cached under `cache/icon-ch2/`, checked
  and renewed like the ICON-CH1 ones.
* Without a usable ICON-CH2 run (collection unreachable, no run that
  serves the hour right after the ICON-CH1 forecast, that hour not
  readable) the forecast is the ICON-CH1 run alone, with a warning.
  Without a usable ICON-CH1 run it is the ICON-CH2 run alone (a warning
  as well). Only both missing fail the forecast; a reduced forecast is
  `ok` in the status with the message "reduced forecast: ..." and the
  reason in the file attribute `forecast_warning`.
* Each part ends at its first hour that could not be read, and the
  ICON-CH2 part has to start right after the ICON-CH1 part, so a forecast
  never has a hole (a model cannot run across one).
* The outage fallback of the pipeline (next section) takes its hours from
  the stored forecast files, so with ICON-CH2 it bridges up to five days
  instead of 33 h; the `model` of a bridged hour tells which collection
  predicted it.

The global attributes of the forecast file name both parts:
`forecast_collection`, `forecast_runs`, `forecast_grid_uuid`,
`forecast_cell_height`, and `runs` lists the run of each collection.

Timing: an ICON-CH2 run is complete about three hours after its
reference time, an ICON-CH1 run about two. A `forecast_at` of `02:30`
therefore pairs the 00 UTC ICON-CH1 run with the ICON-CH2 run of 18 UTC
the day before; `05:30` pairs the 03 UTC ICON-CH1 run with the
00 UTC ICON-CH2 run. The daily model run should follow the forecast
slot (`daily_run_at`, by default 30 min after the earliest update), so
that the published forecast is the fresh one; leave it an hour, since
the update of that slot reads the live hours and both forecast parts,
each within its own `time_budget`, and the cron jobs of a glacier do
not overlap (a daily run due while the update still runs is skipped).

## Outage handling

Three layers, from the source outwards:

1. **Retries.** Requests are retried with back-off on connection errors
   and HTTP 429, 500, 502, 503 and 504: STAC searches four times, file
   reads twice. A single file that stays unreadable only costs
   the hours that need it; the previous run takes them.
2. **Older runs.** A missed update is repaired at the next one: the
   pipeline asks the source from the first missing or substituted hour
   of the last `refetch_hours` (27 h for this source) and the older runs
   on the storage provide them with longer leads. The 24 h retention of
   the storage bounds this: after a day without a successful update the
   oldest hours are no longer available from the provider.
3. **Stored forecasts.** When the provider is down (the search or every
   read fails), the pipeline closes the hours up to now from the
   forecast files fetched earlier (`future_climate.nc` and its archived
   copies, the newest forecast covering an hour wins). Those hours are
   flagged `2` (substitute) and keep the forecast's `lead`; the update is
   recorded as `waiting` with the message `fetch failed: ...; N hour(s)
   taken from stored forecasts`, so the models keep running on forecast
   values instead of stopping while the problem stays visible in
   `mblm status`. The next update asks the provider again from the
   first flagged hour on and replaces the values (flags back to 0) as
   long as the runs are still on the storage. Without a forecast that
   reaches the current hour the update is `failed` and the hours stay
   missing; the source has no archive, so once they are older than 27 h
   (`refetch_hours`, the storage does not have them any more) the next
   update closes them by interpolation (gaps of up to six hours) or the
   diurnal template of the surrounding week (flags `1`/`3`) rather than
   leaving a hole that stops the models. A forecast fetch that fails in its slot makes the
   update `failed` too, and every later update fetches the forecast
   again until one succeeds (a stored forecast older than a day counts
   as missing). While a run is still being uploaded, the forecast is
   taken from the previous complete run rather than cut short.

Why eight updates a day: the storage keeps a run for 24 h only, so a
day of outage loses data for good; frequent, cheap updates keep the file
within three hours of real time, keep the lead hours short and leave
seven more chances a day to repair a missed one. One update reads one
cell from a few dozen files (two range requests each, a few kB; about 10
files for `tas` and `pr`, about 60 for the full set of variables with
the extras) and takes seconds; the 33 h forecast in the `forecast_at`
slot reads up to about 440 files, a minute or two, and the ICON-CH2
continuation about 85 hours more (about 170 files for `tas` and `pr`, up
to about 1100 for the full set). The reads run in parallel (`workers`);
when the storage is down the fetch gives up after one pass instead of
retrying file by file, and `time_budget` (15 min) caps the reads of one
fetch (the live fetch, the forecast fetch and its continuation each) so
that a hanging storage cannot hold the glacier's lock for hours; the
reads run hour by hour, so a fetch cut short still delivers its first
hours complete.

## The grid cell

The native ICON grid is unstructured. On the first run the source
downloads the collection's horizontal constants file (about 37 MB: cell
latitude `CLAT`, longitude `CLON` and surface height `HSURF`), stores
them as `forcing/icon_ogd/cache/grid_<uuid>.nc` and selects the cell
whose centre is nearest to the glacier's `lat`/`lon`; the choice
(`cache/point.json`) records index, position, height and the grid's
UUID. ICON-CH1 cells are about 1 km apart, so the nearest centre is
within about 600 m of the glacier point. `cell_index` pins another cell
(for example one on the glacier instead of the nearest centre).

MeteoSwiss may change the grid or the surface heights. Every update
reads the three constants of the chosen cell from the current constants
file (six small range requests, header and cell bytes of each field, and
one request for the file's address) and compares them with the stored
choice; every data file carries the grid's UUID in its header, which is
checked too. On a change the constants are fetched again, the cell is
selected anew and a warning is logged. The series are kept comparable
over such a change: the first selected cell's height becomes the
reference height (`ref_hgt`), and the values of a new cell are moved to
it with the standard gradients of `forcing/height.py` (`adjust_heights:
false` keeps the native values; `reference_height` sets the reference
explicitly, for example when the file was started by another source).
The cell's own height is kept in `model_height` and the global attribute
`cell_height`.

The grid file is also what an archive-based source needs to look up the
native cell of the same point (the ICON files in such archives are
nearest-neighbour copies of the native cells).

## Reading GRIB2 without ecCodes

The OGD files are GRIB2 messages with simple packing on the unstructured
grid (grid template 3.101, product templates 4.1 and 4.11 for the
control member). The module `forcing/icon_ogd/grib2.py` parses the
sections of such a message and decodes the packed values in numpy, so
one cell costs two range requests (the header and the few bytes of the
cell) and no GRIB library. The parser was checked against ecCodes on
real files (header keys, the full field and single cells agree exactly).
Should MeteoSwiss change the packing, the source downloads the whole
file and decodes it with ecCodes when that is installed
(`environment/forcing-icon_ogd.yml`, extra `icon_ogd`); `method: full`
forces this path, for example behind a proxy that strips range
requests. In both cases the downloaded file is removed again.

## Options (`glacier.yml`, under `forcing.icon_ogd.options`)

| Option | Default | Meaning |
|---|---|---|
| `collection` | `icon-ch1` | `icon-ch1` or `icon-ch2` |
| `forecast_collection` | none | collection that continues the forecast beyond the own horizon (`icon-ch2` on an `icon-ch1` source) |
| `forecast_cell_index` | nearest centre | index of the cell in the forecast collection's grid |
| `cell_index` | nearest centre | index of the native cell to use |
| `reference_height` | height of the first selected cell | height (m) the series are adjusted to |
| `adjust_heights` | `true` | move the series to the reference height when the cell's height differs |
| `lookback_hours` | 24 | hours fetched by `fetch_latest` when the file does not exist yet |
| `extras` | `true` | add `snw`, `lead`, `model` and `model_height` |
| `workers` | 8 | parallel range requests |
| `timeout` | 60 | seconds per request (connect: 10 s for the file reads) |
| `time_budget` | 900 | seconds for all file reads of one fetch; later reads are skipped |
| `method` | `range` | `range` (cell reads) or `full` (download whole files; decoded by the built-in reader, by ecCodes only for a packing it does not know) |
| `api_url` | the OGD STAC API | another STAC endpoint (tests, mirrors) |

Unknown options are reported in the log and ignored.

## Files

```
forcing/icon_ogd/
  historical_climate.nc        hourly, extended every update
  historical_climate_old.nc    the previous version (every rewrite keeps one)
  future_climate.nc            the newest forecast
  historical_climate_daily.nc  derived from the two above
  future_climate_daily.nc
  archive/
    future_climate_<stamp>.nc  previous forecasts (retention.forecasts of them)
  cache/
    grid_<uuid8>.nc            cell centres and heights of a grid (CLAT, CLON, HSURF)
    point.json                 the selected cell
    download_*.grib2           whole files while they are decoded (transient)
    icon-ch2/                  the same for the forecast collection, if one is set
      grid_<uuid8>.nc
      point.json
```

The global attributes of the hourly file name the collection, the
reference height (`ref_hgt`, fixed when the file is started) and, updated
with every fetch, the grid UUID, the runs used in the last update
(`runs`), the cell (`ref_index`, `ref_lat`, `ref_lon`) and its height
(`cell_height`).
