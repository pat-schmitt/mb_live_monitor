"""The native ICON grid: cell centres and heights from the OGD constants file.

The horizontal constants file of a collection holds, among other fields,
the latitude and longitude of every cell centre (``CLAT``, ``CLON``) and
the model surface height (``HSURF``). It is regenerated with every run
(time-varying fields such as the leaf area index are in it too), so it
cannot serve as a fingerprint of the grid; the grid UUID that every GRIB
message carries can. The decoded fields are cached per UUID as a small
netCDF file with the variable names other sources expect of a native ICON
orography file.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import xarray as xr

from ...exceptions import DataFileError, ForcingError
from ...io.atomic import atomic_replace
from . import grib2
from .ogd import OgdClient

logger = logging.getLogger(__name__)

EARTH_RADIUS_M = 6371000.0

#: (discipline, category, number) of the needed constants -> variable name
CONSTANTS: dict[tuple[int, int, int], str] = {
    (0, 191, 1): "CLAT",
    (0, 191, 2): "CLON",
    (0, 3, 6): "HSURF",
}


def haversine_m(lat1, lon1, lat2, lon2) -> np.ndarray | float:
    """Great-circle distance in metres (inputs in degrees)."""
    lat1, lon1, lat2, lon2 = (
        np.radians(np.asarray(x, dtype=float)) for x in (lat1, lon1, lat2, lon2)
    )
    a = (
        np.sin((lat2 - lat1) / 2) ** 2
        + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_M * np.arcsin(np.sqrt(a))


@dataclass(frozen=True)
class NativeGrid:
    """Cell centres and surface heights of one grid version."""

    uuid: str
    collection: str
    clat: np.ndarray
    clon: np.ndarray
    hsurf: np.ndarray
    #: byte offsets of the CLAT, CLON and HSURF messages in the constants
    #: file they were read from (for cheap point checks later)
    offsets: dict[str, int]

    @property
    def size(self) -> int:
        return int(self.hsurf.size)

    @classmethod
    def from_grib(cls, buf: bytes, collection: str) -> NativeGrid:
        """Decode a constants file held in memory."""
        fields: dict[str, np.ndarray] = {}
        offsets: dict[str, int] = {}
        uuid = None
        for offset, length in grib2.split_messages(buf):
            message = buf[offset : offset + length]
            header = grib2.parse_header(message)
            name = CONSTANTS.get(header.param)
            if name is None:
                continue
            fields[name] = grib2.decode_values(header, message[header.data_offset :])
            offsets[name] = offset
            if uuid is None:
                uuid = header.grid_uuid
            elif header.grid_uuid != uuid:
                raise ForcingError("constants file mixes two grids")
        missing = sorted(set(CONSTANTS.values()) - set(fields))
        if missing:
            raise ForcingError(f"constants file lacks {missing}")
        sizes = {v.size for v in fields.values()}
        if len(sizes) != 1:
            raise ForcingError("constants fields differ in size")
        return cls(
            uuid=uuid or "",
            collection=collection,
            clat=fields["CLAT"],
            clon=fields["CLON"],
            hsurf=fields["HSURF"],
            offsets=offsets,
        )

    # ------------------------------------------------------------- storage

    def to_dataset(self) -> xr.Dataset:
        ds = xr.Dataset(
            {
                "HSURF": ("cell", self.hsurf.astype("float32")),
                "CLAT": ("cell", self.clat.astype("float64")),
                "CLON": ("cell", self.clon.astype("float64")),
            },
            attrs={
                "title": "ICON native grid: cell centres and surface height",
                "grid_uuid": self.uuid,
                "collection": self.collection,
                "source": "MeteoSwiss Open Government Data, horizontal constants",
                "offsets": ",".join(
                    f"{k}={v}" for k, v in sorted(self.offsets.items())
                ),
            },
        )
        ds["HSURF"].attrs.update(
            standard_name="surface_altitude",
            long_name="model surface height",
            units="m",
        )
        ds["CLAT"].attrs.update(
            standard_name="latitude",
            long_name="cell centre latitude",
            units="degrees_north",
        )
        ds["CLON"].attrs.update(
            standard_name="longitude",
            long_name="cell centre longitude",
            units="degrees_east",
        )
        return ds

    def save(self, path: Path) -> Path:
        """Write the grid file atomically (not a time series, so written
        directly, with the lossless float encoding of the dataset)."""
        with atomic_replace(path) as tmp:
            self.to_dataset().to_netcdf(tmp)
        return path

    @classmethod
    def load(cls, path: Path) -> NativeGrid:
        try:
            with xr.open_dataset(path) as handle:
                ds = handle.load()
        except Exception as exc:
            raise DataFileError(f"cannot read grid file {path}: {exc}") from exc
        missing = [v for v in ("HSURF", "CLAT", "CLON") if v not in ds]
        if missing or "grid_uuid" not in ds.attrs:
            raise DataFileError(
                f"{path} is not a grid file (lacks {missing or 'grid_uuid'})"
            )
        offsets: dict[str, int] = {}
        for item in str(ds.attrs.get("offsets", "")).split(","):
            if "=" in item:
                key, value = item.split("=", 1)
                offsets[key] = int(value)
        return cls(
            uuid=str(ds.attrs["grid_uuid"]),
            collection=str(ds.attrs.get("collection", "")),
            clat=ds["CLAT"].values.astype(float),
            clon=ds["CLON"].values.astype(float),
            hsurf=ds["HSURF"].values.astype(float),
            offsets=offsets,
        )

    # -------------------------------------------------------------- lookup

    def nearest(self, lat: float, lon: float) -> tuple[int, float]:
        """Index of the cell centre nearest to ``lat, lon`` and its distance (m)."""
        dist = haversine_m(lat, lon, self.clat, self.clon)
        index = int(np.nanargmin(dist))
        return index, float(dist[index])

    def check_index(self, index: int) -> int:
        if not 0 <= index < self.size:
            raise ForcingError(
                f"cell index {index} outside the grid of {self.size} cells"
            )
        return int(index)


class GridCache:
    """The grid files of a source's cache directory, one per grid UUID."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)

    def path(self, uuid: str) -> Path:
        return self.directory / f"grid_{uuid[:8] or 'unknown'}.nc"

    def get(self, uuid: str) -> NativeGrid | None:
        path = self.path(uuid)
        if not path.exists():
            return None
        try:
            grid = NativeGrid.load(path)
        except DataFileError as exc:
            logger.warning("%s; the constants are fetched again", exc)
            return None
        if grid.uuid != uuid:
            return None
        return grid

    def newest(self) -> NativeGrid | None:
        """The most recently written grid file, if any is readable."""
        candidates = sorted(
            self.directory.glob("grid_*.nc"), key=lambda p: p.stat().st_mtime
        )
        for path in reversed(candidates):
            try:
                return NativeGrid.load(path)
            except DataFileError as exc:
                logger.warning("%s", exc)
        return None

    def fetch(self, client: OgdClient, reader: grib2.RangeReader) -> NativeGrid:
        """Download the current constants file, decode and cache it."""
        url = client.constants_url()
        logger.info("%s: downloading the horizontal constants", client.collection)
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / "horizontal_constants.grib2"
        reader.download(url, target)
        try:
            grid = NativeGrid.from_grib(target.read_bytes(), client.collection)
        finally:
            target.unlink(missing_ok=True)
        grid.save(self.path(grid.uuid))
        logger.info(
            "%s: grid %s with %d cells cached in %s",
            client.collection,
            grid.uuid[:8],
            grid.size,
            self.path(grid.uuid).name,
        )
        return grid


