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
HOUR = pd.Timedelta("1h")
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


# ------------------------------------------------- forecast collection (CH2)

FEW = ("T_2M", "TOT_PREC", "W_SNOW")  # enough for tas, pr and snw
CH2_RUN = T("2026-12-29T00:00")


def _mixed(server, tmp_path, *, now="2026-12-29T05:30", **options) -> IconOgdSource:
    return _source(server, tmp_path, now=now, forecast_collection="icon-ch2", **options)


def _ch2_cell():
    """Index and height of the ICON-CH2 cell nearest to the target."""
    clat, clon, hsurf = fx.small_grid(spacing=0.02, bump=100.0)
    index = int(np.argmin(haversine_m(TARGET[0], TARGET[1], clat, clon)))
    return index, float(hsurf[index])


def test_forecast_continued_with_ch2(server, tmp_path, caplog):
    """ICON-CH1 run 03 (33 h) followed by the ICON-CH2 run 00 (120 h): one
    contiguous forecast, the ICON-CH2 hours at the ICON-CH1 reference
    height, the collection recorded per hour."""
    fx.populate(server, [RUN3], leads=range(0, 34), fields=FEW)
    fx.add_ch2(server, [CH2_RUN], fields=FEW)
    source = _mixed(server, tmp_path)
    point = source.grid_point(*TARGET)
    # the live update never touches the second collection
    ds_live = source.fetch_latest(point, ["tas", "pr"], since=RUN3)
    assert ds_live["model"].values.tolist() == [1, 1, 1]
    assert ds_live["model"].attrs["flag_meanings"] == "none icon-ch1 icon-ch2"
    assert not any("icon-ch2" in r for r in server.requests)
    assert not (source.cache_dir / "icon-ch2").exists()

    with caplog.at_level(logging.INFO):
        fc = source.fetch_forecast(point, ["tas", "pr"])
    hours = pd.DatetimeIndex(fc.time.values)
    # the precipitation of an hour needs the next lead: a run of leads
    # 0..33 serves 33 hours, the ICON-CH2 run of leads 0..120 ends at 119
    own_end = RUN3 + pd.Timedelta("32h")
    assert hours[0] == RUN3 and hours[-1] == CH2_RUN + pd.Timedelta("119h")
    assert (hours[1:] - hours[:-1] == pd.Timedelta("1h")).all()
    n_own = 33
    assert fc["model"].values.tolist() == [1] * n_own + [2] * (hours.size - n_own)
    assert fc["lead"].values[n_own - 1] == 32 and fc["lead"].values[n_own] == 36
    assert int(fc[flag_name("tas")].max()) == SOURCE
    # the ICON-CH2 cell is another one at another height (140 m lower on
    # the test grids): the temperature is moved to the ICON-CH1 reference
    ch2_index, ch2_height = _ch2_cell()
    assert abs(ch2_height - point.height) > 50
    first_ch2 = own_end + pd.Timedelta("1h")  # lead 36 of the ICON-CH2 run
    raw = fx.field_values("T_2M", CH2_RUN, 36, N)[ch2_index]
    adjusted = raw + DEFAULT_GRADIENTS["tas"] * (point.height - ch2_height)
    assert float(fc["tas"].sel(time=first_ch2)) == pytest.approx(adjusted, abs=1e-2)
    assert float(fc["model_height"].sel(time=own_end)) == pytest.approx(point.height)
    assert float(fc["model_height"].sel(time=first_ch2)) == pytest.approx(ch2_height)
    assert np.isfinite(fc["pr"].values).all() and (fc["pr"].values >= 0).all()
    # attributes name both parts
    assert fc.attrs["collection"] == "icon-ch1" and fc.attrs["ref_hgt"] == point.height
    assert fc.attrs["forecast_collection"] == "icon-ch2"
    assert fc.attrs["forecast_runs"] == "2026-12-29T00:00Z"
    assert fc.attrs["forecast_cell_height"] == pytest.approx(ch2_height, abs=0.01)
    assert fc.attrs["forecast_grid_uuid"] == fx.GRID_UUID_CH2
    assert fc.attrs["runs"] == (
        "2026-12-29T03:00Z (icon-ch1), 2026-12-29T00:00Z (icon-ch2)"
    )
    assert "continued with 84 hour(s) from icon-ch2" in caplog.text
    # the second collection has its own cell and grid cache
    saved = json.loads((source.cache_dir / "icon-ch2" / "point.json").read_text())
    assert saved["collection"] == "icon-ch2" and saved["index"] == ch2_index
    assert saved["reference_height"] == point.height
    assert (source.cache_dir / "icon-ch2" / f"grid_{fx.GRID_UUID_CH2[:8]}.nc").exists()
    own_point = json.loads((source.cache_dir / "point.json").read_text())
    assert own_point["collection"] == "icon-ch1" and own_point["index"] == point.index

    # a second instance reuses both caches (cheap checks, no constants download)
    before = len(server.requests)
    again = _mixed(server, tmp_path)
    fc2 = again.fetch_forecast(again.grid_point(*TARGET), ["tas", "pr"])
    assert fc2.time.size == fc.time.size
    # the constants of the second collection: the cheap cell check only
    # (one address lookup and the range reads of three fields)
    assert sum("constants_icon-ch2" in r for r in server.requests[before:]) <= 7
    assert not any("horizontal_constants.grib2" in r for r in server.requests[before:])

    # the horizon caps the continuation (tas alone: the own run serves 34 h)
    short = source.fetch_forecast(point, ["tas"], horizon="2D")
    assert pd.DatetimeIndex(short.time.values)[-1] == RUN3 + pd.Timedelta("48h")
    assert short["model"].values.tolist().count(2) == 15
    # a horizon the own run covers: the second collection is not asked
    before = len(server.requests)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        day = source.fetch_forecast(point, ["tas"], horizon="1D")
    assert day.time.size == 25 and "forecast_warning" not in day.attrs
    assert "covers the horizon" in caplog.text and "WARNING" not in caplog.text
    assert not any("icon-ch2" in r for r in server.requests[before:])

    # without height adjustment the ICON-CH2 values stay at their cell
    plain = _mixed(server, tmp_path / "plain", adjust_heights=False)
    fc3 = plain.fetch_forecast(plain.grid_point(*TARGET), ["tas"])
    first_ch2_tas = RUN3 + pd.Timedelta("34h")  # lead 37 of the ICON-CH2 run
    raw_37 = fx.field_values("T_2M", CH2_RUN, 37, N)[ch2_index]
    assert float(fc3["tas"].sel(time=first_ch2_tas)) == pytest.approx(raw_37, abs=1e-2)
    assert int(fc3["model"].sel(time=first_ch2_tas)) == 2
    assert "height_adjusted_from" not in fc3.attrs


