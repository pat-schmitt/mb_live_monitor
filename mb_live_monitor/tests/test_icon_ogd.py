"""The ``icon_ogd`` source against a fake OGD server, and its GRIB2 reader."""

from __future__ import annotations

import json
import logging

import numpy as np
import pandas as pd
import pytest
import xarray as xr

import mb_live_monitor.forcing.icon_ogd.source as src_mod
from mb_live_monitor.config import ForcingConfig
from mb_live_monitor.exceptions import ForcingError
from mb_live_monitor.forcing.fill import MISSING, SOURCE, flag_name
from mb_live_monitor.forcing.height import DEFAULT_GRADIENTS, hurs_from_dewpoint
from mb_live_monitor.forcing.icon_ogd import grib2, ogd
from mb_live_monitor.forcing.icon_ogd.grid import GridCache, NativeGrid, haversine_m
from mb_live_monitor.forcing.icon_ogd.source import (
    IconOgdSource,
    assign_runs,
    interval_value,
)
from mb_live_monitor.forcing.registry import get_source
from mb_live_monitor.tests import icon_ogd_fixtures as fx

T = pd.Timestamp
RUN0, RUN3, RUN6 = T("2026-12-29T00:00"), T("2026-12-29T03:00"), T("2026-12-29T06:00")
N = fx.N_SIDE * fx.N_SIDE
TARGET = (46.7985, 10.7605)  # between the centres; nearest is cell 7 (46.80/10.76)


# ------------------------------------------------------------------ parser


def test_real_headers_parse_like_eccodes(data_dir):
    """Headers of real OGD messages (first kB) against what ecCodes said."""
    folder = data_dir / "icon_ogd"
    t2m = grib2.parse_header((folder / "t_2m_lead0.grib2.head").read_bytes())
    assert t2m.step_type == "instant" and t2m.start_hour == t2m.end_hour == 0
    assert (
        t2m.ref_time == T("2026-12-29T18:00") and t2m.level_type == "heightAboveGround"
    )
    assert t2m.level == 2 and t2m.n_points == 1147980 == t2m.n_values
    assert t2m.grid_uuid == "17643da2574959b644d254a3cd6e2bc0"
    assert t2m.bits_per_value == 16 and t2m.binary_scale == -11 and t2m.member == 0
    assert t2m.product_template == 1 and t2m.simple_packed
    assert t2m.message_length == 2296135 and t2m.centre == 215

    prec = grib2.parse_header((folder / "tot_prec_lead3.grib2.head").read_bytes())
    assert prec.step_type == "accum" and (prec.start_hour, prec.end_hour) == (0, 3)
    assert prec.product_template == 11 and prec.level_type == "surface"
    assert prec.valid_time == T("2026-12-29T21:00")

    asod = grib2.parse_header((folder / "asod_s_lead3.grib2.head").read_bytes())
    assert asod.step_type == "avg" and asod.bits_per_value == 0  # a constant field
    assert grib2.decode_values(asod, b"").tolist()[:2] == [0.0, 0.0]

    clct = grib2.parse_header((folder / "clct_lead1.grib2.head").read_bytes())
    # a corrupt total length must not send the scanner into a loop
    head = bytearray((folder / "clct_lead1.grib2.head").read_bytes())
    head[8:16] = (0).to_bytes(8, "big")
    with pytest.raises(grib2.Grib2Error, match="implausible message length"):
        grib2.parse_header(bytes(head))
    assert clct.step_type == "instant" and clct.end_hour == 1

    const = grib2.parse_header(
        (folder / "constants_first_message.grib2.head").read_bytes()
    )
    assert const.param == (1, 2, 0) and const.grid_uuid == t2m.grid_uuid


def test_header_errors(data_dir):
    with pytest.raises(grib2.Grib2Error, match="not a GRIB"):
        grib2.parse_header(b"xxxx" * 10)
    head = (data_dir / "icon_ogd" / "t_2m_lead0.grib2.head").read_bytes()
    assert not grib2.header_complete(head[:100])
    with pytest.raises(grib2.Grib2Error, match="ends before"):
        grib2.parse_header(head[:100])
    edition1 = bytearray(head)
    edition1[7] = 1
    with pytest.raises(grib2.Grib2Error, match="edition 1"):
        grib2.parse_header(bytes(edition1))


