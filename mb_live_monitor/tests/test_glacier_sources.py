"""Tests for the fetch of OGGM's preprocessed directories.

A fake data server is a directory tree served through ``file://`` URLs,
laid out like the OGGM cluster; the bundle holds a glacier directory made
from the stored Hintereisferner fixtures.
"""

from __future__ import annotations

import io
import json
import shutil
import tarfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from mb_live_monitor.cli import main
from mb_live_monitor.exceptions import ConfigError, DataFileError
from mb_live_monitor.glacier.elevation_bands import ElevationBands
from mb_live_monitor.glacier.sources import (
    DEFAULT_PREPRO_URL,
    bands_from_gdir,
    bands_from_gdir_table,
    bundle_urls,
    download,
    extract_member,
    fetch_prepro_gdir,
    grid_dx,
    provenance,
    rgi_version_dir,
    unpack_gdir,
)
from mb_live_monitor.pipeline.setup import setup_glacier
from mb_live_monitor.tests import dummies  # noqa: F401

HEF = "RGI60-11.00897"


def _gdir_archive(
    data_dir: Path, rgi_id: str = HEF, *, with_table: bool = True
) -> bytes:
    """``<rgi_id>.tar.gz`` with gridded_data.nc, glacier_grid.json (+ band table)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        tar.add(data_dir / "hef_oggm_grid.nc", arcname=f"{rgi_id}/gridded_data.nc")
        grid = json.dumps({"proj": "+proj=utm +zone=32", "dxdy": [50.0, -50.0]})
        info = tarfile.TarInfo(f"{rgi_id}/glacier_grid.json")
        info.size = len(grid)
        tar.addfile(info, io.BytesIO(grid.encode()))
        if with_table:
            tar.add(
                data_dir / "hef_oggm_elevation_bands.csv",
                arcname=f"{rgi_id}/elevation_band_flowline.csv",
            )
    return buf.getvalue()


def _bundle(path: Path, members: dict[str, bytes]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


@pytest.fixture
def server(tmp_path, data_dir):
    """A fake OGGM data server: base URL (file://) with the 1000-bundle of HEF."""
    root = tmp_path / "server"
    archive = _gdir_archive(data_dir)
    _bundle(
        root / "RGI62" / "b_080" / "L3" / "RGI60-11" / "RGI60-11.00.tar",
        {
            "RGI60-11.00/RGI60-11.00001.tar.gz": b"other glacier",
            f"RGI60-11.00/{HEF}.tar.gz": archive,
        },
    )
    return root.as_uri() + "/"


# ------------------------------------------------------------------- URLs


def test_rgi_version_and_urls():
    assert rgi_version_dir(HEF) == "RGI62"
    assert rgi_version_dir("RGI2000-v7.0-G-11-00897") == "RGI70G"
    assert rgi_version_dir("RGI2000-v7.0-C-11-00897") == "RGI70C"
    for bad in ["RGI60-11.897", "hef", "RGI2000-v7.0-X-11-00897"]:
        with pytest.raises(ConfigError, match="neither"):
            rgi_version_dir(bad)
    urls = bundle_urls(HEF)
    assert urls == [
        DEFAULT_PREPRO_URL + "RGI62/b_080/L3/RGI60-11/RGI60-11.008.tar",
        DEFAULT_PREPRO_URL + "RGI62/b_080/L3/RGI60-11/RGI60-11.00.tar",
    ]
    assert bundle_urls(
        "RGI2000-v7.0-G-11-00897", base_url="https://x.org/set", border=160, level=5
    ) == [
        "https://x.org/set/RGI70G/b_160/L5/RGI2000-v7.0-G-11/RGI2000-v7.0-G-11.008.tar",
        "https://x.org/set/RGI70G/b_160/L5/RGI2000-v7.0-G-11/RGI2000-v7.0-G-11-00.tar",
    ]


# --------------------------------------------------------------- download


def test_download_and_extract(tmp_path, server):
    url = server + "RGI62/b_080/L3/RGI60-11/RGI60-11.00.tar"
    dest = tmp_path / "bundle.tar"
    assert download(url, dest) is True and tarfile.is_tarfile(dest)
    assert download(server + "RGI62/b_080/L3/RGI60-11/RGI60-11.008.tar", dest) is False
    assert dest.exists()  # a failed download leaves the previous file alone
    with pytest.raises(DataFileError, match="download of"):
        download("file:///dev/null/not/possible", tmp_path / "x")

    archive = tmp_path / f"{HEF}.tar.gz"
    assert extract_member(dest, HEF, archive) == f"RGI60-11.00/{HEF}.tar.gz"
    with pytest.raises(DataFileError, match="is not in bundle"):
        extract_member(dest, "RGI60-11.00002", archive)
    corrupt = tmp_path / "corrupt.tar"
    corrupt.write_bytes(b"definitely not a tar file" * 50)
    with pytest.raises(DataFileError, match="cannot read bundle"):
        extract_member(corrupt, HEF, archive)

    gdir = unpack_gdir(archive, tmp_path / "gdirs" / HEF)
    assert (gdir / "gridded_data.nc").is_file() and grid_dx(gdir) == 50.0
    # unpacking again keeps the previous directory
    unpack_gdir(archive, gdir)
    assert (tmp_path / "gdirs" / f"{HEF}_old" / "gridded_data.nc").is_file()
    # archives without the directory or unreadable ones
    wrong = tmp_path / "wrong.tar.gz"
    with tarfile.open(wrong, "w:gz") as tar:
        info = tarfile.TarInfo("README")
        info.size = 2
        tar.addfile(info, io.BytesIO(b"hi"))
    with pytest.raises(DataFileError, match="holds no"):
        unpack_gdir(wrong, tmp_path / "gdirs" / "nope")
    with pytest.raises(DataFileError, match="cannot unpack"):
        unpack_gdir(corrupt, tmp_path / "gdirs" / "nope2")
    assert not (tmp_path / "gdirs" / "nope").exists()


def test_fetch_prepro_gdir(tmp_path, server, data_dir, monkeypatch, caplog):
    dest = tmp_path / "static" / "oggm"
    gdir = fetch_prepro_gdir(HEF, dest, base_url=server)
    assert gdir == dest / HEF and (gdir / "gridded_data.nc").is_file()
    assert (dest / f"{HEF}.tar.gz").is_file()
    assert not list(dest.glob("*.tar"))  # bundle deleted
    prov = provenance(gdir)
    assert prov["url"].endswith("RGI60-11.00.tar") and prov["rgi_id"] == HEF
    assert prov["level"] == 3 and prov["border"] == 80 and prov["fetched"]

    # second call: nothing downloaded
    monkeypatch.setattr(
        "mb_live_monitor.glacier.sources.download",
        lambda *a, **k: pytest.fail("download called although the directory exists"),
    )
    assert fetch_prepro_gdir(HEF, dest, base_url=server) == gdir
    monkeypatch.undo()
    # force: fetched again, previous kept
    fetch_prepro_gdir(HEF, dest, base_url=server, force=True, keep_bundle=True)
    assert (dest / f"{HEF}_old").is_dir() and (dest / "RGI60-11.00.tar").is_file()

    # a glacier missing from its bundle, and one whose bundle does not exist
    with pytest.raises(DataFileError, match="is not in bundle"):
        fetch_prepro_gdir("RGI60-11.00002", dest, base_url=server)
    with pytest.raises(DataFileError, match="RGI60-11.01.tar"):
        fetch_prepro_gdir("RGI60-11.01000", dest, base_url=server)
    assert provenance(tmp_path) == {}


# ------------------------------------------------------------------ bands


def test_bands_from_gdir(tmp_path, server, data_dir):
    gdir = fetch_prepro_gdir(HEF, tmp_path / "oggm", base_url=server)
    table = pd.read_csv(data_dir / "hef_oggm_elevation_bands.csv")
    bands = bands_from_gdir(gdir)
    assert bands.n == 41
    np.testing.assert_array_equal(bands.area, table["area"].values)
    assert bands.source.startswith(f"OGGM glacier directory {HEF} (gridded_data.nc)")
    assert "RGI60-11.00.tar" in bands.source
    coarse = bands_from_gdir(gdir, band_height=100.0)
    assert coarse.n < bands.n and coarse.total_area == bands.total_area

    from_table = bands_from_gdir_table(gdir, band_height=100.0)  # table wins: 30 m
    assert from_table.band_height == 30.0 and from_table.n == 41
    np.testing.assert_allclose(from_table.height, bands.height, atol=1e-2)
    assert "elevation_band_flowline.csv" in from_table.source

    # failure paths
    with pytest.raises(DataFileError, match="not an OGGM glacier directory"):
        bands_from_gdir(tmp_path)
    (gdir / "elevation_band_flowline.csv").unlink()
    with pytest.raises(DataFileError, match="holds no"):
        bands_from_gdir_table(gdir)
    (gdir / "glacier_grid.json").write_text("{}")
    with pytest.raises(DataFileError, match="grid spacing"):
        bands_from_gdir(gdir)
    (gdir / "glacier_grid.json").write_text('{"dxdy": [0, 0]}')
    with pytest.raises(DataFileError, match="invalid grid spacing"):
        bands_from_gdir(gdir)
    (gdir / "gridded_data.nc").write_bytes(b"broken")
    with pytest.raises(DataFileError, match="cannot read"):
        bands_from_gdir(gdir)


# ------------------------------------------------------------------ setup


def _config_file(tmp_path, minimal_config, **elevation_bands):
    minimal_config["id"] = HEF
    minimal_config["forcing"] = {"dummy_source": {}}
    minimal_config["runs"] = [{"model": "dummy_model", "forcing": "dummy_source"}]
    minimal_config["elevation_bands"] = elevation_bands
    path = tmp_path / "conf" / "glacier.yml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(minimal_config))
    return path


def test_setup_fetches_from_the_cluster(tmp_path, server, minimal_config, capsys):
    cfg = _config_file(tmp_path, minimal_config, source="oggm_cluster", url=server)
    data = tmp_path / "data"
    ctx, report = setup_glacier(cfg, data)
    assert ctx.bands.n == 41 and "41 bands" in report.bands
    assert (ctx.paths.oggm_dir / HEF / "gridded_data.nc").is_file()
    assert "RGI60-11.00.tar" in ctx.bands.source
    # kept on the second run; --force recomputes without a download
    ctx, report = setup_glacier(cfg, data)
    assert report.bands.startswith("kept")
    shutil.rmtree(tmp_path / "server")
    ctx, report = setup_glacier(cfg, data, force=True)
    assert "41 bands" in report.bands
    assert (ctx.paths.static_dir / "elevation_bands_old.nc").is_file()
    # --refetch needs the server
    with pytest.raises(DataFileError, match="no preprocessed"):
        setup_glacier(cfg, data, refetch=True)

    # source oggm: OGGM's table from the same directory, no download
    cfg2 = _config_file(
        tmp_path, minimal_config, source="oggm", url=server, band_height=50
    )
    ctx, report = setup_glacier(cfg2, data, force=True)
    assert (
        ctx.bands.band_height == 30.0 and "elevation_band_flowline" in ctx.bands.source
    )

    # a local OGGM directory via path, under another RGI id
    local = tmp_path / "local_gdir"
    shutil.copytree(ctx.paths.oggm_dir / HEF, local)
    (local / "provenance.json").unlink()  # a directory made elsewhere
    cfg3 = _config_file(
        tmp_path, minimal_config, source="oggm_cluster", path=str(local)
    )
    ctx, report = setup_glacier(cfg3, tmp_path / "data3")
    assert ctx.bands.n == 41 and "local copy" in ctx.bands.source
    assert not (ctx.paths.oggm_dir / HEF).exists()  # nothing fetched

    # CLI
    args = [str(cfg3), "--data-dir", str(tmp_path / "data4")]
    assert main(["setup", *args]) == 0
    assert "41 bands" in capsys.readouterr().out
    cfg4 = _config_file(tmp_path, minimal_config, source="oggm_cluster", url=server)
    assert main(["setup", str(cfg4), "--data-dir", str(tmp_path / "data5")]) == 1
    assert "no preprocessed OGGM directory" in capsys.readouterr().err


# ---------------------------------------------------------------- network


@pytest.mark.network
def test_fetch_hef_from_the_real_cluster(tmp_path, data_dir):
    """Download Hintereisferner from the OGGM cluster (a few hundred MB)."""
    gdir = fetch_prepro_gdir(HEF, tmp_path / "oggm")
    bands = bands_from_gdir(gdir)
    table = ElevationBands.from_oggm_table(data_dir / "hef_oggm_elevation_bands.csv")
    ours = bands_from_gdir_table(gdir)
    assert bands.n == ours.n == table.n == 41
    np.testing.assert_array_equal(bands.area, ours.area)
    np.testing.assert_allclose(bands.height, ours.height, atol=1e-2)
    assert provenance(gdir)["url"].startswith(DEFAULT_PREPRO_URL)
