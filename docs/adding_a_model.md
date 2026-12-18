# Adding a model

> The `MassBalanceModel` base class and registry arrive with the model
> adapter PRs; the checklist below is what every model must provide.

1. The model itself is **not** part of this repository. It is installed as
   a dependency pinned to a release or a commit, declared in
   `environment/model-<name>.yml` and the `[<name>]` extra of
   `pyproject.toml`, and stated in `docs/models/<name>.md`. Change the pin
   in all three places together.
2. Create `mb_live_monitor/models/<name>/` with an adapter implementing the
   base interface: `required_variables`, `time_step`, `setup`,
   `load_state`, `save_state`, `check_state`, `run`.
3. States are stored through `state.store.StateStore` (dated files,
   retention, `.invalid` marking). `check_state` should use
   `state.checks` plus model specific ranges, and must reject NaN.
4. `run` returns the new state and the mass balance per elevation band for
   the period, from which `smb.py` derives the specific mass balance.
5. Import the model package with `optional.require(<module>,
   extra="<name>")` only inside the adapter.
6. Register the model under its name (`models/registry.py`), add the entry
   in `optional.EXTRAS`, and write `docs/models/<name>.md` (pinned
   version, setup of a glacier, state format, calibration, restart
   specifics). Update `docs/installation.md`.
7. Tests: offline tests using a tiny fake of the model where possible;
   tests that need the real model are skipped when its extra is missing
   (`pytest.importorskip`).
