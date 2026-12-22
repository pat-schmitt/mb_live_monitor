"""Generic importer: a netCDF file that already is (close to) the smb format.

Configuration in ``glacier.yml``::

    runs:
      - model: glogem          # labels only
        forcing: era5
        kind: imported
        source:
          importer: netcdf
          url: https://example.org/glacier/smb_daily.nc   # or path: /local/file.nc
          options:
            rename: {climatic_mb: smb}   # provider name -> smb format name
            time_step: 1D                # if the file has no time_bnds
            provider: "Group X"

The file is downloaded (or copied) atomically into the run's cache
directory, opened, renamed, cut to the requested period, completed with
``time_bnds`` if missing, and validated against the smb format.
"""

from __future__ import annotations

import logging
import shutil
import urllib.error
import urllib.request
from pathlib import Path

import pandas as pd
import xarray as xr

from ..exceptions import DataFileError, ForcingError
from ..io.atomic import atomic_replace
from ..io.timeseries import TIME, to_index
from ..smb import AREA, SMB, TIME_BNDS, time_bounds
from .base import ResultImporter
from .registry import register

logger = logging.getLogger(__name__)


@register
class NetcdfImporter(ResultImporter):
    """Import a netCDF file in (or convertible to) the smb format."""

    name = "netcdf"
    description = "netCDF file in the smb format, from a URL or a local path"

    @property
    def cache_file(self) -> Path:
        return self.cache_dir / "imported.nc"

    def obtain(self) -> Path:
        """Download or copy the provider's file into the cache, atomically."""
        if not self.source.url and not self.source.path:
            raise ForcingError(f"{self.run_key}: importer needs 'url' or 'path'")
        target = self.cache_file
        try:
            with atomic_replace(target) as tmp:
                if self.source.url:
                    logger.info("%s: downloading %s", self.run_key, self.source.url)
                    with urllib.request.urlopen(self.source.url, timeout=120) as resp:
                        with open(tmp, "wb") as out:
                            shutil.copyfileobj(resp, out)
                else:
                    src = Path(self.source.path)
                    if not src.is_file():
                        raise ForcingError(f"{self.run_key}: {src} does not exist")
                    shutil.copy2(src, tmp)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise ForcingError(
                f"{self.run_key}: could not obtain the provider's file: {exc}"
            ) from exc
        return target

    def convert(self, ds: xr.Dataset) -> xr.Dataset:
        """Rename variables, add ``time_bnds`` and ``area`` where missing."""
        rename = dict(self.options.get("rename", {}))
        missing = [k for k in rename if k not in ds.variables]
        if missing:
            raise DataFileError(
                f"{self.run_key}: variables {missing} to rename are not in the file"
            )
        ds = ds.rename(rename)
        if SMB not in ds.data_vars:
            raise DataFileError(
                f"{self.run_key}: no {SMB!r} variable after renaming "
                f"(found {sorted(ds.data_vars)}); set options.rename"
            )
        if TIME not in ds.coords:
            raise DataFileError(f"{self.run_key}: file has no 'time' coordinate")
        if TIME_BNDS not in ds:
            step = self.options.get("time_step", self.time_step)
            ds[TIME_BNDS] = time_bounds(to_index(ds), step)
            ds[TIME].attrs["bounds"] = TIME_BNDS
        if AREA not in ds.data_vars:
            area = self.options.get("area")
            if area is not None:
                ds[AREA] = ((TIME,), [float(area)] * ds[TIME].size, {"units": "m2"})
        return ds

    def fetch(
        self, t0: pd.Timestamp | None = None, t1: pd.Timestamp | None = None
    ) -> xr.Dataset:
        path = self.obtain()
        try:
            with xr.open_dataset(path) as handle:
                ds = handle.load()
        except Exception as exc:
            raise DataFileError(f"{self.run_key}: cannot open {path}: {exc}") from exc
        ds = self.convert(ds)
        if t0 is not None or t1 is not None:
            ds = ds.sel({TIME: slice(t0, t1)})
        if ds[TIME].size == 0:
            raise DataFileError(f"{self.run_key}: no data for [{t0}, {t1}]")
        return self.check_output(ds)