@pytest.mark.parametrize("bits", [16, 12, 8, 0])
def test_encoder_round_trip_and_cell_reads(bits):
    values = 250.0 + 7.5 * np.sin(np.arange(37) / 3.0)
    if bits == 0:
        values[:] = 3.25
    buf = fx.encode_message(
        values, field="TOT_PREC", ref_time=RUN3, lead=5, kind="accum", bits=bits
    )
    header = grib2.parse_header(buf)
    assert header.step_type == "accum" and header.end_hour == 5 and header.member == 0
    assert header.message_length == len(buf) and header.n_values == 37
    full = grib2.decode_values(header, buf[header.data_offset :])
    tol = 2.0**header.binary_scale if bits else 0
    assert np.allclose(full, values, atol=tol + 1e-6)
    for idx in (0, 1, 17, 36):
        start, n_bytes, bit = grib2.cell_byte_range(header, idx)
        value = grib2.cell_value(header, buf[start : start + n_bytes], bit)
        assert value == pytest.approx(full[idx], abs=1e-9)
    with pytest.raises(grib2.Grib2Error, match="outside"):
        grib2.cell_byte_range(header, 37)
    assert grib2.split_messages(buf + buf) == [(0, len(buf)), (len(buf), len(buf))]


def test_unpack_bits_general_and_fast_paths():
    raw = bytes([0b10110011, 0b01011100, 0b11110000])
    assert grib2.unpack_bits(raw, 4, 6).tolist() == [11, 3, 5, 12, 15, 0]
    assert grib2.unpack_bits(raw, 8, 3).tolist() == [179, 92, 240]
    assert grib2.unpack_bits(raw, 5, 2, first_bit=3).tolist() == [0b10011, 0b01011]
    with pytest.raises(grib2.Grib2Error, match="data bytes"):
        grib2.unpack_bits(raw, 16, 2)


# ------------------------------------------------------------- assignment


def test_assign_runs_prefers_the_newest_complete_run():
    hours = list(pd.date_range(RUN3, RUN3 + pd.Timedelta("4h"), freq="1h"))
    kinds = {"T_2M": "instant", "TOT_PREC": "accum"}
    available = {
        "T_2M": {(RUN0, lead) for lead in range(0, 9)}
        | {(RUN3, 0), (RUN3, 1), (RUN3, 2)},
        "TOT_PREC": {(RUN0, lead) for lead in range(0, 9)} | {(RUN3, 1), (RUN3, 2)},
    }
    got = assign_runs(hours, available, kinds)
    # hour 03: T_2M lead 0 and TOT_PREC lead 1 (lead 0 may be absent)
    assert got[RUN3] == RUN3 and got[RUN3 + pd.Timedelta("1h")] == RUN3
    # hour 05 needs TOT_PREC lead 3 of run 03, which is not there: run 00
    assert got[RUN3 + pd.Timedelta("2h")] == RUN0
    assert got[RUN3 + pd.Timedelta("4h")] == RUN0
    # nothing reaches an hour after lead 8 of run 00
    late = assign_runs([RUN0 + pd.Timedelta("9h")], available, kinds)
    assert late[RUN0 + pd.Timedelta("9h")] is None


def test_interval_value():
    hdr = grib2.parse_header(
        fx.encode_message(
            np.ones(4), field="TOT_PREC", ref_time=RUN0, lead=3, kind="accum"
        )
    )
    assert interval_value("accum", 2, (5.0, hdr), (3.5, hdr)) == 1.5
    assert interval_value("accum", 2, (3.0, hdr), (3.5, hdr)) == 0.0  # never negative
    assert interval_value("accum", 0, (0.7, hdr), None) == 0.7
    assert interval_value("avg", 2, (90.0, hdr), (60.0, hdr)) == pytest.approx(150.0)
    hourly = grib2.parse_header(
        fx.encode_message(
            np.ones(4), field="TOT_PREC", ref_time=RUN0, lead=3, kind="accum", start=2
        )
    )
    assert interval_value("accum", 2, (0.4, hourly), (99.0, hdr)) == 0.4
    odd = grib2.parse_header(
        fx.encode_message(
            np.ones(4), field="TOT_PREC", ref_time=RUN0, lead=3, kind="accum", start=1
        )
    )
    with pytest.raises(ForcingError, match="hourly value"):
        interval_value("accum", 2, (0.4, odd), None)


def test_parse_horizon_and_sessions():
    assert ogd.parse_horizon("P0DT03H00M00S") == 3
    assert ogd.parse_horizon("P1DT09H") == 33
    assert ogd.parse_horizon("PT30M") == 0.5
    with pytest.raises(ValueError):
        ogd.parse_horizon("3 hours")
    with pytest.raises(ForcingError, match="unknown collection"):
        ogd.OgdClient("icon-ch9")