def test_forecast_collection_options(server, tmp_path, caplog):
    fx.populate(server, [RUN3], leads=range(0, 34), fields=FEW)
    # the own collection as forecast collection: nothing is extended
    same = _source(
        server, tmp_path, now="2026-12-29T05:30", forecast_collection="icon-ch1"
    )
    assert same.extension is None
    fc = same.fetch_forecast(same.grid_point(*TARGET), ["tas"])
    assert fc.time.size == 34 and "forecast_collection" not in fc.attrs
    assert fc.attrs["runs"] == "2026-12-29T03:00Z"
    with pytest.raises(ForcingError, match="one of icon-ch1"):
        _source(server, tmp_path, now="2026-12-29T05:30", forecast_collection="cosmo")
    with caplog.at_level(logging.WARNING):
        _source(server, tmp_path, now="2026-12-29T05:30", forecast_cell_index=3)
    assert "forecast_cell_index is ignored" in caplog.text
    # a pinned cell of the forecast collection
    fx.add_ch2(server, [CH2_RUN], leads=range(0, 40), fields=FEW)
    pinned = _mixed(server, tmp_path / "pinned", forecast_cell_index=3)
    point = pinned.grid_point(*TARGET)
    fc = pinned.fetch_forecast(point, ["tas"])
    saved = json.loads((pinned.cache_dir / "icon-ch2" / "point.json").read_text())
    assert saved["index"] == 3 and saved["pinned"] is True
    assert fc["model"].values.tolist()[-1] == 2
    assert pinned.extension.name == "icon_ogd[icon-ch2]"
    # the shared options reach the second collection, the others do not
    ext = pinned.extension
    assert ext.workers == 4 and ext.collection == "icon-ch2" and ext.cell_index == 3
    assert ext.forecast_collection == "icon-ch2" and ext.extension is None


