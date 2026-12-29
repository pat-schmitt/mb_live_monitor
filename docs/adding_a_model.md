# Adding a model

The base class is `models/base.py:MassBalanceModel`; the smallest complete
example is `DummyModel` in `tests/dummies.py` (a degree-day model with a
JSON state).

1. The model itself is **not** part of this repository. It is installed as
   a dependency pinned to a release or a commit, declared in
   `environment/model-<name>.yml` and the `[<name>]` extra of
   `pyproject.toml`, and stated in `docs/models/<name>.md`. Change the pin
   in all three places together.
2. Create `mb_live_monitor/models/<name>/` (module path
   `mb_live_monitor.models.<name>`, listed in `models/registry.py:BUILTIN`)
   with a subclass of `MassBalanceModel`. Class attributes: `name`,
   `extra`, `description`, `required_variables` (canonical names),
   `forcing_step` (`"1D"` or `"1h"`: what the model consumes),
   `time_step` (`"1D"`, `"MS"`, `"YS"`: the step of its output; the
   pipeline runs the model one step at a time and only for complete
   steps), `state_suffix`. Methods: `setup`, `initial_state`,
   `load_state`, `save_state`, `check_state`, `run`.
3. The adapter receives the `RunConfig` (as `run_config`, its `options`
   dict is the model's free configuration), the `GlacierConfig` and the
   `GlacierPaths`; `workdir`, `calibration_dir` and `state_store` are
   derived from them.
4. States are stored through `state_store` (dated files, retention,
   `.invalid` marking) by `save_checked`, which refuses states for which
   `check_state` reports problems. `check_state` should use
   `state.checks` plus model specific ranges, and must reject NaN.
5. `run(state, forcing, bands, t0, t1)` gets the canonical forcing in the
   model's `forcing_step` covering `[t0, t1)` (one `time_step`, complete,
   no gaps; see `forcing/files.py:ForcingFiles.load`) and returns a
   `RunResult`: the new state, `mb_bands` with dims `(time, band)` in
   kg m-2 per `time_step` (positive = gain), `components` with GlacierMIP4
   names (`acc`, `melt`, `refreeze`, `runoff_glac`, `precip`, `temp`,
   `snowline`, `ELA`, `AAR`; amounts positive; per band or glacier-wide),
   for dynamic models `mass` and `area`, and scalar `diagnostics` for the
   log. `check_result` validates shapes and names; `smb.compute_smb`
   turns it into the smb format (area weighting over the bands).
6. Import the model package with `optional.require(<module>,
   extra="<name>")` only inside the adapter module, never at package
   import time.
7. Decorate the class with `models.registry.register`, add the entry in
   `optional.EXTRAS`, and write `docs/models/<name>.md` (pinned version,
   setup of a glacier, state format, calibration, restart specifics).
   Update `docs/installation.md`.
8. Tests: offline tests using a tiny fake of the model where possible;
   tests that need the real model are skipped when its extra is missing
   (`pytest.importorskip`).
9. A model whose dependencies cannot share an environment with the others
   needs no special code: the run gets its own `python` in `glacier.yml`
   and the orchestrator executes its steps there (`operations.md`). An
   adapter maintained outside this repository is registered the same way
   and found through an entry point of the group `mb_live_monitor.models`
   (or loaded via `MBLM_PLUGINS`), as described for forcing sources in
   `adding_a_forcing_source.md`.