# ---------------------------------------------------------------- server


@pytest.fixture
def server():
    ogd_server = fx.FakeOgd().start()
    clat, clon, hsurf = fx.small_grid()
    ogd_server.set_constants(clat, clon, hsurf)
    yield ogd_server
    ogd_server.stop()


@pytest.fixture
def quick_retries(monkeypatch):
    """No back-off between retries in the tests."""
    original = ogd.make_session

    def fast(**kwargs):
        kwargs.setdefault("backoff", 0.0)
        return original(**kwargs)

    monkeypatch.setattr(ogd, "make_session", fast)
    monkeypatch.setattr(src_mod, "make_session", fast)  # imported by name there


def _source(server, tmp_path, *, now, **options) -> IconOgdSource:
    options = {"api_url": server.api_url, "workers": 4, **options}
    source = IconOgdSource(ForcingConfig(options=options), cache_dir=tmp_path / "cache")
    source._now = lambda: pd.Timestamp(now)
    return source


def test_registry_and_defaults():
    cls = get_source("icon_ogd")
    assert cls is IconOgdSource and cls.extra is None
    assert cls.default_schedule == (
        "02:30",
        "05:30",
        "08:30",
        "11:30",
        "14:30",
        "17:30",
        "20:30",
        "23:30",
    )
    assert cls.supports_forecast and not cls.supports_archive
    src = IconOgdSource(ForcingConfig(options={"collection": "icon-ch2"}))
    assert (src.run_step, src.max_lead) == (6, 120)
    with pytest.raises(ForcingError, match="one of icon-ch1"):
        IconOgdSource(ForcingConfig(options={"collection": "cosmo"}))
    with pytest.raises(ForcingError, match="whole number"):
        IconOgdSource(ForcingConfig(options={"workers": "many"}))


def test_grid_point_caches_grid_and_choice(server, tmp_path, caplog):
    source = _source(server, tmp_path, now="2026-12-29T05:30")
    point = source.grid_point(*TARGET)
    clat, clon, hsurf = fx.small_grid()
    expect = int(np.argmin(haversine_m(TARGET[0], TARGET[1], clat, clon)))
    assert point.index == expect and point.height == pytest.approx(
        hsurf[expect], abs=0.01
    )
    assert point.meta["reference_height"] == point.height
    assert point.distance_m < 800
    grid_file = source.cache_dir / f"grid_{fx.GRID_UUID[:8]}.nc"
    assert grid_file.exists()
    with xr.open_dataset(grid_file) as ds:
        assert set(ds.data_vars) == {"HSURF", "CLAT", "CLON"}
        assert ds.attrs["grid_uuid"] == fx.GRID_UUID
    saved = json.loads((source.cache_dir / "point.json").read_text())
    assert saved["index"] == expect and saved["grid_uuid"] == fx.GRID_UUID
    assert saved["offsets"]["HSURF"] > 0

    # second call: only the cheap check, no download of the constants
    n_before = len(server.requests)
    again = _source(server, tmp_path, now="2026-12-29T05:30").grid_point(*TARGET)
    assert again == point
    new_requests = server.requests[n_before:]
    assert all("constants" in r or r.endswith("/assets") for r in new_requests)
    assert not any("POST" in r for r in new_requests)

    # the constants unreachable: the cached cell is used with a warning
    constants = server.files.pop(server.constants_name)
    with caplog.at_level(logging.WARNING):
        offline = _source(server, tmp_path, now="2026-12-29T05:30").grid_point(*TARGET)
    assert offline.index == expect and "cannot check the grid" in caplog.text
    server.files[server.constants_name] = constants

    # a pinned cell wins over the nearest one
    pinned = _source(server, tmp_path, now="2026-12-29T05:30", cell_index=3)
    assert pinned.grid_point(*TARGET).index == 3
    with pytest.raises(ForcingError, match="outside the grid"):
        _source(server, tmp_path, now="2026-12-29T05:30", cell_index=99).grid_point(
            *TARGET
        )


def _expected(variable, run, lead, cell):
    return fx.field_values(variable, run, lead, N)[cell]