def test_forecast_without_a_usable_ch2_run(server, tmp_path, caplog, quick_retries):
    """The ICON-CH1 forecast stands alone when the second collection cannot
    help: not on the server, answering errors, or without a run that
    reaches beyond the own forecast."""
    fx.populate(server, [RUN3], leads=range(0, 34), fields=FEW)
    source = _mixed(server, tmp_path)
    point = source.grid_point(*TARGET)
    # 1. the collection is unknown to the server (its constants answer 404,
    #    so no cell can be selected and no run is searched)
    with caplog.at_level(logging.WARNING):
        fc = source.fetch_forecast(point, ["tas", "pr"])
    assert fc.time.size == 33 and "forecast_collection" not in fc.attrs
    assert fc["model"].values.tolist() == [1] * 33
    assert "not continued with icon-ch2" in caplog.text
    assert fc.attrs["forecast_warning"].startswith("not continued with icon-ch2")
    # 2. a run that ends before the own forecast (listed, but nothing to add)
    caplog.clear()
    fx.add_ch2(server, [T("2026-12-28T18:00")], leads=range(0, 41), fields=FEW)
    with caplog.at_level(logging.WARNING):
        fc = source.fetch_forecast(point, ["tas", "pr"])
    assert fc.time.size == 33 and "ends before it" in caplog.text
    assert "no run of icon-ch2 continues the forecast after" in caplog.text
    # 3. a complete run exists, but the collection answers 503 to everything
    fx.add_ch2(server, [CH2_RUN], fields=FEW)
    good = source.fetch_forecast(point, ["tas", "pr"])
    assert good.time.size == 117
    server.down["icon-ch2"] = 503
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        fc = source.fetch_forecast(point, ["tas", "pr"])
    assert fc.time.size == 33 and "not continued with icon-ch2" in caplog.text
    assert "cannot check the grid" in caplog.text  # the cached cell was kept
    # 4. ... and comes back: continued again, same cell
    server.down.clear()
    fc = source.fetch_forecast(point, ["tas", "pr"])
    assert fc.time.size == 117 and fc.attrs["forecast_collection"] == "icon-ch2"


def test_forecast_from_ch2_alone_when_ch1_has_no_run(
    server, tmp_path, caplog, quick_retries
):
    fx.populate(server, [RUN3], leads=range(0, 34), fields=FEW)
    fx.add_ch2(server, [CH2_RUN], fields=FEW)
    source = _mixed(server, tmp_path)
    point = source.grid_point(*TARGET)
    # the own collection answers 503: the forecast is the ICON-CH2 run alone
    server.down["icon-ch1"] = 503
    with caplog.at_level(logging.WARNING):
        fc = source.fetch_forecast(point, ["tas", "pr"])
    assert "trying icon-ch2 alone" in caplog.text
    assert "forecast from icon-ch2 alone" in caplog.text
    hours = pd.DatetimeIndex(fc.time.values)
    assert hours[0] == CH2_RUN and hours.size == 120
    assert set(fc["model"].values.tolist()) == {2}
    assert fc.attrs["forecast_collection"] == "icon-ch2"
    assert fc.attrs["runs"] == "2026-12-29T00:00Z (icon-ch2)"
    assert fc.attrs["forecast_warning"].startswith("from icon-ch2 alone; icon-ch1:")
    assert fc.attrs["ref_hgt"] == point.height  # still the ICON-CH1 reference
    # both collections down: an error naming both
    server.down["icon-ch2"] = 503
    with pytest.raises(ForcingError, match="icon-ch1.*icon-ch2"):
        source.fetch_forecast(point, ["tas", "pr"])
    # the own collection has no complete run at all (nothing listed)
    server.down.clear()
    server.index.clear()
    fc = source.fetch_forecast(point, ["tas", "pr"])
    assert fc.time.size == 120 and set(fc["model"].values.tolist()) == {2}


