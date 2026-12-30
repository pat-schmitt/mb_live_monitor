# API reference

Generated from the docstrings. The modules are listed along the daily
cycle; the pages for the base classes (`forcing.base`, `models.base`,
`importers.base`) and for the smb format (`smb`) are the ones adapter
authors need.

## Configuration and layout

```{eval-rst}
.. autosummary::
   :toctree: generated

   mb_live_monitor.config
   mb_live_monitor.paths
   mb_live_monitor.optional
   mb_live_monitor.exceptions
   mb_live_monitor.registry
   mb_live_monitor.cli
```

## Forcing

```{eval-rst}
.. autosummary::
   :toctree: generated

   mb_live_monitor.forcing
   mb_live_monitor.forcing.base
   mb_live_monitor.forcing.registry
   mb_live_monitor.forcing.variables
   mb_live_monitor.forcing.files
   mb_live_monitor.forcing.fill
   mb_live_monitor.forcing.height
   mb_live_monitor.forcing.icon_ogd
   mb_live_monitor.forcing.icon_ogd.source
   mb_live_monitor.forcing.icon_ogd.ogd
   mb_live_monitor.forcing.icon_ogd.grid
   mb_live_monitor.forcing.icon_ogd.grib2
```

## Models and importers

```{eval-rst}
.. autosummary::
   :toctree: generated

   mb_live_monitor.models
   mb_live_monitor.models.base
   mb_live_monitor.models.registry
   mb_live_monitor.importers
   mb_live_monitor.importers.base
   mb_live_monitor.importers.registry
   mb_live_monitor.importers.netcdf
```

## Glacier data and the smb format

```{eval-rst}
.. autosummary::
   :toctree: generated

   mb_live_monitor.glacier
   mb_live_monitor.glacier.elevation_bands
   mb_live_monitor.glacier.sources
   mb_live_monitor.smb
```

## Pipeline

```{eval-rst}
.. autosummary::
   :toctree: generated

   mb_live_monitor.pipeline
   mb_live_monitor.pipeline.context
   mb_live_monitor.pipeline.forcing
   mb_live_monitor.pipeline.runs
   mb_live_monitor.pipeline.daily
   mb_live_monitor.pipeline.figures
   mb_live_monitor.pipeline.setup
   mb_live_monitor.pipeline.schedule
```

## State, files, monitoring

```{eval-rst}
.. autosummary::
   :toctree: generated

   mb_live_monitor.state
   mb_live_monitor.state.store
   mb_live_monitor.state.checks
   mb_live_monitor.io
   mb_live_monitor.io.atomic
   mb_live_monitor.io.backups
   mb_live_monitor.io.netcdf
   mb_live_monitor.io.timeseries
   mb_live_monitor.monitoring
   mb_live_monitor.monitoring.status
   mb_live_monitor.monitoring.logging
   mb_live_monitor.monitoring.healthcheck
```

## Visualization

```{eval-rst}
.. autosummary::
   :toctree: generated

   mb_live_monitor.visualization
   mb_live_monitor.visualization.series
   mb_live_monitor.visualization.static
   mb_live_monitor.visualization.interactive
```