def test_fetch_latest_patchwork_of_runs(server, tmp_path):
    # run 00 complete to lead 8, run 03 being uploaded: leads 0-1 only
    fx.populate(server, [RUN0], leads=range(0, 9))
    fx.populate(server, [RUN3], leads=range(0, 2))
    now = T("2026-12-29T05:40")
    source = _source(server, tmp_path, now=now)
    point = source.grid_point(*TARGET)
    names = ["tas", "pr", "prsn", "hurs", "sfcWind", "ps", "rsds", "rlds", "clt"]
    ds = source.fetch_latest(point, names, since=T("2026-12-29T02:00"))
    hours = pd.DatetimeIndex(ds.time.values)
    assert hours[0] == T("2026-12-29T02:00") and hours[-1] == T("2026-12-29T05:00")
    cell = point.index
    # hour 03 from run 03 (lead 0 of T_2M; lead 1 of the accumulations)
    assert ds["lead"].values.tolist() == [2, 0, 4, 5]
    assert float(ds["tas"].sel(time=RUN3)) == pytest.approx(
        _expected("T_2M", RUN3, 0, cell), abs=1e-3
    )
    assert float(ds["tas"].sel(time=RUN0 + pd.Timedelta("4h"))) == pytest.approx(
        _expected("T_2M", RUN0, 4, cell), abs=1e-3
    )
    # de-accumulation: 0.5 mm/h + cell term, from the hour's own run
    pr_03 = _expected("TOT_PREC", RUN3, 1, cell) - 0.0
    assert float(ds["pr"].sel(time=RUN3)) == pytest.approx(pr_03, abs=1e-3)
    pr_04 = _expected("TOT_PREC", RUN0, 5, cell) - _expected("TOT_PREC", RUN0, 4, cell)
    assert float(ds["pr"].sel(time=RUN0 + pd.Timedelta("4h"))) == pytest.approx(
        pr_04, abs=1e-3
    )
    prsn = (
        _expected("SNOW_GSP", RUN0, 5, cell) - _expected("SNOW_GSP", RUN0, 4, cell)
    ) + 0.1
    assert float(ds["prsn"].sel(time=RUN0 + pd.Timedelta("4h"))) == pytest.approx(
        prsn, abs=1e-3
    )
    # de-averaging of a constant mean gives the mean itself
    assert float(ds["rsds"].sel(time=RUN0 + pd.Timedelta("4h"))) == pytest.approx(
        100.0, abs=0.05
    )
    assert float(ds["rlds"].sel(time=RUN0 + pd.Timedelta("4h"))) == pytest.approx(
        _expected("ATHD_S", RUN0, 5, cell), abs=0.05
    )
    t2m, td2m = _expected("T_2M", RUN3, 0, cell), _expected("TD_2M", RUN3, 0, cell)
    assert float(ds["hurs"].sel(time=RUN3)) == pytest.approx(
        hurs_from_dewpoint(t2m, td2m), abs=0.1
    )
    assert float(ds["sfcWind"].sel(time=RUN3)) == pytest.approx(
        np.hypot(_expected("U_10M", RUN3, 0, cell), _expected("V_10M", RUN3, 0, cell)),
        abs=1e-3,
    )
    for name in names + ["snw"]:
        assert flag_name(name) in ds and int(ds[flag_name(name)].max()) == 0
    assert np.allclose(ds["model_height"].values, point.height)
    assert ds.attrs["runs"] == "2026-12-29T00:00Z, 2026-12-29T03:00Z"
    assert ds.attrs["ref_hgt"] == point.height and ds.attrs["grid_uuid"] == fx.GRID_UUID
    assert ds["tas"].attrs["units"] == "K" and ds["pr"].attrs["units"] == "kg m-2"

    # without extras: canonical variables and their flags only
    plain = _source(server, tmp_path, now=now, extras=False)
    ds2 = plain.fetch_latest(plain.grid_point(*TARGET), ["tas", "pr"], since=RUN3)
    assert set(ds2.data_vars) == {"tas", "pr", "tas_filled", "pr_filled"}


def test_fetch_latest_default_lookback_and_missing_hours(server, tmp_path, caplog):
    fx.populate(server, [RUN3], leads=range(0, 4))
    source = _source(server, tmp_path, now="2026-12-29T07:10", lookback_hours=6)
    point = source.grid_point(*TARGET)
    with caplog.at_level(logging.INFO):
        ds = source.fetch_latest(point, ["tas", "pr"])
    # asked 01:00..07:00; only 03:00..05:00 exist (lead 3 serves hour 2 of pr)
    assert pd.DatetimeIndex(ds.time.values).tolist() == [
        RUN3,
        RUN3 + pd.Timedelta("1h"),
        RUN3 + pd.Timedelta("2h"),
    ]
    assert "4 of 7 hours not on the storage" in caplog.text
    with pytest.raises(ForcingError, match="no run on the storage covers"):
        source.fetch_latest(point, ["tas"], since=T("2026-12-29T08:00"))
    with pytest.raises(ForcingError, match="mrro"):
        source.fetch_latest(point, ["tas", "mrro"])
    with pytest.raises(ForcingError, match="has no archive"):
        source.fetch_archive(point, ["tas"], RUN0, RUN3)


