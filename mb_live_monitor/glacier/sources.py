"""Static glacier data from OGGM's preprocessed directories.

OGGM publishes a preprocessed glacier directory for every RGI glacier on
its data server (``cluster.klima.uni-bremen.de``). Among other files it
holds the smoothed DEM and the glacier mask on OGGM's local grid
(``gridded_data.nc`` + ``glacier_grid.json``) and OGGM's own band table
(``elevation_band_flowline.csv``), which is all the monitor needs for its
elevation bands; no OGGM installation is required to use them.

The directories are packed in bundles of 100 or 1000 glaciers per RGI
region (``<region>/<region>.<nnn>.tar`` or ``<region>/<region>.<nn>.tar``
below ``<base url>/RGI<version>/b_<border>/L<level>/``). Fetching a glacier
downloads its bundle once (a few hundred MB for the 1000-glacier bundles),
extracts the glacier's own ``<rgi id>.tar.gz`` (about half a MB), unpacks it
into ``static/oggm/<rgi id>/`` and deletes the bundle. The archive stays
next to the directory, a ``provenance.json`` records the URL and the date.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import tarfile
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath

import pandas as pd
import xarray as xr

from ..exceptions import ConfigError, DataFileError
from ..io.atomic import atomic_replace, write_json
from ..io.timeseries import utc_now
from .elevation_bands import ElevationBands, bands_from_dem

logger = logging.getLogger(__name__)

#: OGGM's current default set of preprocessed directories (RGI 6)
DEFAULT_PREPRO_URL = (
    "https://cluster.klima.uni-bremen.de/~oggm/gdirs/oggm_v1.6/"
    "L3-L5_files/2025.6/elev_bands/W5E5/per_glacier_spinup/"
)
GRIDDED_DATA = "gridded_data.nc"
GLACIER_GRID = "glacier_grid.json"
BANDS_TABLE = "elevation_band_flowline.csv"
PROVENANCE = "provenance.json"
USER_AGENT = "mb_live_monitor"

_RGI6 = re.compile(r"^RGI60-\d{2}\.\d{5}$")
_RGI7 = re.compile(r"^RGI2000-v7\.0-([GC])-\d{2}-\d{5}$")


# ------------------------------------------------------------------- URLs


def rgi_version_dir(rgi_id: str) -> str:
    """Directory name of the RGI version on the server (``RGI62``, ``RGI70G``)."""
    if _RGI6.match(rgi_id):
        return "RGI62"
    match = _RGI7.match(rgi_id)
    if match:
        return f"RGI70{match.group(1)}"
    raise ConfigError(
        f"{rgi_id!r} is neither an RGI 6 id (RGI60-11.00897) nor an RGI 7 id "
        "(RGI2000-v7.0-G-11-00897)"
    )


def bundle_urls(
    rgi_id: str, *, base_url: str | None = None, border: int = 80, level: int = 3
) -> list[str]:
    """URLs of the bundles that may hold ``rgi_id``: 100-glacier, then 1000-glacier."""
    base = (base_url or DEFAULT_PREPRO_URL).rstrip("/") + "/"
    prefix = f"{base}{rgi_version_dir(rgi_id)}/b_{int(border):03d}/L{int(level)}/"
    region = rgi_id[:-6]  # RGI60-11 / RGI2000-v7.0-G-11
    new_bundle = f"{region}.{rgi_id[-5:-2]}"  # RGI60-11.008
    old_bundle = rgi_id[:-3]  # RGI60-11.00
    return [f"{prefix}{region}/{new_bundle}.tar", f"{prefix}{region}/{old_bundle}.tar"]


# --------------------------------------------------------------- download


def download(url: str, dest: str | Path, *, timeout: float = 600.0) -> bool:
    """Stream ``url`` into ``dest`` atomically; False if the URL does not exist."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            with atomic_replace(dest) as tmp, open(tmp, "wb") as fh:
                shutil.copyfileobj(response, fh, 1 << 20)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise DataFileError(f"download of {url} failed: HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, FileNotFoundError):
            return False
        raise DataFileError(f"download of {url} failed: {exc.reason}") from exc
    except OSError as exc:
        raise DataFileError(f"download of {url} failed: {exc}") from exc
    return True


def extract_member(bundle: str | Path, rgi_id: str, dest: str | Path) -> str:
    """Copy ``<rgi_id>.tar.gz`` out of a bundle into ``dest``; return the member."""
    bundle, wanted = Path(bundle), f"{rgi_id}.tar.gz"
    try:
        with tarfile.open(bundle) as tar:
            for member in tar:
                if member.isfile() and PurePosixPath(member.name).name == wanted:
                    source = tar.extractfile(member)
                    assert source is not None
                    with atomic_replace(dest) as tmp, open(tmp, "wb") as fh:
                        shutil.copyfileobj(source, fh)
                    return member.name
    except (tarfile.TarError, OSError) as exc:
        raise DataFileError(f"cannot read bundle {bundle.name}: {exc}") from exc
    raise DataFileError(f"{wanted} is not in bundle {bundle.name}")


def unpack_gdir(archive: str | Path, gdir: str | Path) -> Path:
    """Unpack ``<rgi id>.tar.gz`` into ``gdir`` (temp directory, then rename).

    An existing ``gdir`` is kept as ``<name>_old``.
    """
    archive, gdir = Path(archive), Path(gdir)
    tmp_dir = gdir.with_name(gdir.name + ".tmp")
    shutil.rmtree(tmp_dir, ignore_errors=True)
    try:
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(tmp_dir, filter="data")
    except (tarfile.TarError, OSError, ValueError) as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise DataFileError(f"cannot unpack {archive.name}: {exc}") from exc
    inner = tmp_dir / gdir.name
    if not (inner / GRIDDED_DATA).is_file():
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise DataFileError(f"{archive.name} holds no {gdir.name}/{GRIDDED_DATA}")
    if gdir.exists():
        old = gdir.with_name(gdir.name + "_old")
        shutil.rmtree(old, ignore_errors=True)
        gdir.rename(old)
    inner.rename(gdir)
    shutil.rmtree(tmp_dir, ignore_errors=True)
    return gdir


def fetch_prepro_gdir(
    rgi_id: str,
    dest_dir: str | Path,
    *,
    base_url: str | None = None,
    border: int = 80,
    level: int = 3,
    force: bool = False,
    keep_bundle: bool = False,
    timeout: float = 600.0,
) -> Path:
    """Return ``<dest_dir>/<rgi_id>``, fetching the preprocessed directory if needed.

    A directory that already holds ``gridded_data.nc`` is reused unless
    ``force``. The bundle is deleted after the glacier's archive has been
    extracted unless ``keep_bundle``.
    """
    dest_dir = Path(dest_dir)
    gdir = dest_dir / rgi_id
    if (gdir / GRIDDED_DATA).is_file() and not force:
        logger.info("%s: using the existing OGGM directory %s", rgi_id, gdir)
        return gdir
    urls = bundle_urls(rgi_id, base_url=base_url, border=border, level=level)
    dest_dir.mkdir(parents=True, exist_ok=True)
    archive = dest_dir / f"{rgi_id}.tar.gz"
    used = member = None
    for url in urls:
        bundle = dest_dir / PurePosixPath(url).name
        logger.info("%s: downloading %s", rgi_id, url)
        if not download(url, bundle, timeout=timeout):
            logger.info("%s: not found: %s", rgi_id, url)
            continue
        try:
            member = extract_member(bundle, rgi_id, archive)
        finally:
            if not keep_bundle:
                bundle.unlink(missing_ok=True)
        used = url
        break
    if used is None:
        raise DataFileError(
            f"no preprocessed OGGM directory for {rgi_id} at {urls[0]} or {urls[1]}"
        )
    unpack_gdir(archive, gdir)
    write_json(
        gdir / PROVENANCE,
        {
            "rgi_id": rgi_id,
            "url": used,
            "member": member,
            "border": int(border),
            "level": int(level),
            "fetched": utc_now().isoformat(timespec="seconds"),
        },
    )
    logger.info("%s: OGGM directory unpacked to %s", rgi_id, gdir)
    return gdir


# ------------------------------------------------------------------ bands


def provenance(gdir: str | Path) -> dict:
    """Content of ``provenance.json`` (empty for a directory not fetched here)."""
    path = Path(gdir) / PROVENANCE
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _source(gdir: Path, file: str) -> str:
    url = provenance(gdir).get("url", "local copy")
    return f"OGGM glacier directory {gdir.name} ({file}), {url}"


def grid_dx(gdir: str | Path) -> float:
    """Grid spacing (m) from ``glacier_grid.json``."""
    path = Path(gdir) / GLACIER_GRID
    try:
        grid = json.loads(path.read_text(encoding="utf-8"))
        dx = abs(float(grid["dxdy"][0]))
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise DataFileError(f"cannot read the grid spacing from {path}: {exc}") from exc
    if dx <= 0:
        raise DataFileError(f"invalid grid spacing {dx} in {path}")
    return dx


def bands_from_gdir(gdir: str | Path, *, band_height: float = 30.0) -> ElevationBands:
    """Bands binned here from ``gridded_data.nc`` (DEM and glacier mask)."""
    gdir = Path(gdir)
    gridded = gdir / GRIDDED_DATA
    if not gridded.is_file():
        raise DataFileError(
            f"not an OGGM glacier directory (no {GRIDDED_DATA}): {gdir}"
        )
    try:
        with xr.open_dataset(gridded) as ds:
            topo = ds["topo_smoothed"].values
            mask = ds["glacier_mask"].values == 1
    except (OSError, KeyError, ValueError) as exc:
        raise DataFileError(f"cannot read {gridded}: {exc}") from exc
    try:
        return bands_from_dem(
            topo,
            mask,
            grid_dx(gdir),
            band_height=band_height,
            source=_source(gdir, GRIDDED_DATA),
        )
    except ValueError as exc:
        raise DataFileError(f"{gridded}: {exc}") from exc


def bands_from_gdir_table(
    gdir: str | Path, *, band_height: float = 30.0
) -> ElevationBands:
    """OGGM's own bands from ``elevation_band_flowline.csv``.

    The table's bin size (spacing of ``bin_elevation``) wins over
    ``band_height``; a difference is logged.
    """
    gdir = Path(gdir)
    path = gdir / BANDS_TABLE
    if not path.is_file():
        raise DataFileError(f"{gdir} holds no {BANDS_TABLE}")
    try:
        table = pd.read_csv(path)
    except (OSError, ValueError) as exc:
        raise DataFileError(f"cannot read {path}: {exc}") from exc
    binsize = band_height
    if "bin_elevation" in table.columns and len(table) > 1:
        steps = table["bin_elevation"].sort_values().diff().dropna()
        steps = steps[steps > 0]
        if not steps.empty:
            binsize = float(steps.min())
    if binsize != band_height:
        logger.warning(
            "%s was made with %g m bands, configuration says %g m; using %g m",
            path.name,
            binsize,
            band_height,
            binsize,
        )
    return ElevationBands.from_oggm_table(
        table, band_height=binsize, source=_source(gdir, BANDS_TABLE)
    )
