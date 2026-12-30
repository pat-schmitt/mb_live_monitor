# Model `cosipy`

> Placeholder; the adapter arrives with the COSIPY adapter PR.

| | |
|---|---|
| Model | [COSIPY](https://github.com/cryotools/cosipy), coupled snowpack and ice surface energy and mass balance model |
| **Pinned version** | to be decided (release or commit, upstream or project fork) |
| Where the pin lives | `environment/model-cosipy.yml`, `pyproject.toml` extra `cosipy`, this page; change all three together |
| Install | `mamba env update -n mb_live_monitor -f environment/model-cosipy.yml` |
| Forcing needed | hourly: temperature, precipitation, humidity, wind, radiation, pressure, cloud cover (exact list in the adapter PR) |
| Time step | 1 hour |
| State | snow/ice column per elevation band |

COSIPY is installed as a pinned dependency like OGGM; no model code lives
in this repository.
