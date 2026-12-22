# Model `oggm`

> Placeholder; the adapter arrives with the OGGM adapter PR.

| | |
|---|---|
| Model | [OGGM](https://github.com/OGGM/oggm), daily temperature index mass balance |
| **Pinned version** | commit `d2d4170168f2c2993353f809713032524dca8084` (OGGM `master`, 2026-08-11, "refactor(tests): refactor tests in test_prepro (#1936)") |
| Where the pin lives | `environment/model-oggm.yml`, `pyproject.toml` extra `oggm`, this page; change all three together |
| Install | `mamba env update -n mb_live_monitor -f environment/model-oggm.yml` |
| Forcing needed | daily `tas`, `pr` (derived from the hourly files); the adapter writes OGGM climate files with `temp` (degC) and `prcp` (kg m-2) |
| Time step | 1 day |
| State | small: cumulative quantities needed to continue; format decided in the adapter PR |

Setup of a glacier, calibration and restart specifics follow in the
adapter PR.