def test_fetch_forecast_newest_complete_run_and_horizon(server, tmp_path, caplog):
    fx.populate(server, [RUN0, RUN3], leads=range(0, 12))
    fx.populate(server, [RUN6], leads=range(0, 6))  # still being uploaded
    source = _source(server, tmp_path, now="2026-12-29T08:10")
    point = source.grid_point(*TARGET)
    with caplog.at_level(logging.INFO):
        ds = source.fetch_forecast(point, ["tas", "pr"], horizon="2D")
    hours = pd.DatetimeIndex(ds.time.values)
    # the longer run 03 wins over the newer, shorter run 06; lead 11 for pr
    assert hours[0] == RUN3 and hours[-1] == RUN3 + pd.Timedelta("10h")
    assert ds.attrs["runs"] == "2026-12-29T03:00Z"
    assert "complete to lead 10 only" in caplog.text
    # once run 06 is complete it is the one
    fx.populate(server, [RUN6], leads=range(6, 35))
    ds6 = source.fetch_forecast(point, ["tas", "pr"], horizon="2D")
    assert ds6.attrs["runs"] == "2026-12-29T06:00Z" and ds6.time.size == 34
    short = source.fetch_forecast(point, ["tas"], horizon="4h")
    assert pd.DatetimeIndex(short.time.values)[-1] == RUN6 + pd.Timedelta("4h")
    server.index.clear()
    with pytest.raises(ForcingError, match="no complete run"):
        source.fetch_forecast(point, ["tas"])


def test_grid_change_moves_the_cell_and_adjusts_heights(server, tmp_path, caplog):
    fx.populate(server, [RUN0], leads=range(0, 4))
    source = _source(server, tmp_path, now="2026-12-29T03:10")
    point = source.grid_point(*TARGET)
    old_height = point.height
    # MeteoSwiss changes the grid: new UUID, cells 50 m higher
    new_uuid = "0" * 31 + "1"
    clat, clon, hsurf = fx.small_grid(bump=50.0)
    server.set_constants(clat, clon, hsurf, grid_uuid=new_uuid)
    server.index.clear()
    fx.populate(server, [RUN0], leads=range(0, 4), grid_uuid=new_uuid)
    with caplog.at_level(logging.WARNING):
        ds = source.fetch_latest(point, ["tas", "ps", "hurs"], since=RUN0)
    assert "searching the cell again" in caplog.text
    saved = json.loads((source.cache_dir / "point.json").read_text())
    assert saved["grid_uuid"] == new_uuid and saved["reference_height"] == old_height
    assert saved["cell_height"] == pytest.approx(old_height + 50.0, abs=0.01)
    assert (source.cache_dir / f"grid_{new_uuid[:8]}.nc").exists()
    # the series are brought back to the old reference height
    raw = _expected("T_2M", RUN0, 1, point.index)
    adjusted = raw + DEFAULT_GRADIENTS["tas"] * (old_height - (old_height + 50.0))
    assert float(ds["tas"].sel(time=RUN0 + pd.Timedelta("1h"))) == pytest.approx(
        adjusted, abs=1e-2
    )
    assert ds.attrs["ref_hgt"] == old_height
    assert ds.attrs["cell_height"] == pytest.approx(old_height + 50.0, abs=0.01)
    assert ds.attrs["height_adjusted_from"] == pytest.approx(
        old_height + 50.0, abs=0.01
    )
    assert float(ds["model_height"][0]) == pytest.approx(old_height + 50.0, abs=0.01)

    # the next grid_point call sees the new grid as current, nothing to do
    caplog.clear()
    again = source.grid_point(*TARGET)
    assert again.meta["grid_uuid"] == new_uuid and "changed" not in caplog.text

    # a DEM change without a new UUID is noticed at the cell
    clat, clon, hsurf = fx.small_grid(bump=80.0)
    server.set_constants(clat, clon, hsurf, grid_uuid=new_uuid)
    with caplog.at_level(logging.WARNING):
        moved = source.grid_point(*TARGET)
    assert "height" in caplog.text and moved.height == pytest.approx(
        old_height + 80.0, abs=0.01
    )
    assert moved.meta["reference_height"] == old_height

    # adjust_heights off: values stay at the cell, ref_hgt says so
    fixed = _source(server, tmp_path, now="2026-12-29T03:10", adjust_heights=False)
    ds3 = fixed.fetch_latest(fixed.grid_point(*TARGET), ["tas"], since=RUN0)
    assert "height_adjusted_from" not in ds3.attrs
    assert float(ds3["tas"].sel(time=RUN0 + pd.Timedelta("1h"))) == pytest.approx(
        _expected("T_2M", RUN0, 1, point.index), abs=1e-2
    )

    # a smaller grid (fewer cells than the cached index): noticed, re-selected
    tiny_uuid = "f" * 32
    server.set_constants(clat[:4], clon[:4], hsurf[:4], grid_uuid=tiny_uuid)
    server.index.clear()
    fx.populate(server, [RUN0], leads=range(0, 4), grid_uuid=tiny_uuid, n=4)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        small = source.grid_point(*TARGET)
    assert small.meta["grid_uuid"] == tiny_uuid and small.index < 4
    assert "changed" in caplog.text
    ds4 = source.fetch_latest(small, ["tas"], since=RUN0)
    assert ds4.time.size == 4 and ds4.attrs["grid_uuid"] == tiny_uuid

    # mixed grids on the storage: only the hours of the cell's grid are used
    fx.populate(server, [RUN3], leads=range(0, 2), grid_uuid=new_uuid)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        ds5 = source.fetch_latest(small, ["tas"], since=RUN0)
    assert pd.DatetimeIndex(ds5.time.values).tolist() == [
        RUN0 + pd.Timedelta(f"{h}h") for h in range(3)
    ]
    assert "belong to grid" in caplog.text and "left out" in caplog.text


