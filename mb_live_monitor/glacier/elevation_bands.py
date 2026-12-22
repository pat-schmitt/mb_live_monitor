"""Elevation bands of a glacier.

The glacier is split into bands of fixed height (default 30 m), following
the binning of OGGM's elevation-band flowlines (``oggm.core.centerlines.
elevation_band_flowline``, Huss & Farinotti 2012 / Werder et al. 2019):
bin edges are multiples of the band height covering the whole elevation
range, a pixel belongs to the bin ``[lower, upper)``, empty bins are
dropped, and the representative height of a band is the mean elevation of
its pixels (``bin_elevation`` in OGGM's table is the bin centre). Each band
has an area; the specific mass balance of the glacier is the area-weighted
mean of the band values. Bands are static for now; updating them (e.g.
once a year from a dynamical model) only means writing a new
``static/elevation_bands.nc``.

Computed on the same DEM and glacier mask (``topo_smoothed`` and
``glacier_mask`` of an OGGM glacier directory) the bands are identical to
OGGM's ``elevation_band_flowline.csv``; ``tests/test_glacier_bands.py``
checks this against a stored OGGM table of Hintereisferner.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from ..exceptions import DataFileError
from ..io.atomic import atomic_replace

BAND = "band"


def nice_edges(zmin: float, zmax: float, band_height: float) -> np.ndarray:
    """Bin edges as multiples of ``band_height`` covering ``[zmin, zmax]``.

    Same rule as OGGM (``utils.nicenumber``): the lowest edge is the largest
    multiple <= ``zmin``, the highest edge the smallest multiple > ``zmax``,
    so the top pixel always falls into a half-open bin ``[lower, upper)``.
    """
    lower = np.floor(zmin / band_height) * band_height
    upper = (np.floor(zmax / band_height) + 1) * band_height
    return np.arange(lower, upper + band_height / 2, band_height)


@dataclass(frozen=True)
class ElevationBands:
    """Band heights (m, ascending) and areas (m2)."""

    height: np.ndarray
    area: np.ndarray
    band_height: float
    source: str = ""
    #: what ``height`` is: the mean elevation of the band's pixels (OGGM's
    #: ``mean_elevation``) or the bin centre
    representative: str = "mean"

    def __post_init__(self) -> None:
        height = np.asarray(self.height, dtype="float64")
        area = np.asarray(self.area, dtype="float64")
        object.__setattr__(self, "height", height)
        object.__setattr__(self, "area", area)
        if height.ndim != 1 or height.shape != area.shape:
            raise ValueError("height and area must be 1-D arrays of the same length")
        if height.size == 0:
            raise ValueError("at least one band is required")
        if not np.all(np.diff(height) > 0):
            raise ValueError("band heights must be strictly increasing")
        if np.any(area <= 0) or not np.all(np.isfinite(area)):
            raise ValueError("band areas must be positive and finite")
        if self.band_height <= 0:
            raise ValueError("band_height must be positive")
        if self.representative not in ("mean", "centre"):
            raise ValueError("representative must be 'mean' or 'centre'")

    @property
    def n(self) -> int:
        return int(self.height.size)

    @property
    def total_area(self) -> float:
        return float(self.area.sum())

    @property
    def weights(self) -> np.ndarray:
        return self.area / self.total_area

    def specific(self, values: np.ndarray) -> np.ndarray:
        """Area-weighted mean over the last axis (the band axis)."""
        values = np.asarray(values, dtype="float64")
        if values.shape[-1] != self.n:
            raise ValueError(
                f"last axis has {values.shape[-1]} bands, expected {self.n}"
            )
        return values @ self.weights

    # --------------------------------------------------------------- files

    def to_dataset(self) -> xr.Dataset:
        return xr.Dataset(
            {
                "height": (
                    BAND,
                    self.height,
                    {"units": "m", "long_name": f"band height ({self.representative})"},
                ),
                "area": (BAND, self.area, {"units": "m2", "long_name": "band area"}),
            },
            coords={BAND: np.arange(self.n)},
            attrs={
                "band_height": float(self.band_height),
                "total_area": self.total_area,
                "source": self.source,
                "representative": self.representative,
            },
        )

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        with atomic_replace(path) as tmp:
            self.to_dataset().to_netcdf(tmp)
        return path

    @classmethod
    def from_dataset(cls, ds: xr.Dataset) -> ElevationBands:
        try:
            return cls(
                ds["height"].values,
                ds["area"].values,
                float(ds.attrs["band_height"]),
                str(ds.attrs.get("source", "")),
                str(ds.attrs.get("representative", "mean")),
            )
        except (KeyError, ValueError) as exc:
            raise DataFileError(f"not a valid elevation bands dataset: {exc}") from exc

    @classmethod
    def load(cls, path: str | Path) -> ElevationBands:
        path = Path(path)
        if not path.is_file():
            raise DataFileError(f"Elevation bands file not found: {path}")
        try:
            with xr.open_dataset(path) as ds:
                return cls.from_dataset(ds.load())
        except (OSError, ValueError) as exc:
            raise DataFileError(f"Could not open {path}: {exc}") from exc

    @classmethod
    def from_oggm_table(
        cls,
        table: pd.DataFrame | str | Path,
        *,
        band_height: float = 30.0,
        source: str = "",
    ) -> ElevationBands:
        """Bands from OGGM's ``elevation_band_flowline.csv`` (path or DataFrame).

        Uses ``mean_elevation`` as the band height and ``area`` (m2). OGGM
        orders the table from the top of the glacier down; here it is
        sorted ascending. ``band_height`` must be the
        ``elevation_band_flowline_binsize`` the table was made with (OGGM
        default 30 m).
        """
        if not isinstance(table, pd.DataFrame):
            path = Path(table)
            if not path.is_file():
                raise DataFileError(f"OGGM elevation band table not found: {path}")
            try:
                table = pd.read_csv(path)
            except (OSError, ValueError) as exc:
                raise DataFileError(f"Could not read {path}: {exc}") from exc
        needed = ["mean_elevation", "area"]
        missing = [c for c in needed if c not in table.columns]
        if missing:
            raise DataFileError(f"OGGM elevation band table lacks columns {missing}")
        table = table.dropna(subset=needed).sort_values("mean_elevation")
        try:
            return cls(
                table["mean_elevation"].to_numpy(dtype="float64"),
                table["area"].to_numpy(dtype="float64"),
                float(band_height),
                source,
                "mean",
            )
        except ValueError as exc:
            raise DataFileError(
                f"not a valid OGGM elevation band table: {exc}"
            ) from exc


def bands_from_dem(
    dem: np.ndarray,
    mask: np.ndarray,
    dx: float,
    *,
    band_height: float = 30.0,
    source: str = "",
    representative: str = "mean",
) -> ElevationBands:
    """Compute elevation bands from a DEM and a glacier mask, as OGGM does.

    Parameters
    ----------
    dem : 2-D array
        Surface elevation (m) on a regular grid (OGGM: ``topo_smoothed``).
    mask : 2-D bool array
        True where the glacier is (OGGM: ``glacier_mask == 1``).
    dx : float
        Grid spacing (m); every pixel has the area ``dx**2``.
    band_height : float
        Height of a band (m). Bin edges are multiples of ``band_height``
        (:func:`nice_edges`); a pixel belongs to ``[lower, upper)``.
    source : str
        Free text stored with the bands (provenance of DEM and outline).
    representative : str
        ``"mean"``: band height = mean elevation of the band's pixels
        (OGGM's ``mean_elevation``, default); ``"centre"``: bin centre
        (OGGM's ``bin_elevation``).

    Empty bands are dropped, so the result may have fewer bands than the
    elevation range divided by ``band_height``.
    """
    dem = np.asarray(dem, dtype="float64")
    mask = np.asarray(mask, dtype=bool)
    if dem.shape != mask.shape:
        raise ValueError("dem and mask must have the same shape")
    if band_height <= 0 or dx <= 0:
        raise ValueError("band_height and dx must be positive")
    if representative not in ("mean", "centre"):
        raise ValueError("representative must be 'mean' or 'centre'")
    z = dem[mask]
    z = z[np.isfinite(z)]
    if z.size == 0:
        raise ValueError("no valid DEM values inside the mask")
    edges = nice_edges(float(z.min()), float(z.max()), band_height)
    n_bins = len(edges) - 1
    index = np.clip(np.digitize(z, edges) - 1, 0, n_bins - 1)
    counts = np.bincount(index, minlength=n_bins)[:n_bins]
    keep = counts > 0
    if representative == "mean":
        sums = np.bincount(index, weights=z, minlength=n_bins)[:n_bins]
        height = sums[keep] / counts[keep]
    else:
        height = ((edges[:-1] + edges[1:]) / 2)[keep]
    return ElevationBands(
        height,
        counts[keep] * float(dx) ** 2,
        float(band_height),
        source,
        representative,
    )