def test_forecast_never_gets_a_hole(server, tmp_path, caplog):
    """A run whose next part starts after the own forecast is not used; a
    file that cannot be read cuts the forecast at that hour."""
    # ICON-CH1: only a run complete to lead 10 (ends 29T 10:00); the
    # ICON-CH2 run starts at 12:00: using it would leave 11:00 open
    fx.populate(server, [RUN0], leads=range(0, 11), fields=FEW)
    fx.add_ch2(server, [T("2026-12-29T12:00")], leads=range(0, 30), fields=FEW)
    source = _mixed(server, tmp_path, now="2026-12-29T12:30")
    point = source.grid_point(*TARGET)
    with caplog.at_level(logging.WARNING):
        fc = source.fetch_forecast(point, ["tas"])
    assert pd.DatetimeIndex(fc.time.values)[-1] == RUN0 + pd.Timedelta("10h")
    assert (
        "12:00Z starts after it" in caplog.text and "would have a hole" in caplog.text
    )
    assert set(fc["model"].values.tolist()) == {1}

    # a listed ICON-CH2 file that cannot be read: the continuation stops
    # before that hour instead of leaving a hole
    server.index.clear()
    server.store("icon-ch2").index.clear()
    fx.populate(server, [RUN3], leads=range(0, 34), fields=FEW)
    fx.add_ch2(server, [CH2_RUN], fields=FEW)
    store = server.store("icon-ch2")
    broken = store.index[("T_2M", CH2_RUN, 60)]
    store.files[broken] = b"not a grib file"
    source = _mixed(server, tmp_path / "second")
    point = source.grid_point(*TARGET)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        fc = source.fetch_forecast(point, ["tas"])
    assert pd.DatetimeIndex(fc.time.values)[-1] == CH2_RUN + pd.Timedelta("59h")
    assert "forecast cut at" in caplog.text and "hour(s) dropped" in caplog.text
    # the same for the own part: a broken ICON-CH1 file ends the forecast
    # there, and the continuation does not start from a later hour
    own_broken = server.index[("T_2M", RUN3, 20)]
    server.files[own_broken] = b"garbage"
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        fc = source.fetch_forecast(point, ["tas"])
    hours = pd.DatetimeIndex(fc.time.values)
    assert (hours[1:] - hours[:-1] == pd.Timedelta("1h")).all()
    assert hours[-1] == CH2_RUN + pd.Timedelta("59h")
    assert hours[19] == RUN3 + pd.Timedelta("19h")  # the last ICON-CH1 hour
    assert fc["model"].values.tolist()[:20] == [1] * 20
    assert fc["model"].values.tolist()[20] == 2  # ICON-CH2 from 23:00 on


def test_seam_hour_unreadable_leaves_the_own_forecast_alone(
    server, tmp_path, caplog, quick_retries
):
    """The ICON-CH2 file of the very hour after the own forecast cannot be
    read: the continuation is dropped (a later start would be a hole)."""
    fx.populate(server, [RUN3], leads=range(0, 34), fields=FEW)
    fx.add_ch2(server, [CH2_RUN], fields=FEW)
    source = _mixed(server, tmp_path)
    point = source.grid_point(*TARGET)
    store = server.store("icon-ch2")
    # tas + pr: the own part ends at lead 32 (11:00), the first ICON-CH2
    # hour is 12:00 = lead 36, whose precipitation needs leads 36 and 37
    store.files[store.index[("TOT_PREC", CH2_RUN, 37)]] = b"broken"
    with caplog.at_level(logging.WARNING):
        fc = source.fetch_forecast(point, ["tas", "pr"])
    hours = pd.DatetimeIndex(fc.time.values)
    assert hours.size == 33 and (hours[1:] - hours[:-1] == pd.Timedelta("1h")).all()
    assert set(fc["model"].values.tolist()) == {1}
    assert "could not be read; the forecast would have a hole" in caplog.text
    assert "forecast_collection" not in fc.attrs
    # tas alone ends at lead 33 (12:00); lead 37 of T_2M is fine: continued
    # (34 own hours + the 84 ICON-CH2 hours from 13:00 to lead 120)
    fc = source.fetch_forecast(point, ["tas"])
    assert fc.time.size == 118 and fc["model"].values.tolist()[34] == 2


