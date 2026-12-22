"""``mblm setup``: prepare the runtime directory of a glacier.

Creates the directory tree, copies ``glacier.yml`` into it and stores the
elevation bands as ``static/elevation_bands.nc``. Where the bands come
from is ``elevation_bands.source``: the glacier's preprocessed OGGM
directory, fetched from the OGGM data server into ``static/oggm/`` or
taken from ``path`` (``oggm_cluster``: binned here, ``oggm``: OGGM's own
table), or a ready bands file (``source: file`` with ``path``, or
``--bands``): a netCDF written by :meth:`ElevationBands.save` or an OGGM
``elevation_band_flowline.csv``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from ..config import GlacierConfig
from ..glacier.elevation_bands import ElevationBands
from ..glacier.sources import (
    bands_from_gdir,
    bands_from_gdir_table,
    fetch_prepro_gdir,
)
from ..io.atomic import write_text
from ..io.backups import rotate_old
from ..paths import GlacierPaths
from .context import GlacierContext

logger = logging.getLogger(__name__)


@dataclass
class SetupReport:
    root: Path
    created: list[Path] = field(default_factory=list)
    config_copied: bool = False
    bands: str = ""

    def summary(self) -> str:
        lines = [f"{self.root}"]
        lines.append(f"  directories created: {len(self.created)}")
        lines.append(
            "  glacier.yml: " + ("copied" if self.config_copied else "unchanged")
        )
        lines.append(f"  elevation bands: {self.bands}")
        return "\n".join(lines)


def load_bands_file(path: str | Path, *, band_height: float) -> ElevationBands:
    """Bands from a netCDF (``ElevationBands.save``) or an OGGM csv table."""
    path = Path(path)
    if path.suffix.lower() == ".csv":
        return ElevationBands.from_oggm_table(
            path, band_height=band_height, source=f"file:{path.name}"
        )
    bands = ElevationBands.load(path)
    if bands.band_height != band_height:
        logger.warning(
            "bands file %s has band_height %g, configuration says %g",
            path,
            bands.band_height,
            band_height,
        )
    return bands


def obtain_bands(
    config: GlacierConfig,
    paths: GlacierPaths,
    *,
    bands_file: str | Path | None = None,
    refetch: bool = False,
) -> ElevationBands:
    """Bands as ``elevation_bands`` of the configuration prescribes.

    ``bands_file`` wins over the configuration. For ``oggm_cluster`` and
    ``oggm`` the OGGM directory is ``elevation_bands.path`` if set, else
    fetched into ``static/oggm/`` (once; ``refetch`` downloads again).
    """
    settings = config.elevation_bands
    if bands_file is not None:
        return load_bands_file(bands_file, band_height=settings.band_height)
    if settings.source == "file":
        assert settings.path is not None  # guaranteed by the config validation
        return load_bands_file(settings.path, band_height=settings.band_height)
    if settings.path is not None:
        gdir = Path(settings.path)
    else:
        gdir = fetch_prepro_gdir(
            settings.rgi_id or config.id,
            paths.oggm_dir,
            base_url=settings.url,
            border=settings.border,
            level=settings.level,
            force=refetch,
        )
    if settings.source == "oggm":
        return bands_from_gdir_table(gdir, band_height=settings.band_height)
    return bands_from_gdir(gdir, band_height=settings.band_height)


def setup_glacier(
    config_path: str | Path,
    data_dir: str | Path | None = None,
    *,
    bands_file: str | Path | None = None,
    force: bool = False,
    refetch: bool = False,
) -> tuple[GlacierContext, SetupReport]:
    """Create the runtime directory of the glacier described by ``config_path``.

    ``bands_file`` overrides the configuration; an existing bands file in
    ``static/`` is kept unless ``force``; ``refetch`` downloads the OGGM
    directory again (and implies ``force``).
    """
    config_path = Path(config_path)
    config = GlacierConfig.from_yaml(config_path)
    paths = GlacierPaths.for_config(config, data_dir)
    report = SetupReport(paths.root)
    report.created = paths.ensure(config)
    if not paths.default_output_dir.exists():
        paths.default_output_dir.mkdir(parents=True)
        report.created.append(paths.default_output_dir)

    # the configuration travels with the data
    text = config_path.read_text(encoding="utf-8")
    target = paths.config_file
    if config_path.resolve() != target.resolve() and (
        not target.exists() or target.read_text(encoding="utf-8") != text
    ):
        rotate_old(target)
        write_text(target, text)
        report.config_copied = True

    # elevation bands
    bands_target = paths.elevation_bands_file
    if bands_target.exists() and not (force or refetch):
        report.bands = f"kept existing {bands_target.name}"
    else:
        bands = obtain_bands(config, paths, bands_file=bands_file, refetch=refetch)
        rotate_old(bands_target)
        bands.save(bands_target)
        report.bands = (
            f"{bands.n} bands, {bands.total_area / 1e6:.2f} km2, "
            f"{bands.band_height:g} m; {bands.source}"
        )
    logger.info("setup of %s done:\n%s", config.id, report.summary())
    return GlacierContext(config, paths, config_path=target), report
