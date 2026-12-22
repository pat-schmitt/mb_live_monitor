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
| Glacier directory | the preprocessed directory that `mblm setup` fetches into `static/oggm/<rgi id>/` (`setup_glacier.md`); the adapter works in a copy under the run's `workdir/` |
| Parameters | OGGM keeps all per-glacier parameters in `settings.yml` inside the glacier directory (`gdir.settings`, `gdir.read_settings` / `gdir.write_to_settings`, several variants via a `filesuffix` with a parent chain down to `cfg.PARAMS`) and observations in `observations.yml`; `mb_calib.json` of older preprocessed sets is read as a fallback. The adapter writes its own variant (`settings_mblm.yml`) and never edits OGGM's defaults |

Setup of a glacier, calibration and restart specifics follow in the
adapter PR.
