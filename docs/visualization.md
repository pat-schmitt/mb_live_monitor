# Figures and publishing

The figures are built from the smb files of all runs of a glacier
(`visualization/`), so computed and imported runs, daily and monthly
models, appear side by side. `mblm run daily` rebuilds them after the
model steps; `mblm figures <glacier.yml>` does it by hand.

## Products

Written into `<data_dir>/<id>/figures/`, file names start with the
glacier id (the id the website uses):

| File | Content |
|---|---|
| `<id>_cumulative.png` | cumulative specific mass balance of the current hydrological year per run (solid), its forecast (dashed), previous years in grey |
| `<id>_recent.png` | per-step balance of the last `figures.recent_days` days per run, forecast period shaded |
| `<id>_cumulative.html`, `<id>_recent.html` | the same figures as interactive Plotly pages: hover values with dates, legend toggles (previous years are hidden until clicked), range slider on the recent figure |
| `<id>_cumulative.json`, `<id>_recent.json` | the Plotly figure as JSON, for a page that renders it with its own plotly.js |
| `<id>_smb.csv` | the plot table: run, kind (historical or forecast), interval start and end, balance per step, hydrological year, day of the hydrological year, cumulative balance |

PNGs need only the base environment (matplotlib). The HTML and JSON
products need Plotly (`environment/viz.yml`, extra `viz`); without it the
figures step writes the PNG and CSV files and notes in its message that
the interactive ones were skipped.

Settings in `glacier.yml`:

```yaml
figures:
  hydro_year_start_month: 10   # 10 = October (default); 1 = calendar year
  recent_days: 90              # length of the "recent" figure
  plotlyjs: cdn                # cdn (small pages, default) or inline (offline, several MB)
```

## Hydrological years in the cumulative figure

The start month is a per-glacier setting: October for the Alps and most
of the Northern Hemisphere mid-latitudes, April for the Southern Alps or
Patagonia, 1 for a calendar-year balance where no seasonal cycle
dominates (tropical glaciers). Years are labelled `2025/2026` for a start
month other than January and `2026` for a calendar year.

Each interval is attributed to the hydrological year in which it ends,
and plotted at its end: a daily value for 1 October covers 1 October,
ends on 2 October and is day 1 of the new year; the cumulative sum
restarts there. The forecast continues the sum of the historical data.
Monthly runs appear as one point per month end on the same axis.

## Publishing

`output_dir` in `glacier.yml` (usually from an environment variable, for
example a folder served by a web server) is the publish target. The
figures are first built in `<data_dir>/<id>/figures/`; only when that
succeeded does the publish step touch the web folder. There every product
is written under a temporary name, the current file is copied to
`<name>_old<suffix>`, and the temporary file is renamed over the current
one. A page that is loading therefore always finds a complete file: the
new one, or the previous one if the build or the copy failed that day.
The `_old` copies are the version of the day before. Without `output_dir`
the figures stay in the glacier directory and the step is skipped.

The web server must allow framing (`X-Frame-Options` not `DENY`) and
should send a short `Cache-Control` so the daily update is visible.

## Embedding on a website

The HTML pages are complete documents; a static site embeds one with an
iframe:

```html
<iframe src="https://example.org/mblm/RGI60-11.00897_cumulative.html"
        width="100%" height="520" style="border:0" loading="lazy"
        title="Cumulative mass balance"></iframe>
```

Plotly figures are responsive inside the frame. A page that prefers its
own fonts and theme can load `<id>_cumulative.json` and render it with
`Plotly.newPlot(div, spec.data, spec.layout)`; that needs CORS headers on
the server and couples the page to a plotly.js version, which the iframe
route avoids.

### Falling back to the previous version

Because the current file is replaced only after a successful build, a
failed daily run leaves yesterday's figure in place; the page does not go
blank. The `_old` file covers the remaining case that the current file is
missing or unreadable (deleted by hand, a disk or server problem). An
iframe gives no reliable signal for a failed load, so the page checks the
current URL first and switches the frame to the `_old` version if that
check fails:

```html
<iframe id="mb-cum" width="100%" height="520" style="border:0"
        title="Cumulative mass balance"></iframe>
<script>
  const base = "https://example.org/mblm/RGI60-11.00897_cumulative";
  const frame = document.getElementById("mb-cum");
  fetch(base + ".html", {method: "HEAD", cache: "no-store"})
    .then(r => { frame.src = r.ok ? base + ".html" : base + "_old.html"; })
    .catch(() => { frame.src = base + "_old.html"; });
</script>
```

The same works for the PNGs with an `<img onerror>` handler that swaps
the `src` to the `_old` file. A page that wants to tell its readers how
fresh the figure is can read the `end` column of the last historical row
in `<id>_smb.csv`, or show the date that the figure titles carry.
