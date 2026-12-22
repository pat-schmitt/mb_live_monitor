# mb_live_monitor

Live daily surface mass balance monitor for single glaciers.

Every day the monitor fetches the newest numerical weather prediction data
for a glacier (currently ICON-CH1 from MeteoSwiss), runs one or more mass
balance models for the past day starting from the saved model state, adds a
forecast for the coming days, computes the specific surface mass balance and
updates the figures. Models (OGGM, COSIPY) and forcing sources are plugins
and are installed as optional extras; any model can be combined with any
forcing source.

**Status: under construction.** The package, the pipeline and the figures
are in place; the forcing sources and the model adapters arrive in the
following pull requests. Source code and issues:
[github.com/pat-schmitt/mb_live_monitor](https://github.com/pat-schmitt/mb_live_monitor).

```{toctree}
:caption: Getting started
:maxdepth: 1

installation
setup_glacier
```

```{toctree}
:caption: How it works
:maxdepth: 1

architecture
data_layout
visualization
```

```{toctree}
:caption: Running it
:maxdepth: 1

operations
recovery
```

```{toctree}
:caption: Forcing sources
:maxdepth: 1

forcing/icon_ogd
forcing/acinn_archive
forcing/era5
```

```{toctree}
:caption: Models
:maxdepth: 1

models/oggm
models/cosipy
```

```{toctree}
:caption: Extending
:maxdepth: 1

adding_a_forcing_source
adding_a_model
adding_an_importer
```

```{toctree}
:caption: Reference
:maxdepth: 1

api/index
```
