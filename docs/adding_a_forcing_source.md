# Adding a forcing source

The base class is `forcing/base.py:ForcingSource`; the smallest complete
example is `DummySource` in `tests/dummies.py`.

1. Create `mb_live_monitor/forcing/<name>/` (module path
   `mb_live_monitor.forcing.<name>`, listed in
   `forcing/registry.py:BUILTIN`) with a subclass of `ForcingSource`.
   Class attributes: `name`, `extra`, `description`, `variables_available`
   (canonical names), `time_step`, `latency`, `supports_forecast`,
   `supports_archive`, `default_schedule` (UTC times). Methods:
   `grid_point`, `fetch_latest`, and if supported `fetch_forecast` and
   `fetch_archive`. The source specific `options` of `glacier.yml` are
   available as `self.options`.
2. Map the source's variables to the canonical names and units with
   `forcing/variables.standardize` (rename plus unit converters); convert
   accumulated quantities to per-step values labelled at interval start.
   Return every dataset through `check_output`, which validates time axis,
   time step and plausible ranges and sets the canonical attributes; put
   `GridPoint.as_attrs()` into the global attributes.
3. Import optional dependencies with `optional.require(<module>,
   extra="<name>")`, never with a bare import at module level.
4. Decorate the class with `forcing.registry.register`.
5. Add `environment/forcing-<name>.yml`, the extra in `pyproject.toml`,
   the entry in `optional.EXTRAS`, and the page `docs/forcing/<name>.md`
   (variables, latency, schedule, grid, provenance of any static data).
   Update `docs/installation.md`.
6. Tests: offline tests with small synthetic responses or files; live
   checks marked `@pytest.mark.network`.
7. No credentials, URLs with tokens or server paths in the code; read them
   from `glacier.yml` options or environment variables.