def test_ch1_grid_change_during_the_forecast_keeps_the_continuation(
    server, tmp_path, caplog
):
    """The ICON-CH1 grid changes between the cell check and the forecast
    fetch (the files are already on the new grid, the cell moves): the own
    part re-selects the cell, and the continuation still follows."""
    fx.populate(server, [RUN3], leads=range(0, 34), fields=FEW)
    fx.add_ch2(server, [CH2_RUN], fields=FEW)
    source = _mixed(server, tmp_path)
    point = source.grid_point(*TARGET)
    # the new grid is shifted by half a cell: another index is nearest
    new_uuid = "5" * 32
    clat, clon, hsurf = fx.small_grid(bump=20.0)
    clat, clon = clat + 0.006, clon + 0.006
    server.set_constants(clat, clon, hsurf, grid_uuid=new_uuid)
    server.index.clear()
    fx.populate(server, [RUN3], leads=range(0, 34), fields=FEW, grid_uuid=new_uuid)
    with caplog.at_level(logging.WARNING):
        fc = source.fetch_forecast(point, ["tas", "pr"])
    assert "searching the cell again" in caplog.text
    saved = json.loads((source.cache_dir / "point.json").read_text())
    assert saved["grid_uuid"] == new_uuid and saved["index"] != point.index
    assert saved["reference_height"] == point.height
    hours = pd.DatetimeIndex(fc.time.values)
    assert hours.size == 117 and (hours[1:] - hours[:-1] == pd.Timedelta("1h")).all()
    assert fc["model"].values.tolist()[:33] == [1] * 33
    assert fc["model"].values.tolist()[33] == 2
    assert fc.attrs["ref_hgt"] == point.height
    assert fc.attrs["grid_uuid"] == new_uuid
    assert fc.attrs["forecast_grid_uuid"] == fx.GRID_UUID_CH2
    # the caller's point from before the change stays usable in this
    # instance (the pipeline holds one point for the whole update)
    again = source.fetch_forecast(point, ["tas"])
    assert again.time.size == 118 and again.attrs["grid_uuid"] == new_uuid
    # ... also when the change was noticed in the live fetch
    newer = "6" * 32
    clat, clon, hsurf = fx.small_grid(bump=40.0)
    clat, clon = clat - 0.004, clon - 0.004
    server.set_constants(clat, clon, hsurf, grid_uuid=newer)
    server.index.clear()
    fx.populate(server, [RUN3], leads=range(0, 34), fields=FEW, grid_uuid=newer)
    live = source.fetch_latest(point, ["tas"], since=RUN3)
    assert live.attrs["grid_uuid"] == newer
    fc3 = source.fetch_forecast(point, ["tas", "pr"])
    assert fc3.time.size == 117 and fc3.attrs["forecast_collection"] == "icon-ch2"
    assert fc3.attrs["grid_uuid"] == newer


def test_continuation_needs_only_the_hours_after_the_own_forecast(
    server, tmp_path, caplog
):
    """An ICON-CH2 run missing an early lead (before the own forecast ends)
    still continues the forecast; an older run that bridges the seam is
    used when the newest one starts after it."""
    fx.populate(server, [RUN3], leads=range(0, 34), fields=FEW)
    fx.add_ch2(server, [CH2_RUN], fields=FEW)
    server.remove_field("T_2M", CH2_RUN, 10, collection="icon-ch2")
    source = _mixed(server, tmp_path)
    point = source.grid_point(*TARGET)
    fc = source.fetch_forecast(point, ["tas", "pr"])
    assert fc.time.size == 117 and fc.attrs["forecast_collection"] == "icon-ch2"

    # ICON-CH1 run 00 complete to lead 10 only (ends 29T 10:00); ICON-CH2
    # runs 06 and 12 complete at 13:30: run 12 would start after 11:00,
    # run 06 bridges the seam and is taken
    server.index.clear()
    server.store("icon-ch2").index.clear()
    fx.populate(server, [RUN0], leads=range(0, 11), fields=FEW)
    fx.add_ch2(server, [T("2026-12-29T06:00"), T("2026-12-29T12:00")], fields=FEW)
    source = _mixed(server, tmp_path / "second", now="2026-12-29T13:30")
    point = source.grid_point(*TARGET)
    with caplog.at_level(logging.WARNING):
        fc = source.fetch_forecast(point, ["tas"])
    hours = pd.DatetimeIndex(fc.time.values)
    # ... up to the horizon (five days from the start of the own part)
    assert hours[0] == RUN0 and hours[-1] == RUN0 + pd.Timedelta("120h")
    assert (hours[1:] - hours[:-1] == pd.Timedelta("1h")).all()
    assert fc["model"].values.tolist()[:11] == [1] * 11
    assert fc["model"].values.tolist()[11] == 2
    assert fc["lead"].values[11] == 5  # 11:00 = lead 5 of the 06 UTC run
    assert fc.attrs["forecast_runs"] == "2026-12-29T06:00Z"
    assert "would have a hole" not in caplog.text


def test_forecast_collection_must_reach_further(server, tmp_path):
    with pytest.raises(ForcingError, match="reaches no further"):
        _source(
            server,
            tmp_path,
            now="2026-12-29T05:30",
            collection="icon-ch2",
            forecast_collection="icon-ch1",
        )