def test_retries_pagination_and_full_download_fallback(
    server, tmp_path, quick_retries, monkeypatch
):
    fx.populate(server, [RUN0], leads=range(0, 4))
    server.page_size = 2  # several pages per search
    server.fail_queue.extend([503, 503])  # the first search fails twice
    source = _source(server, tmp_path, now="2026-12-29T03:10")
    point = source.grid_point(*TARGET)
    ds = source.fetch_latest(point, ["tas", "pr"], since=RUN0)
    assert ds.time.size == 3  # hour 03 would need lead 4 of the precipitation
    assert sum(r.endswith("/search") for r in server.requests) > 2 * 2  # pages followed

    # a server without range support: the files are downloaded and decoded whole
    server.range_supported = False
    n_requests = len(server.requests)
    ds2 = source.fetch_latest(point, ["tas"], since=RUN0)
    assert ds2.time.size == 4  # hour 03 exists for tas alone
    assert np.allclose(ds2["tas"].sel(time=ds.time).values, ds["tas"].values)
    assert any("/files/" in r for r in server.requests[n_requests:])
    assert not list((source.cache_dir).glob("download_*.grib2"))  # cleaned up
    # the same through the explicit option
    full = _source(server, tmp_path, now="2026-12-29T03:10", method="full")
    ds3 = full.fetch_latest(full.grid_point(*TARGET), ["tas"], since=RUN0)
    assert np.allclose(ds3["tas"].sel(time=ds.time).values, ds["tas"].values)

    # a packing the built-in decoder does not know: ecCodes decodes the file
    calls = []

    def fake_eccodes(path, index):
        calls.append(path)
        header = grib2.parse_header(path.read_bytes())
        return [
            (float(fx.field_values("T_2M", RUN0, header.end_hour, N)[index]), header)
        ]

    monkeypatch.setattr(grib2, "read_cell_eccodes", fake_eccodes)
    server.index.clear()
    fx.populate(
        server, [RUN0], leads=range(0, 4), fields=("T_2M",), packing_template=40
    )
    server.range_supported = True
    ds4 = source.fetch_latest(point, ["tas"], since=RUN0)
    assert len(calls) == 4 and np.allclose(ds4["tas"].values, ds2["tas"].values)
    assert not list((source.cache_dir).glob("download_*.grib2"))
    # the extra W_SNOW is not on the storage: the hours stay, snw is flagged
    assert np.isnan(ds4["snw"].values).all()
    assert ds4["snw_filled"].values.tolist() == [MISSING] * 4
    assert int(ds4["tas_filled"].max()) == 0

    # without ecCodes the hours are dropped with a clear message
    def no_eccodes(path, index):
        raise ForcingError("The module 'eccodes' is not installed")

    monkeypatch.setattr(grib2, "read_cell_eccodes", no_eccodes)
    with pytest.raises(ForcingError, match="eccodes"):
        source.fetch_latest(point, ["tas"], since=RUN0)


