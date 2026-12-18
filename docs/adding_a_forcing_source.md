# Adding a forcing source

> The `ForcingSource` base class and registry arrive with the ICON PR; the
> checklist below is what every source must provide.

1. Create `mb_live_monitor/forcing/<name>/` with a class implementing the
   base interface: `fetch_latest`, `fetch_forecast`, `fetch_archive`,
   `grid_point`, plus `variables_available`, `latency` and a
   `default_schedule` (UTC times).
2. Map the source's variables to the canonical names and units in
   `forcing/variables.py`; convert accumulated quantities to per-step
   values labelled at interval start.
3. Import optional dependencies with `optional.require(<module>,
   extra="<name>")`, never with a bare import at module level.
4. Register the source under its name (`forcing/registry.py`).
5. Add `environment/forcing-<name>.yml`, the extra in `pyproject.toml`,
   the entry in `optional.EXTRAS`, and the page `docs/forcing/<name>.md`
   (variables, latency, schedule, grid, provenance of any static data).
   Update `docs/installation.md`.
6. Tests: offline tests with small synthetic responses or files; live
   checks marked `@pytest.mark.network`.
7. No credentials, URLs with tokens or server paths in the code; read them
   from `glacier.yml` options or environment variables.