def test_ch2_grid_change_is_handled_on_its_own_cache(server, tmp_path, caplog):
    fx.populate(server, [RUN3], leads=range(0, 34), fields=FEW)
    fx.add_ch2(server, [CH2_RUN], leads=range(0, 60), fields=FEW)
    source = _mixed(server, tmp_path)
    point = source.grid_point(*TARGET)
    fc = source.fetch_forecast(point, ["tas"])
    ch2_index, ch2_height = _ch2_cell()
    # MeteoSwiss changes the ICON-CH2 grid: new UUID, cells 30 m higher
    new_uuid = "3" * 32
    clat, clon, hsurf = fx.small_grid(spacing=0.02, bump=130.0)
    server.set_constants(clat, clon, hsurf, grid_uuid=new_uuid, collection="icon-ch2")
    server.store("icon-ch2").index.clear()
    fx.populate(
        server,
        [CH2_RUN],
        leads=range(0, 60),
        fields=FEW,
        grid_uuid=new_uuid,
        collection="icon-ch2",
    )
    with caplog.at_level(logging.WARNING):
        fc2 = source.fetch_forecast(point, ["tas"])
    assert fc2.time.size == fc.time.size
    assert fc2.attrs["forecast_grid_uuid"] == new_uuid
    assert fc2.attrs["forecast_cell_height"] == pytest.approx(ch2_height + 30, abs=0.01)
    # still adjusted to the ICON-CH1 reference height
    first_ch2 = RUN3 + pd.Timedelta("34h")
    raw = fx.field_values("T_2M", CH2_RUN, 37, N)[ch2_index]
    adjusted = raw + DEFAULT_GRADIENTS["tas"] * (point.height - (ch2_height + 30))
    assert float(fc2["tas"].sel(time=first_ch2)) == pytest.approx(adjusted, abs=1e-2)
    saved = json.loads((source.cache_dir / "icon-ch2" / "point.json").read_text())
    assert saved["grid_uuid"] == new_uuid and saved["reference_height"] == point.height
    # the ICON-CH1 cell and grid are untouched
    own = json.loads((source.cache_dir / "point.json").read_text())
    assert own["grid_uuid"] == fx.GRID_UUID