def test_fresh_cache_without_range_support(server, tmp_path):
    """A proxy that strips range requests: the constants are downloaded
    once per step, the cell is still found, the fields decoded whole."""
    server.range_supported = False
    fx.populate(server, [RUN0], leads=range(0, 3))
    source = _source(server, tmp_path, now="2026-12-29T02:10")
    point = source.grid_point(*TARGET)
    assert point.index == 12
    ds = source.fetch_latest(point, ["tas"], since=RUN0)
    assert ds.time.size == 3
    # a second instance checks the cached cell from the whole file, once
    before = len(server.requests)
    again = _source(server, tmp_path, now="2026-12-29T02:10").grid_point(*TARGET)
    assert again == point
    constants = [r for r in server.requests[before:] if "constants" in r]
    assert len(constants) == 1


def test_ensemble_members_in_the_listing_are_ignored(server, tmp_path):
    fx.populate(server, [RUN0], leads=range(0, 3))
    server.serve_perturbed = True  # the listing also names member 1 files
    source = _source(server, tmp_path, now="2026-12-29T02:10")
    ds = source.fetch_latest(source.grid_point(*TARGET), ["tas"], since=RUN0)
    assert ds.time.size == 3 and int(ds["tas_filled"].max()) == 0
    assert not any("-t_2m-1.grib2" in r for r in server.requests)


def test_unexpected_errors_in_a_read_become_forcing_errors(
    server, tmp_path, monkeypatch
):
    fx.populate(server, [RUN0], leads=range(0, 3))
    source = _source(server, tmp_path, now="2026-12-29T02:10")
    point = source.grid_point(*TARGET)

    def broken(self, url, index, **kwargs):
        raise ValueError("garbled")

    monkeypatch.setattr(grib2.RangeReader, "read_cell", broken)
    with pytest.raises(ForcingError, match="ValueError: garbled"):
        source.fetch_latest(point, ["tas"], since=RUN0)


def test_systemic_read_failures_are_not_retried_one_by_one(
    server, tmp_path, monkeypatch
):
    fx.populate(server, [RUN0], leads=range(0, 3))
    source = _source(server, tmp_path, now="2026-12-29T02:10")
    point = source.grid_point(*TARGET)
    calls = []

    def down(self, href, index, key):
        calls.append(href)
        raise ForcingError("503 Service Unavailable")

    monkeypatch.setattr(IconOgdSource, "_read_one", down)
    with pytest.raises(ForcingError, match="503"):
        source.fetch_latest(point, ["tas"], since=RUN0)
    assert len(calls) == len(set(calls)) == 6  # one pass, no second one
    monkeypatch.undo()
    # a single failure among many is retried once
    calls.clear()
    fx.populate(server, [RUN0], leads=range(0, 25))
    real = IconOgdSource._read_one

    def flaky(self, href, index, key):
        calls.append(href)
        if key[0] == "T_2M" and key[2] == 0 and calls.count(href) == 1:
            raise ForcingError("hiccup")
        return real(self, href, index, key)

    monkeypatch.setattr(IconOgdSource, "_read_one", flaky)
    source = _source(server, tmp_path, now="2026-12-30T00:40")
    ds = source.fetch_latest(point, ["tas"], since=RUN0)
    assert ds.time.size == 25
    assert len(calls) == len(set(calls)) + 1  # exactly one href read twice


def test_time_budget_stops_a_fetch(server, tmp_path, monkeypatch):
    fx.populate(server, [RUN0], leads=range(0, 3))
    source = _source(server, tmp_path, now="2026-12-29T02:10", time_budget=1e-9)
    point = source.grid_point(*TARGET)
    with pytest.raises(ForcingError, match="time budget"):
        source.fetch_latest(point, ["tas"], since=RUN0)
    for bad in (0, -5):
        with pytest.raises(ForcingError, match="greater than 0"):
            _source(server, tmp_path, now="2026-12-29T02:10", time_budget=bad)
    with pytest.raises(ForcingError, match="greater than 0"):
        _source(server, tmp_path, now="2026-12-29T02:10", timeout=0)
    # a budget spent mid-way leaves the first hours complete (hour-major reads)
    fx.populate(server, [RUN0], leads=range(0, 25))
    source = _source(server, tmp_path, now="2026-12-30T00:40", extras=False)
    real = IconOgdSource._read_one
    seen = []
    clock = {"t": 0.0}
    monkeypatch.setattr(src_mod, "_clock", lambda: clock["t"])

    def ticking(self, href, index, key):
        seen.append(key)
        if len(seen) == 12:
            clock["t"] = 5000.0  # the deadline passes after twelve reads
        return real(self, href, index, key)

    monkeypatch.setattr(IconOgdSource, "_read_one", ticking)
    ds = source.fetch_latest(point, ["tas"], since=RUN0)
    assert 1 <= ds.time.size < 25
    assert ds.time.values[0] == np.datetime64(RUN0)


