"""Offline stand-ins for MeteoSwiss OGD: a GRIB2 encoder and a fake server.

The encoder writes messages in the layout of the OGD fields (unstructured
grid template 3.101, ensemble product templates 4.1 and 4.11, simple
packing), the server answers the STAC search, the collection assets and
range requests for the files of one or more collections, so the whole
source runs against it.
"""

from __future__ import annotations

import json
import math
import struct
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import numpy as np
import pandas as pd

GRID_UUID = "17643da2574959b644d254a3cd6e2bc0"
#: the grid of the second collection (ICON-CH2) in the tests
GRID_UUID_CH2 = "2b7c1e0f4a9d4c6e8f0a1b2c3d4e5f60"
#: OGD field -> (discipline, category, number, level type, level)
PARAMS: dict[str, tuple[int, int, int, int, float]] = {
    "T_2M": (0, 0, 0, 103, 2),
    "TD_2M": (0, 0, 6, 103, 2),
    "U_10M": (0, 2, 2, 103, 10),
    "V_10M": (0, 2, 3, 103, 10),
    "PS": (0, 3, 0, 1, 0),
    "CLCT": (0, 6, 1, 1, 0),
    "W_SNOW": (0, 1, 60, 1, 0),
    "TOT_PREC": (0, 1, 52, 1, 0),
    "SNOW_GSP": (0, 1, 56, 1, 0),
    "GRAU_GSP": (0, 1, 75, 1, 0),
    "ASOD_S": (0, 4, 7, 1, 0),
    "ATHD_S": (0, 5, 3, 1, 0),
    "CLAT": (0, 191, 1, 1, 0),
    "CLON": (0, 191, 2, 1, 0),
    "HSURF": (0, 3, 6, 1, 0),
}
_STAT_CODES = {"avg": 0, "accum": 1, "max": 2, "min": 3}


def _section(number: int, body: bytes) -> bytes:
    return (len(body) + 5).to_bytes(4, "big") + bytes([number]) + body