def test_mixed_forecast_through_the_pipeline(
    server, tmp_path, monkeypatch, quick_retries
):
    """The forecast file holds both collections; during an outage the
    stored forecast bridges the hours, ICON-CH2 hours included, flagged 2
    with their collection kept."""
    from mb_live_monitor.config import GlacierConfig
    from mb_live_monitor.forcing.fill import SUBSTITUTE
    from mb_live_monitor.glacier.elevation_bands import ElevationBands
    from mb_live_monitor.io.netcdf import open_checked
    from mb_live_monitor.paths import GlacierPaths
    from mb_live_monitor.pipeline.context import GlacierContext
    from mb_live_monitor.pipeline.forcing import update_forcing
    from mb_live_monitor.pipeline.runs import run_forecast, run_historical
    from mb_live_monitor.tests import dummies  # noqa: F401  (registers dummy_model)

    fx.populate(server, [RUN0, RUN3], leads=range(0, 34), fields=FEW)
    fx.add_ch2(server, [CH2_RUN], fields=FEW)
    config = GlacierConfig.from_dict(
        {
            "id": "TEST-02",
            "name": "Mixed",
            "lat": TARGET[0],
            "lon": TARGET[1],
            "forcing": {
                "icon_ogd": {
                    "forecast_at": "05:30",
                    "options": {
                        "api_url": server.api_url,
                        "forecast_collection": "icon-ch2",
                        "workers": 4,
                    },
                }
            },
            "runs": [{"model": "dummy_model", "forcing": "icon_ogd"}],
        }
    )
    paths = GlacierPaths(tmp_path / "data", config.id)
    paths.ensure(config)
    ElevationBands([2900, 3000], [5e5, 5e5], 100.0).save(paths.elevation_bands_file)
    ctx = GlacierContext(config, paths)
    clock = {"now": T("2026-12-29T05:30")}
    monkeypatch.setattr(src_mod, "utc_now", lambda: clock["now"])

    out = update_forcing(ctx, "icon_ogd", now=clock["now"])
    assert out.state == "ok", out.message
    files = ctx.files("icon_ogd")
    future = open_checked(files.future)
    assert pd.Timestamp(future.time.values[-1]) == CH2_RUN + pd.Timedelta("119h")
    assert set(future["model"].values.tolist()) == {1, 2}
    assert future.attrs["forecast_collection"] == "icon-ch2"
    hist = open_checked(files.historical)
    assert set(hist["model"].values.tolist()) == {1}
    daily = open_checked(files.future_daily)
    assert "model" in daily and daily["model"].dtype.kind == "i"
    forecast_step = ctx.status()["steps"]["forcing:icon_ogd:forecast"]
    assert forecast_step["state"] == "ok" and forecast_step["message"] is None
    # the models run over the mixed forecast file
    hist_run = run_historical(ctx, config.runs[0], now=clock["now"])
    assert hist_run.state == "waiting", hist_run.message  # no complete day yet
    fc_run = run_forecast(ctx, config.runs[0], now=clock["now"])
    assert fc_run.state == "ok", fc_run.message
    future_smb = open_checked(paths.future_smb("dummy_model", "icon_ogd"))
    assert pd.Timestamp(future_smb.time.values[-1]) >= CH2_RUN + pd.Timedelta("4D")

    # both collections down two days later: the stored forecast bridges the
    # hours (the models go on); the forecast, stale by then, cannot be
    # fetched, which makes the update a failure the operator must see
    clock["now"] = T("2026-12-31T00:30")
    server.down.update({"icon-ch1": 503, "icon-ch2": 503})
    out = update_forcing(ctx, "icon_ogd", now=clock["now"])
    assert out.state == "failed", out.message
    assert "taken from stored forecasts" in out.message
    assert "forecast failed" in out.message and "icon-ch2" in out.message
    hist = open_checked(files.historical)
    own_end = RUN3 + pd.Timedelta("32h")
    bridged = hist.sel(time=slice(T("2026-12-29T06:00"), None))
    assert pd.Timestamp(bridged.time.values[-1]) == T("2026-12-31T00:00")
    assert set(bridged[flag_name("tas")].values.tolist()) == {SUBSTITUTE}
    assert set(bridged["model"].sel(time=slice(None, own_end)).values.tolist()) == {1}
    assert set(
        bridged["model"].sel(time=slice(own_end + HOUR, None)).values.tolist()
    ) == {2}
    assert int(bridged["lead"].sel(time=own_end + HOUR)) == 36
    # the next update asks the own collection again from the first bridged hour
    assert files.refetch_from(T("2026-12-29T21:00")) == T("2026-12-29T21:00")

    # ICON-CH1 back, ICON-CH2 still down, the forecast stale: a reduced
    # forecast, ok but visible in the status
    clock["now"] = T("2026-12-31T05:30")
    server.down.clear()
    server.down["icon-ch2"] = 503
    fx.populate(
        server,
        [T("2026-12-31T00:00"), T("2026-12-31T03:00")],
        leads=range(0, 34),
        fields=FEW,
    )
    out = update_forcing(ctx, "icon_ogd", now=clock["now"])
    assert out.state == "ok", out.message
    forecast_step = ctx.status()["steps"]["forcing:icon_ogd:forecast"]
    assert forecast_step["state"] == "ok"
    assert forecast_step["message"].startswith("reduced forecast: not continued")
    assert forecast_step["details"]["forecast_end"] == "2027-01-01T11:00"
    future = open_checked(files.future)
    assert set(future["model"].values.tolist()) == {1}
    assert future.attrs["forecast_warning"].startswith("not continued with icon-ch2")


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
    # the ICON-CH1 forecast continued with ICON-CH2 (a few hours of it)
    mixed = IconOgdSource(
        ForcingConfig(options={"forecast_collection": "icon-ch2"}),
        cache_dir=tmp_path / "cache",
    )
    fc2 = mixed.fetch_forecast(point, ["tas", "pr"], horizon="40h")
    hours = pd.DatetimeIndex(fc2.time.values)
    assert (hours[1:] - hours[:-1] == pd.Timedelta("1h")).all()
    codes = fc2["model"].values.tolist()
    assert codes[0] == 1 and codes[-1] == 2 and codes == sorted(codes)
    assert fc2.attrs["forecast_collection"] == "icon-ch2"
    assert 2000 < fc2.attrs["forecast_cell_height"] < 3600
    assert (tmp_path / "cache" / "icon-ch2" / "point.json").exists()
    assert 240 < float(fc2["tas"].mean()) < 300