def test_malformed_stac_answers(server, tmp_path, monkeypatch):
    fx.populate(server, [RUN0], leads=range(0, 3))
    source = _source(server, tmp_path, now="2026-12-29T02:10")
    point = source.grid_point(*TARGET)
    original = fx.FakeOgd.search

    def odd(self, body):
        page = original(self, body)
        page["features"].insert(0, {"properties": {"forecast:horizon": 3}})
        page["features"].insert(0, {"properties": None, "assets": None})
        page["features"].insert(
            0,
            {
                "properties": {"forecast:reference_datetime": "yesterday-ish"},
                "assets": {"x": {"href": f"{self.url}/files/x"}},
            },
        )
        return page

    monkeypatch.setattr(fx.FakeOgd, "search", odd)
    ds = source.fetch_latest(point, ["tas"], since=RUN0)
    assert ds.time.size == 3
    monkeypatch.setattr(fx.FakeOgd, "search", lambda self, body: [1, 2, 3])
    with pytest.raises(ForcingError, match="not an object"):
        source.fetch_latest(point, ["tas"], since=RUN0)


def test_wrong_member_and_mismatching_file_are_refused(server, tmp_path, caplog):
    fx.populate(server, [RUN0], leads=range(0, 3))
    # member 3 instead of the control run at lead 1
    server.add_field("T_2M", RUN0, 1, fx.field_values("T_2M", RUN0, 1, N), member=3)
    source = _source(server, tmp_path, now="2026-12-29T02:10")
    point = source.grid_point(*TARGET)
    with caplog.at_level(logging.WARNING):
        ds = source.fetch_latest(point, ["tas"], since=RUN0)
    assert "not the control run" in caplog.text
    assert pd.DatetimeIndex(ds.time.values).tolist() == [
        RUN0,
        RUN0 + pd.Timedelta("2h"),
    ]
    assert "1 hour(s) dropped" in caplog.text


def test_grid_cache_and_native_grid(tmp_path):
    clat, clon, hsurf = fx.small_grid()
    buf = b"".join(
        fx.encode_message(v, field=n, ref_time=RUN0, lead=0, bits=24)
        for n, v in (("CLAT", clat), ("CLON", clon), ("HSURF", hsurf))
    )
    grid = NativeGrid.from_grib(buf, "icon-ch1")
    assert grid.uuid == fx.GRID_UUID and grid.size == N
    assert grid.nearest(clat[12], clon[12]) == (12, pytest.approx(0.0, abs=1.0))
    path = grid.save(tmp_path / "grid_test.nc")
    loaded = NativeGrid.load(path)
    assert loaded.offsets == grid.offsets and np.allclose(
        loaded.hsurf, grid.hsurf, atol=0.01
    )
    cache = GridCache(tmp_path)
    assert cache.get(fx.GRID_UUID) is None  # name does not match the uuid prefix
    grid.save(cache.path(grid.uuid))
    assert cache.get(fx.GRID_UUID).uuid == fx.GRID_UUID
    assert cache.newest().uuid == fx.GRID_UUID
    (tmp_path / "grid_broken.nc").write_text("not netcdf")
    assert cache.get("grid_broken") is None
    with pytest.raises(ForcingError, match="lacks"):
        NativeGrid.from_grib(buf[: grib2.split_messages(buf)[2][0]], "icon-ch1")


# ---------------------------------------------------------- network check


@pytest.mark.network
def test_live_hintereisferner(tmp_path):
    """Three hours of the real thing for the cell nearest to Hintereisferner."""
    source = IconOgdSource(ForcingConfig(), cache_dir=tmp_path / "cache")
    point = source.grid_point(46.80, 10.76)
    assert 2900 < point.height < 3200 and point.distance_m < 1500
    now = pd.Timestamp.utcnow().tz_localize(None).floor("h")
    ds = source.fetch_latest(
        point, ["tas", "pr", "rsds"], since=now - pd.Timedelta("3h")
    )
    assert ds.time.size >= 2 and 240 < float(ds["tas"].mean()) < 300
    assert int(ds["lead"].max()) <= 8
    fc = source.fetch_forecast(point, ["tas", "pr"], horizon="12h")
    assert fc.time.size >= 10
    assert int(ds[flag_name("tas")].max()) == SOURCE  # all source values
