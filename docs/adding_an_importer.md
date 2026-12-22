# Adding an importer

Importers bring in finished output that another group produces with a
model not run here (`kind: imported` runs; see `architecture.md`). The
base class is `importers/base.py:ResultImporter`; the generic
`importers/netcdf.py` handles files that already are (or can be renamed
to) the smb format and is the template for provider specific ones;
`DummyImporter` in `tests/dummies.py` is the smallest example.

1. Try the generic importer first: `source: {importer: netcdf, url: ...,
   options: {rename: {<provider name>: smb, ...}, time_step: 1D}}`. Write
   an own importer only when the provider's layout needs real conversion
   (several files, other dimensions, glacier totals instead of specific
   values, ...).
2. Create `mb_live_monitor/importers/<name>.py` (listed in
   `importers/registry.py:BUILTIN`) with a subclass of `ResultImporter`.
   Class attributes: `name`, `extra`, `description`, `time_step` (step of
   the output when the data carries no `time_bnds`). Method:
   `fetch(t0, t1)` returning an `xarray.Dataset` in the smb format for the
   requested period (more is fine, the pipeline merges by time).
3. Build the dataset with `smb.build_smb_dataset(time, smb, step=...,
   area=..., components={...})` and return it through `check_output`,
   which validates it and adds provenance (`importer`, `fetched_at`,
   `source_url`). `source.url`, `source.path` and `source.options` of the
   run are available as `self.source` and `self.options`; download into
   `self.cache_dir` with `io.atomic.atomic_replace`.
4. Convert to the conventions of the smb format: time at interval start
   with `time_bnds`, kg m-2 per interval (divide glacier totals by the
   area), components positive, GlacierMIP4 names.
5. Raise `ForcingError` when the provider cannot be reached and
   `DataFileError` when the data cannot be converted; both are recorded as
   `failed` for the run without stopping the other runs.
6. Decorate the class with `importers.registry.register`; add an extra in
   `optional.EXTRAS` only if the importer needs packages outside the base
   environment. Document the provider (URL pattern, update frequency,
   contact) in `docs/importers/<name>.md`.
7. Tests: offline, with a small synthetic provider file in `tmp_path`.