def pack_bits(values: np.ndarray, bits: int) -> bytes:
    total = 0
    for x in values:
        total = (total << bits) | int(x)
    n_bits = bits * len(values)
    if not n_bits:
        return b""
    pad = (-n_bits) % 8  # the last byte is padded with zero bits at the end
    return (total << pad).to_bytes((n_bits + pad) // 8, "big")


def encode_message(
    values,
    *,
    field: str,
    ref_time,
    lead: float,
    kind: str = "instant",
    start: float = 0.0,
    grid_uuid: str = GRID_UUID,
    bits: int = 16,
    ensemble: bool = True,
    member: int = 0,
    packing_template: int = 0,
) -> bytes:
    """One GRIB2 message like the OGD files (``kind`` ``instant``, ``accum``
    or ``avg``; an interval field covers ``start``..``lead`` hours)."""
    values = np.asarray(values, dtype=float)
    ref_time = pd.Timestamp(ref_time)
    discipline, category, number, level_type, level = PARAMS[field]
    n = values.size

    s1 = struct.pack(
        ">HHBBBHBBBBBBB",
        215,
        0,
        2,
        0,
        1,
        ref_time.year,
        ref_time.month,
        ref_time.day,
        ref_time.hour,
        ref_time.minute,
        ref_time.second,
        0,
        1,
    )
    s3 = (
        b"\x00"
        + n.to_bytes(4, "big")
        + b"\x00\x00"
        + (101).to_bytes(2, "big")
        + b"\x06"
        + (1).to_bytes(3, "big")
        + b"\x00"
        + bytes.fromhex(grid_uuid)
    )
    statistical = kind != "instant"
    template = {
        (False, False): 0,
        (False, True): 1,
        (True, False): 8,
        (True, True): 11,
    }[(statistical, ensemble)]
    start_h = start if statistical else lead
    s4 = (0).to_bytes(2, "big") + template.to_bytes(2, "big")
    s4 += bytes([category, number, 2, 0, 0]) + (0).to_bytes(2, "big") + b"\x00"
    s4 += b"\x01" + int(round(start_h)).to_bytes(4, "big")  # unit hour, forecast time
    s4 += bytes([level_type, 0]) + int(level).to_bytes(4, "big")
    s4 += b"\xff\xff" + b"\xff\xff\xff\xff"
    if ensemble:
        s4 += bytes([0, member, 11])
    if statistical:
        end = ref_time + pd.Timedelta(hours=lead)
        s4 += struct.pack(
            ">HBBBBB", end.year, end.month, end.day, end.hour, end.minute, 0
        )
        s4 += b"\x01" + (0).to_bytes(4, "big")
        s4 += bytes([_STAT_CODES[kind], 2, 1]) + int(round(lead - start_h)).to_bytes(
            4, "big"
        )
        s4 += b"\x01" + (0).to_bytes(4, "big")

    vmin, vmax = float(values.min()), float(values.max())
    if vmax == vmin or bits == 0:
        bits_used, scale_e, packed = 0, 0, np.zeros(0, dtype=np.uint64)
        reference = vmin
    else:
        scale_e = max(0, math.ceil(math.log2((vmax - vmin) / (2**bits - 1))))
        # a negative binary scale keeps precision for small ranges
        while (vmax - vmin) / 2.0 ** (scale_e - 1) <= 2**bits - 1 and scale_e > -20:
            scale_e -= 1
        reference = vmin
        packed = np.round((values - reference) / 2.0**scale_e).astype(np.uint64)
        bits_used = bits
    s5 = n.to_bytes(4, "big") + packing_template.to_bytes(2, "big")
    s5 += struct.pack(">f", reference)
    s5 += _sign_magnitude(scale_e, 2) + _sign_magnitude(0, 2) + bytes([bits_used, 0])
    s6 = b"\xff"
    data = pack_bits(packed, bits_used) if bits_used else b""
    body = (
        _section(1, s1)
        + _section(3, s3)
        + _section(4, s4)
        + _section(5, s5)
        + _section(6, s6)
        + _section(7, data)
    )
    total = 16 + len(body) + 4
    s0 = b"GRIB" + b"\x00\x00" + bytes([discipline, 2]) + total.to_bytes(8, "big")
    return s0 + body + b"7777"


def _sign_magnitude(value: int, length: int) -> bytes:
    magnitude = abs(value)
    if value < 0:
        magnitude |= 1 << (8 * length - 1)
    return magnitude.to_bytes(length, "big")


def decoded(values, bits: int = 16) -> np.ndarray:
    """The values as the encoder quantises them (what a reader gets back)."""
    from mb_live_monitor.forcing.icon_ogd import grib2

    buf = encode_message(values, field="T_2M", ref_time="2026-01-01", lead=0, bits=bits)
    header = grib2.parse_header(buf)
    return grib2.decode_values(header, buf[header.data_offset :])


# ------------------------------------------------------------------ server


@dataclass
class FakeStore:
    """The files of one collection: fields per (variable, run, lead) and
    the constants."""

    #: short name, e.g. ``icon-ch1``
    short: str
    files: dict[str, bytes] = field(default_factory=dict)
    #: (variable, run, lead) -> file name
    index: dict[tuple[str, pd.Timestamp, int], str] = field(default_factory=dict)

    @property
    def collection_id(self) -> str:
        return f"ch.meteoschweiz.ogd-forecasting-{self.short}"

    @property
    def constants_name(self) -> str:
        return f"horizontal_constants_{self.short}-eps.grib2"


@dataclass
class FakeOgd:
    """In-memory OGD serving one or more collections.

    ``files``, ``index`` and ``constants_name`` are those of the primary
    collection (``collection``); ``store()`` reaches the others.
    """

    collection: str = "ogd-forecasting-icon-ch1"
    page_size: int = 100
    range_supported: bool = True
    #: also list an ensemble member per file, whatever the search filter says
    serve_perturbed: bool = False
    #: HTTP status codes to answer before working normally (any request)
    fail_queue: list[int] = field(default_factory=list)
    #: collections (short names) that answer every request with this status
    down: dict[str, int] = field(default_factory=dict)
    requests: list[str] = field(default_factory=list)
    stores: dict[str, FakeStore] = field(default_factory=dict)
    _server: ThreadingHTTPServer | None = None

    def __post_init__(self) -> None:
        self.store(self.primary)

    # ------------------------------------------------------------ content

    @property
    def primary(self) -> str:
        return self.collection.replace("ogd-forecasting-", "")

    def store(self, short: str | None = None) -> FakeStore:
        """The store of a collection (created on first use)."""
        short = short or self.primary
        if short not in self.stores:
            self.stores[short] = FakeStore(short)
        return self.stores[short]

    @property
    def files(self) -> dict[str, bytes]:
        return self.store().files

    @property
    def index(self) -> dict[tuple[str, pd.Timestamp, int], str]:
        return self.store().index

    @property
    def constants_name(self) -> str:
        return self.store().constants_name

    def add_field(
        self, variable, run, lead, values, *, kind="instant", collection=None, **kwargs
    ):
        store = self.store(collection)
        run = pd.Timestamp(run)
        name = (
            f"{store.short}-eps-{run:%Y%m%d%H%M}-{lead}-{variable.lower()}-ctrl.grib2"
        )
        store.files[name] = encode_message(
            values, field=variable, ref_time=run, lead=lead, kind=kind, **kwargs
        )
        store.index[(variable, run, int(lead))] = name
        return name

    def remove_field(self, variable, run, lead, *, collection=None):
        store = self.store(collection)
        name = store.index.pop((variable, pd.Timestamp(run), int(lead)))
        store.files.pop(name, None)

    def set_constants(
        self,
        clat,
        clon,
        hsurf,
        *,
        grid_uuid=GRID_UUID,
        extra_first=True,
        collection=None,
    ):
        store = self.store(collection)
        parts = []
        if extra_first:
            # the real file starts with other fields; the scan has to skip them
            parts.append(
                encode_message(
                    np.zeros(len(hsurf)),
                    field="PS",
                    ref_time="2026-01-01",
                    lead=0,
                    grid_uuid=grid_uuid,
                    bits=0,
                )
            )
        for name, vals in (("HSURF", hsurf), ("CLON", clon), ("CLAT", clat)):
            parts.append(
                encode_message(
                    vals,
                    field=name,
                    ref_time="2026-01-01",
                    lead=0,
                    grid_uuid=grid_uuid,
                    bits=24,
                )
            )
        store.files[store.constants_name] = b"".join(parts)

    def _store_of_id(self, collection_id: str) -> FakeStore | None:
        for store in self.stores.values():
            if store.collection_id == collection_id:
                return store
        return None

    def _store_of_file(self, name: str) -> FakeStore | None:
        for store in self.stores.values():
            if name in store.files:
                return store
        return None

    # ------------------------------------------------------------- server

    @property
    def url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def api_url(self) -> str:
        return f"{self.url}/api/stac/v1"

    def start(self) -> FakeOgd:
        ogd = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # silence
                pass

            def _status(self, code: int) -> None:
                self.send_response(code)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _fail(self, short: str | None = None) -> bool:
                if ogd.fail_queue:
                    self._status(ogd.fail_queue.pop(0))
                    return True
                if short is not None and short in ogd.down:
                    self._status(ogd.down[short])
                    return True
                return False

            def _json(self, payload, status=200):
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                path = urlparse(self.path).path
                ogd.requests.append(f"POST {path}")
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
                wanted = (body.get("collections") or [""])[0]
                store = ogd._store_of_id(wanted)
                if self._fail(store.short if store else None):
                    return
                if not path.endswith("/search"):
                    return self._json({"message": "not found"}, 404)
                self._json(ogd.search(body))

            def do_GET(self):
                path = urlparse(self.path).path
                ogd.requests.append(f"GET {path}")
                if path.endswith("/assets"):
                    collection_id = path.rsplit("/", 2)[-2]
                    store = ogd._store_of_id(collection_id)
                    if self._fail(store.short if store else None):
                        return
                    if store is None:
                        return self._json({"message": "no such collection"}, 404)
                    return self._json(
                        {
                            "assets": [
                                {
                                    "id": store.constants_name,
                                    "href": f"{ogd.url}/files/{store.constants_name}",
                                }
                            ]
                        }
                    )
                if "/files/" in path:
                    name = path.rsplit("/", 1)[1]
                    store = ogd._store_of_file(name)
                    if self._fail(store.short if store else None):
                        return
                    data = store.files.get(name) if store else None
                    if data is None:
                        return self._status(404)
                    rng = self.headers.get("Range")
                    if rng and ogd.range_supported:
                        start, end = rng.replace("bytes=", "").split("-")
                        start = int(start)
                        end = min(int(end) if end else len(data) - 1, len(data) - 1)
                        chunk = data[start : end + 1]
                        self.send_response(206)
                        self.send_header(
                            "Content-Range", f"bytes {start}-{end}/{len(data)}"
                        )
                    else:
                        import hashlib

                        chunk = data
                        self.send_response(200)
                        self.send_header(
                            "X-Amz-Meta-Sha256", hashlib.sha256(data).hexdigest()
                        )
                    self.send_header("Content-Type", "application/grib")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                if self._fail():
                    return
                self._json({"message": "not found"}, 404)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    # ------------------------------------------------------------- search

    def search(self, body: dict) -> dict:
        variable = body.get("forecast:variable")
        ref = body.get("forecast:reference_datetime", "")
        page = int(body.get("page", 0))
        limit = int(body.get("limit", self.page_size))
        wanted = (body.get("collections") or [""])[0]
        store = self._store_of_id(wanted)
        index = store.index if store is not None else {}
        if "/" in ref:
            since = pd.Timestamp(ref.split("/")[0]).tz_localize(None)
            matches = [k for k in index if k[0] == variable and k[1] >= since]
        else:
            when = pd.Timestamp(ref).tz_localize(None)
            matches = [k for k in index if k[0] == variable and k[1] == when]
        matches.sort(key=lambda k: (k[1], k[2]))
        chunk = matches[page * limit : (page + 1) * limit]
        features = []
        for var, run, lead in chunk:
            name = index[(var, run, lead)]
            features.append(
                {
                    "id": name,
                    "properties": {
                        "forecast:reference_datetime": run.strftime(
                            "%Y-%m-%dT%H:%M:%SZ"
                        ),
                        "forecast:horizon": f"P0DT{lead:02d}H00M00S",
                        "forecast:variable": var,
                        "forecast:perturbed": False,
                        "expires": "2099-01-01T00:00:00Z",
                    },
                    "assets": {name: {"href": f"{self.url}/files/{name}"}},
                }
            )
            if self.serve_perturbed:
                member = name.replace("-ctrl", "-1")
                features.append(
                    {
                        "id": member,
                        "properties": {
                            **features[-1]["properties"],
                            "forecast:perturbed": True,
                        },
                        "assets": {member: {"href": f"{self.url}/files/{member}"}},
                    }
                )
        links = []
        if (page + 1) * limit < len(matches):
            links.append(
                {
                    "rel": "next",
                    "method": "POST",
                    "merge": True,
                    "href": f"{self.api_url}/search",
                    "body": {"page": page + 1},
                }
            )
        return {"type": "FeatureCollection", "features": features, "links": links}


# ---------------------------------------------------------------- scenario

#: a small grid around Hintereisferner: 5 x 5 cell centres
N_SIDE = 5


def small_grid(
    *, uuid: str = GRID_UUID, bump: float = 0.0, spacing: float = 0.01, n_side=N_SIDE
):
    """Cell centres and heights of a small grid; ``spacing`` in degrees
    (0.01 ~ the 1 km of ICON-CH1, 0.02 ~ ICON-CH2)."""
    lats = 46.78 + spacing * np.arange(n_side)
    lons = 10.74 + spacing * np.arange(n_side)
    clat, clon = (a.ravel() for a in np.meshgrid(lats, lons, indexing="ij"))
    hsurf = 2500.0 + 40.0 * np.arange(clat.size) + bump
    return clat, clon, hsurf


def field_values(variable: str, run, lead: int, n: int) -> np.ndarray:
    """Deterministic, plausible values of a field for every cell: a function
    of the valid time (so runs agree on it) plus a per-run offset that lets
    a test tell which run an hour came from."""
    run = pd.Timestamp(run)
    valid = run + pd.Timedelta(hours=lead)
    t = valid.hour + valid.dayofyear * 24
    cells = np.arange(n, dtype=float)
    run_mark = (run.hour // 3) * 0.01  # 0.00, 0.01, ... per run of the day
    if variable == "T_2M":
        return 268.0 + 3 * np.sin(2 * np.pi * t / 24) - 0.0065 * 40 * cells + run_mark
    if variable == "TD_2M":
        return 265.0 + 2 * np.sin(2 * np.pi * t / 24) - 0.0065 * 40 * cells + run_mark
    if variable == "U_10M":
        return 3.0 + 0.1 * cells + run_mark
    if variable == "V_10M":
        return -4.0 + 0.1 * cells
    if variable == "PS":
        return 72000.0 - 5 * cells + 100 * run_mark
    if variable == "CLCT":
        return np.clip(50 + 30 * np.sin(2 * np.pi * t / 24) + cells, 0, 100)
    if variable == "W_SNOW":
        return 300.0 + cells + lead
    if variable == "TOT_PREC":  # accumulation since the run start: 0.5 mm per hour
        return 0.5 * lead + 0.01 * cells * lead
    if variable == "SNOW_GSP":
        return 0.3 * lead + 0.01 * cells * lead
    if variable == "GRAU_GSP":
        return 0.1 * lead
    if variable == "ASOD_S":  # mean since the run start of 100 W m-2 per hour
        return np.full(n, 100.0 + 10 * run_mark) if lead else np.zeros(n)
    if variable == "ATHD_S":
        return np.full(n, 250.0 + cells * 0.1)
    raise KeyError(variable)


def populate(
    ogd: FakeOgd,
    runs,
    *,
    leads: range,
    fields=(
        "T_2M",
        "TD_2M",
        "U_10M",
        "V_10M",
        "PS",
        "CLCT",
        "W_SNOW",
        "TOT_PREC",
        "SNOW_GSP",
        "GRAU_GSP",
        "ASOD_S",
        "ATHD_S",
    ),
    grid_uuid: str = GRID_UUID,
    n: int = N_SIDE * N_SIDE,
    kinds=None,
    collection: str | None = None,
    **encode_kwargs,
) -> None:
    from mb_live_monitor.forcing.icon_ogd.source import KINDS

    kinds = kinds or KINDS
    for run in runs:
        for lead in leads:
            for name in fields:
                ogd.add_field(
                    name,
                    run,
                    lead,
                    field_values(name, run, lead, n),
                    kind=kinds[name],
                    grid_uuid=grid_uuid,
                    collection=collection,
                    **encode_kwargs,
                )


def add_ch2(ogd: FakeOgd, runs, *, leads: range = range(0, 121), **kwargs) -> None:
    """A second collection ``icon-ch2`` on the server: a coarser grid with
    its own UUID and heights 100 m above the ICON-CH1 cells, and the given
    runs."""
    if ogd.store("icon-ch2").constants_name not in ogd.store("icon-ch2").files:
        clat, clon, hsurf = small_grid(spacing=0.02, bump=100.0)
        ogd.set_constants(
            clat, clon, hsurf, grid_uuid=GRID_UUID_CH2, collection="icon-ch2"
        )
    populate(
        ogd, runs, leads=leads, grid_uuid=GRID_UUID_CH2, collection="icon-ch2", **kwargs
    )
