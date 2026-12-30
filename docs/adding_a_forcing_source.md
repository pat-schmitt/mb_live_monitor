# Adding a forcing source

The base class is `forcing/base.py:ForcingSource`; the smallest complete
example is `DummySource` in `tests/dummies.py`. A source lives in this
repository when anyone can use the data it reads (an open data service, a
public reanalysis); a source for data that only one group can reach (an
institute's own model archive, a licensed feed) lives in its own
distribution and plugs in through an entry point, so that everything in
this repository is runnable and testable by anyone.

## The source class

1. Subclass `ForcingSource`. Class attributes: `name`, `extra`,
   `description`, `variables_available` (canonical names), `time_step`,
   `latency`, `supports_forecast`, `supports_archive`, `default_schedule`
   (UTC times), `archive_start` (first time the archive reaches, for the
   backfill of a source without a live feed). Methods: `grid_point`,
   `fetch_latest`, and if supported `fetch_forecast` and `fetch_archive`.
   The source specific `options` of `glacier.yml` are available as
   `self.options`; `int_option`, `float_option`, `bool_option` and
   `str_option` read them with a default and a clear error (bounds with
   `minimum`, choices for strings), and a class that lists its
   `known_options` gets unknown ones reported in the log.
   `refetch_hours` (default 48) tells the live update how far back it may
   ask the source again for hours that are missing or substituted. A
   glacier configured without `schedule` for the source gets
   `default_schedule`; to find it, loading a `glacier.yml` imports the
   source's module, so keep the module import cheap and free of side
   effects (heavy dependencies belong inside the methods).
2. Map the source's variables to the canonical names and units with
   `forcing/variables.standardize` (rename plus unit converters); convert
   accumulated quantities to per-step values labelled at interval start.
   Return every dataset through `check_output`, which validates time axis,
   time step and plausible ranges and sets the canonical attributes
   (`gaps_ok=True` for a source that leaves out the steps it cannot
   deliver); put `GridPoint.as_attrs()` into the global attributes.
3. Gaps and heights: `forcing/fill.py` completes an hourly axis and marks
   every filled value in a flag `<variable>_filled` (0 source, 1
   interpolated, 2 substitute, 3 template, 4 missing); a value the source
   cannot supply is left missing with flag 4 and becomes a hole for the
   models. `forcing/height.py` moves a series to another height with
   gradients. Both are generic and meant to be reused.
4. Raise `ForcingNotYetAvailable` (`exceptions.py`) when the data of a
   window does not exist yet (the archive lags behind): the step is
   recorded as `waiting`, not `failed`.
5. Import optional dependencies lazily (in this repository with
   `optional.require(<module>, extra="<name>")`, in a plugin with a plain
   import inside a function that raises `MissingDependencyError` with the
   install command), never with a bare import at module level.
6. Log with `logging.getLogger(__name__)`; no prints. The CLI attaches its
   handlers to the top-level logger of every installed plugin
   distribution, so a plugin's messages land in the same log.
7. Tests: offline tests with small synthetic responses or files; live
   checks marked `@pytest.mark.network`.
8. No credentials, URLs with tokens or server paths in the code; read them
   from `glacier.yml` options or environment variables.

## A source in this repository

9. Create `mb_live_monitor/forcing/<name>/` (module path
   `mb_live_monitor.forcing.<name>`, listed in
   `forcing/registry.py:BUILTIN`) and decorate the class with
   `forcing.registry.register`.
10. Add `environment/forcing-<name>.yml`, the extra in `pyproject.toml`,
    the entry in `optional.EXTRAS`, and the page `docs/forcing/<name>.md`
    (variables, latency, schedule, grid, provenance of any static data).
    Update `docs/installation.md`.

## A source in its own distribution

9. Put the package anywhere (`my_archive/source.py`), depend on
   `mb_live_monitor` and declare the class as an entry point of the group
   `mb_live_monitor.forcing_sources` in `pyproject.toml`:

    ```toml
    [project.entry-points."mb_live_monitor.forcing_sources"]
    my_archive = "my_archive.source:MyArchiveSource"
    ```

    The entry point name is the source name used in `glacier.yml`. Once
    the distribution is installed in the environment, `mblm forcing list`
    shows the source and the pipeline uses it like a built-in one; the
    class may decorate itself with `forcing.registry.register` or leave
    the registration to the registry. Models (`mb_live_monitor.models`)
    and importers (`mb_live_monitor.importers`) plug in the same way.
10. The parts of this package a plugin may rely on: `forcing.base`
    (`ForcingSource`, `GridPoint`), `forcing.variables`, `forcing.fill`,
    `forcing.height`, `forcing.registry.register`, `exceptions`,
    `io.timeseries.TIME`, `io.atomic`, `io.backups`, `optional`,
    `monitoring.logging.setup_logging` (for the plugin's own commands)
    and `config.ForcingConfig`. Run the plugin's tests against the `main`
    branch of this repository regularly (a nightly CI job), since these
    modules evolve with it.
11. Code that is not packaged can be loaded through the environment
    variable `MBLM_PLUGINS` (comma-separated modules imported before any
    command) instead.