def read_point_constants(
    reader: grib2.RangeReader, url: str, index: int, offsets: dict[str, int]
) -> tuple[dict[str, float], str, dict[str, int]]:
    """``HSURF``, ``CLAT`` and ``CLON`` of one cell and the grid UUID, read
    from the current constants file with range requests. ``offsets`` are
    the message offsets of a previous read; they are verified and the
    file is scanned again when the layout changed. Returns the values, the
    UUID and the offsets that were valid; the values are empty when the
    cell lies outside the current grid (fewer cells than before)."""
    wanted = {name: key for key, name in CONSTANTS.items()}
    values: dict[str, float] = {}
    uuid = ""
    good = all(n in offsets for n in wanted)
    if good:
        try:
            for name, offset in offsets.items():
                value, header = reader.read_cell(
                    url, index, offset=offset, single=False
                )
                if header.param != wanted[name]:
                    good = False
                    break
                values[name] = value
                uuid = header.grid_uuid
        except grib2.NoRangeSupport as exc:
            # the whole file arrived with the first request: use it
            grid = NativeGrid.from_grib(exc.body, "")
            if index < grid.size:
                values = {
                    "HSURF": float(grid.hsurf[index]),
                    "CLAT": float(grid.clat[index]),
                    "CLON": float(grid.clon[index]),
                }
            return values, grid.uuid, dict(grid.offsets)
        except grib2.Grib2Error:
            good = False
    if not good:
        values, offsets = {}, {}
        try:
            scanned = list(reader.scan(url))
        except grib2.NoRangeSupport as exc:
            grid = NativeGrid.from_grib(exc.body, "")
            if index < grid.size:
                values = {
                    "HSURF": float(grid.hsurf[index]),
                    "CLAT": float(grid.clat[index]),
                    "CLON": float(grid.clon[index]),
                }
            return values, grid.uuid, dict(grid.offsets)
        for offset, header in scanned:
            name = CONSTANTS.get(header.param)
            if name is not None:
                offsets[name] = offset
                uuid = header.grid_uuid
        missing = sorted(set(wanted) - set(offsets))
        if missing:
            raise ForcingError(f"constants file lacks {missing}")
        for name, offset in offsets.items():
            try:
                value, header = reader.read_cell(
                    url, index, offset=offset, single=False
                )
            except grib2.CellOutsideField:
                # a smaller grid: no values, the UUID tells the caller
                return {}, uuid, dict(offsets)
            values[name] = value
            uuid = header.grid_uuid
    return values, uuid, dict(offsets)
