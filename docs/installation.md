# Installation

The monitor is installed with [mamba](https://mamba.readthedocs.io) from
the files in `environment/`. There is one **base** file and one file per
**option** (forcing source or model). Install the base, then add the
options you need. The same files are used by CI and, later, by the Docker
image, so what is tested is what you install.

> Rule for contributors: whenever a forcing source or a model is added or
> its version pin changes, update **three places together**: its
> `environment/*.yml`, the matching extra in `pyproject.toml`, and its page
> under `docs/forcing/` or `docs/models/`.

## 1. Base environment

```bash
git clone https://github.com/pat-schmitt/mb_live_monitor.git
cd mb_live_monitor
mamba env create -f environment/base.yml
mamba activate mb_live_monitor
pip install -e . --no-deps
```

The base contains the package and everything needed for configuration,
file handling, status and figures, plus pytest and ruff. Python 3.11 or
newer is required.

## 2. Options

Add each option with `mamba env update -n mb_live_monitor -f <file>`.

| Option | Kind | Environment file | Status |
|---|---|---|---|
| `icon_ogd` | forcing | `environment/forcing-icon_ogd.yml` | placeholder, completed in the ICON PR |
| `acinn_archive` | forcing | `environment/forcing-acinn_archive.yml` | dependencies of the legacy script |
| `era5` | forcing | `environment/forcing-era5.yml` | placeholder, decided in the ERA5 PR |
| `oggm` | model | `environment/model-oggm.yml` | pinned to OGGM commit `d2d4170` (2026-08-11), see `docs/models/oggm.md` |
| `cosipy` | model | `environment/model-cosipy.yml` | placeholder, pin to be decided |
| `viz` | figures | `environment/viz.yml` | Plotly for the interactive HTML/JSON figures; the PNG figures need only the base |

Example for a glacier run with OGGM on ICON data:

```bash
mamba env update -n mb_live_monitor -f environment/forcing-icon_ogd.yml
mamba env update -n mb_live_monitor -f environment/model-oggm.yml
```

Using a feature whose option is not installed produces an error that
names the option and these commands, for example:

```
The model 'oggm' is not installed. Install it into your environment with one of
    mamba env update -n mb_live_monitor -f environment/model-oggm.yml
    pip install 'mb_live_monitor[oggm]'
```

## 3. pip only (no mamba)

The extras in `pyproject.toml` mirror the environment files:
`pip install -e '.[icon_ogd,oggm,test]'`. Packages with compiled
dependencies (ecCodes, GDAL stack for OGGM) are much easier to get right
with mamba, so this route is for CI experiments and advanced users.

## 4. Check the installation

```bash
mblm --version
mblm config validate examples/glaciers/hintereisferner.yml
pytest                      # offline tests
pytest -m network           # tests that need internet access
```

## 5. Docker (planned)

A separate repository will build an image from the same `environment/`
files and publish it, so CI and servers can use it instead of creating the
environment every time. Until then CI creates the environment with a cache.
