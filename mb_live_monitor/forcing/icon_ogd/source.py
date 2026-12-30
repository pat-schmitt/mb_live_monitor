"""The ``icon_ogd`` forcing source: ICON-CH1/CH2 from MeteoSwiss OGD.

Every hour of a series comes from the newest run that covers it, read as a
single grid cell straight from the GRIB2 files on the OGD storage (two
range requests per field, see :mod:`.grib2`): instantaneous variables at
lead ``h - run``, accumulated and averaged ones de-accumulated from the
leads ``h - run`` and ``h - run + 1`` and labelled at the interval start.
A run that is not complete yet, or no longer on the storage, is skipped
for the hours it cannot serve; the previous run takes them with a longer
lead. The forecast is the whole horizon of the newest complete run.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from ...exceptions import ForcingError
from ...io.atomic import write_json
from ...io.timeseries import TIME, utc_now
from ..base import ForcingSource, GridPoint
from ..fill import FLAG_ATTRS, MISSING, flag_name
from ..height import adjust_to_height, hurs_from_dewpoint
from ..registry import register
from . import grib2
from .grid import GridCache, NativeGrid, haversine_m, read_point_constants
from .ogd import RUN_HOURS, OgdClient, make_session

logger = logging.getLogger(__name__)

#: canonical variable -> the OGD fields it is made of
NEEDS: dict[str, tuple[str, ...]] = {
    "tas": ("T_2M",),
    "pr": ("TOT_PREC",),
    "prsn": ("SNOW_GSP", "GRAU_GSP"),
    "hurs": ("T_2M", "TD_2M"),
    "sfcWind": ("U_10M", "V_10M"),
    "ps": ("PS",),
    "rsds": ("ASOD_S",),
    "rlds": ("ATHD_S",),
    "clt": ("CLCT",),
}
#: non-canonical variables kept next to the canonical ones (``extras``)
EXTRA_NEEDS: dict[str, tuple[str, ...]] = {"snw": ("W_SNOW",)}
#: step type of every OGD field used (checked against the GRIB header)
KINDS: dict[str, str] = {
    "T_2M": "instant",
    "TD_2M": "instant",
    "U_10M": "instant",
    "V_10M": "instant",
    "PS": "instant",
    "CLCT": "instant",
    "W_SNOW": "instant",
    "TOT_PREC": "accum",
    "SNOW_GSP": "accum",
    "GRAU_GSP": "accum",
    "ASOD_S": "avg",
    "ATHD_S": "avg",
}
INTERVAL_KINDS = frozenset({"accum", "avg"})
HOUR = pd.Timedelta("1h")
#: the clock of the time budget (a module attribute so that tests can move it)
_clock = time.monotonic

Key = tuple[str, pd.Timestamp, int]  # (OGD field, run, lead)


class GridChanged(ForcingError):
    """A data message belongs to another grid than the selected cell."""


def _floor_run(when: pd.Timestamp, step_hours: int) -> pd.Timestamp:
    hours = (when.hour // step_hours) * step_hours
    return when.normalize() + pd.Timedelta(hours=hours)


def assign_runs(
    hours: Iterable[pd.Timestamp],
    available: dict[str, set[tuple[pd.Timestamp, int]]],
    kinds: dict[str, str],
) -> dict[pd.Timestamp, pd.Timestamp | None]:
    """The newest run serving every hour, or None when no run can.

    ``available`` maps an OGD field to the ``(run, lead)`` pairs on the
    storage. An hour ``h`` is served by run ``R <= h`` when every field is
    there at lead ``h - R`` and the interval fields also at ``h - R + 1``
    (lead 0 of an interval field may be absent: an accumulation starts at
    zero).
    """
    runs = sorted(
        {run for pairs in available.values() for run, _ in pairs}, reverse=True
    )
    out: dict[pd.Timestamp, pd.Timestamp | None] = {}
    for hour in hours:
        out[hour] = None
        for run in runs:
            if run > hour:
                continue
            lead = (hour - run) / HOUR
            if lead != int(lead):
                continue
            lead = int(lead)
            ok = True
            for field, pairs in available.items():
                if kinds[field] in INTERVAL_KINDS:
                    if (run, lead + 1) not in pairs or (
                        lead > 0 and (run, lead) not in pairs
                    ):
                        ok = False
                        break
                elif (run, lead) not in pairs:
                    ok = False
                    break
            if ok:
                out[hour] = run
                break
    return out


def _subset(
    available: dict[str, set[tuple[pd.Timestamp, int]]], fields: list[str]
) -> dict[str, set[tuple[pd.Timestamp, int]]]:
    return {f: available[f] for f in fields}


def interval_value(
    kind: str,
    lead: int,
    end: tuple[float, grib2.Header],
    start: tuple[float, grib2.Header] | None,
) -> float:
    """Hourly value of an accumulated or averaged field for the interval
    ``[lead, lead + 1)`` from the messages at ``lead + 1`` (``end``) and
    ``lead`` (``start``; None at lead 0)."""
    value_end, header_end = end
    if header_end.start_hour == lead:
        return float(value_end)  # the message already covers this hour
    if header_end.start_hour != 0:
        raise ForcingError(
            f"cannot make an hourly value from a {kind} over "
            f"{header_end.start_hour}-{header_end.end_hour} h"
        )
    value_start = 0.0 if start is None else float(start[0])
    if kind == "accum":
        return max(float(value_end) - value_start, 0.0)
    return float(value_end) * (lead + 1) - value_start * lead


@dataclass
class _Point:
    """The cached cell choice (``cache/point.json``)."""

    lat: float
    lon: float
    collection: str
    index: int
    grid_uuid: str
    cell_lat: float
    cell_lon: float
    cell_height: float
    distance_m: float
    reference_height: float
    pinned: bool
    offsets: dict[str, int]
    checked: str = ""

    def as_grid_point(self) -> GridPoint:
        return GridPoint(
            lat=self.cell_lat,
            lon=self.cell_lon,
            height=self.cell_height,
            index=self.index,
            distance_m=self.distance_m,
            meta={
                "grid_uuid": self.grid_uuid,
                "reference_height": self.reference_height,
                "collection": self.collection,
            },
        )


@register
class IconOgdSource(ForcingSource):
    """ICON-CH1 (or ICON-CH2) control run from MeteoSwiss Open Government Data.

    Options (``forcing.icon_ogd.options`` in ``glacier.yml``):

    ``collection``
        ``icon-ch1`` (default; 1 km, runs every 3 h, 33 h) or ``icon-ch2``
        (2 km, every 6 h, 120 h).
    ``cell_index``
        Pin a grid cell instead of taking the nearest centre (an integer
        index into the native grid; it must belong to the current grid).
    ``reference_height``
        Height (m) the series are adjusted to; default: the height of the
        first selected cell, kept across grid changes.
    ``adjust_heights``
        Adjust the series to the reference height when the cell's height
        differs (default true; see :mod:`mb_live_monitor.forcing.height`).
    ``lookback_hours``
        Hours fetched by the first update of a new file (default 24).
    ``workers``
        Parallel HTTP requests (default 8).
    ``extras``
        Keep the non-canonical variables snow water equivalent ``snw``,
        ``lead`` and ``model_height`` (default true).
    ``timeout``
        Seconds per HTTP request (default 60).
    ``method``
        ``range`` (default: one cell per file through range requests) or
        ``full`` (download every file and decode it whole, with the built-in
        reader, or with ecCodes for a packing it does not know; the download
        is also the automatic fallback when a range read fails).
    ``api_url``
        The STAC API root (default: the public one; for mirrors and tests).
    """

    name = "icon_ogd"
    extra = None
    description = "ICON-CH1/CH2 control run via MeteoSwiss Open Government Data"
    variables_available = frozenset(NEEDS)
    time_step = "1h"
    latency = "2h30min"
    supports_forecast = True
    supports_archive = False
    default_schedule = tuple(f"{h:02d}:30" for h in range(2, 24, 3))
    #: the storage keeps a run for 24 h; older hours cannot be improved
    refetch_hours = 27
    known_options = frozenset(
        {
            "collection",
            "cell_index",
            "reference_height",
            "adjust_heights",
            "lookback_hours",
            "workers",
            "extras",
            "timeout",
            "time_budget",
            "method",
            "api_url",
        }
    )

    def __init__(self, config=None, *, cache_dir=None) -> None:
        super().__init__(config, cache_dir=cache_dir)
        self.collection = self.str_option("collection", "icon-ch1", choices=RUN_HOURS)
        self.run_step, self.max_lead = RUN_HOURS[self.collection]
        self.workers = self.int_option("workers", 8, minimum=1)
        self.extras = self.bool_option("extras", True)
        self.adjust_heights = self.bool_option("adjust_heights", True)
        self.lookback_hours = self.int_option("lookback_hours", 24, minimum=1)
        self.method = self.str_option("method", "range", choices=("range", "full"))
        self.cell_index = (
            self.int_option("cell_index", 0, minimum=0)
            if self.options.get("cell_index") is not None
            else None
        )
        self.timeout = self.float_option("timeout", 60.0, minimum=0, exclusive=True)
        # the file reads of one fetch together: a hanging storage must not
        # hold the glacier's lock for hours
        self.time_budget = self.float_option(
            "time_budget", 900.0, minimum=0, exclusive=True
        )
        self._client: OgdClient | None = None
        self._reader: grib2.RangeReader | None = None
        self._point: _Point | None = None

    # -------------------------------------------------------------- plumbing

    @property
    def client(self) -> OgdClient:
        if self._client is None:
            kwargs = {"timeout": self.timeout}
            if self.options.get("api_url"):
                kwargs["api_url"] = str(self.options["api_url"])
            self._client = OgdClient(self.collection, session=make_session(), **kwargs)
        return self._client

    @property
    def reader(self) -> grib2.RangeReader:
        if self._reader is None:
            # file reads: fewer retries than the STAC search (a failed read
            # costs one hour at most, the fetch goes on) and a short connect
            # timeout; a header is a few kB, a cell a few bytes
            self._reader = grib2.RangeReader(
                make_session(retries=2), timeout=(min(10.0, self.timeout), self.timeout)
            )
        return self._reader

    @property
    def cache(self) -> Path:
        if self.cache_dir is None:
            raise ForcingError(f"forcing source {self.name!r} needs a cache directory")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        return self.cache_dir

    @property
    def grids(self) -> GridCache:
        return GridCache(self.cache)

    @property
    def point_file(self) -> Path:
        return self.cache / "point.json"

    def _now(self) -> pd.Timestamp:
        return utc_now()

    # ------------------------------------------------------------ grid point

    def _load_point(self) -> _Point | None:
        path = self.point_file
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return _Point(**data)
        except (ValueError, TypeError) as exc:
            logger.warning(
                "%s: unreadable %s (%s); the cell is searched again",
                self.name,
                path,
                exc,
            )
            return None

    def _save_point(self, point: _Point) -> None:
        point.checked = self._now().isoformat()
        write_json(self.point_file, point.__dict__)

    def _same_target(self, cached: _Point, lat: float, lon: float) -> bool:
        pinned = self.cell_index
        return (
            cached.collection == self.collection
            and abs(cached.lat - lat) < 1e-6
            and abs(cached.lon - lon) < 1e-6
            and cached.pinned == (pinned is not None)
            and (pinned is None or pinned == cached.index)
        )

    def grid_point(self, lat: float, lon: float) -> GridPoint:
        """The cell for ``lat, lon``: the cached choice when the current
        constants still show the same grid and height at that cell, else
        a fresh search (the constants are downloaded and cached per grid)."""
        cached = self._load_point()
        if cached is not None and self._same_target(cached, lat, lon):
            try:
                values, uuid, offsets = read_point_constants(
                    self.reader,
                    self.client.constants_url(),
                    cached.index,
                    cached.offsets,
                )
            except ForcingError as exc:
                logger.warning(
                    "%s: cannot check the grid against the current constants (%s); "
                    "using the cached cell %d",
                    self.name,
                    exc,
                    cached.index,
                )
                self._point = cached
                return cached.as_grid_point()
            unchanged = (
                uuid == cached.grid_uuid
                and bool(values)
                and abs(values["HSURF"] - cached.cell_height) < 0.01
                and abs(values["CLAT"] - cached.cell_lat) < 1e-5
                and abs(values["CLON"] - cached.cell_lon) < 1e-5
            )
            if unchanged:
                if offsets != cached.offsets:
                    cached.offsets = offsets
                    self._save_point(cached)
                self._point = cached
                return cached.as_grid_point()
            logger.warning(
                "%s: the grid or the height at cell %d changed (grid %s -> %s, "
                "height %.1f -> %.1f m); searching the cell again",
                self.name,
                cached.index,
                cached.grid_uuid[:8],
                uuid[:8],
                cached.cell_height,
                values.get("HSURF", float("nan")),
            )
            if uuid == cached.grid_uuid:
                # same grid, other heights: the cached grid file is stale
                grid = self.grids.fetch(self.client, self.reader)
            else:
                grid = self.grids.get(uuid) or self.grids.fetch(
                    self.client, self.reader
                )
        else:
            grid = self._current_grid()
        return self._select(grid, lat, lon, cached)

    def _current_grid(self) -> NativeGrid:
        """The grid of the current constants file (cached by UUID)."""
        try:
            header, _ = self.reader.read_header(self.client.constants_url())
        except grib2.NoRangeSupport as exc:
            # no range reads here: the whole file came with the request
            grid = NativeGrid.from_grib(exc.body, self.collection)
            grid.save(self.grids.path(grid.uuid))
            return grid
        except ForcingError:
            cached = self.grids.newest()
            if cached is None:
                raise
            logger.warning(
                "%s: constants not reachable; using the cached grid %s",
                self.name,
                cached.uuid[:8],
            )
            return cached
        return self.grids.get(header.grid_uuid) or self.grids.fetch(
            self.client, self.reader
        )

    def _select(
        self, grid: NativeGrid, lat: float, lon: float, cached: _Point | None
    ) -> GridPoint:
        pinned = self.cell_index
        if pinned is not None:
            index = grid.check_index(pinned)
            distance = float(haversine_m(lat, lon, grid.clat[index], grid.clon[index]))
        else:
            index, distance = grid.nearest(lat, lon)
        height = float(grid.hsurf[index])
        reference = self.float_option("reference_height", None)
        if reference is None:
            # the file's height base is the first cell's height, also when
            # the cell was pinned or the target moved slightly later on
            reference = cached.reference_height if cached is not None else height
        if cached is not None and (
            index != cached.index or abs(height - cached.cell_height) >= 0.01
        ):
            logger.warning(
                "%s: cell %d (%.1f m) replaces cell %d (%.1f m); the series stay "
                "at the reference height %.1f m%s",
                self.name,
                index,
                height,
                cached.index,
                cached.cell_height,
                reference,
                "" if self.adjust_heights else " (adjust_heights is off)",
            )
        point = _Point(
            lat=float(lat),
            lon=float(lon),
            collection=self.collection,
            index=index,
            grid_uuid=grid.uuid,
            cell_lat=float(grid.clat[index]),
            cell_lon=float(grid.clon[index]),
            cell_height=height,
            distance_m=distance,
            reference_height=float(reference),
            pinned=pinned is not None,
            offsets=dict(grid.offsets),
        )
        self._save_point(point)
        self._point = point
        logger.info(
            "%s: cell %d at %.5f N, %.5f E, %.1f m (%.0f m from the target)",
            self.name,
            index,
            point.cell_lat,
            point.cell_lon,
            height,
            distance,
        )
        return point.as_grid_point()

    def _point_for(self, point: GridPoint) -> _Point:
        """The cached record behind ``point`` (re-created when the cache is
        missing, e.g. a point from another process)."""
        if self._point is not None and self._point.index == point.index:
            return self._point
        cached = self._load_point()
        if cached is not None and cached.index == point.index:
            self._point = cached
            return cached
        raise ForcingError(
            "grid point was not selected by this source; call grid_point"
        )

    # ---------------------------------------------------------------- fields

    def _fields_for(self, names: list[str]) -> list[str]:
        """The OGD fields an hour needs to count as delivered."""
        fields: list[str] = []
        wanted = list(names)
        if self.adjust_heights and "tas" not in wanted:
            wanted.append("tas")  # the adjustment needs the temperature
        for name in wanted:
            for field in NEEDS[name]:
                if field not in fields:
                    fields.append(field)
        return fields

    def _extra_fields(self, required: list[str]) -> list[str]:
        """The fields of the extras: read when there, never a reason to
        drop an hour (the extra is missing and flagged instead)."""
        if not self.extras:
            return []
        return [
            f for fields in EXTRA_NEEDS.values() for f in fields if f not in required
        ]

    def _available(
        self, fields: list[str], since: pd.Timestamp
    ) -> tuple[dict[str, set[tuple[pd.Timestamp, int]]], dict[Key, str]]:
        found = self.client.search_many(fields, since=since, workers=self.workers)
        available = {f: set(found[f]) for f in fields}
        hrefs = {
            (f, run, lead): a.href
            for f in fields
            for (run, lead), a in found[f].items()
        }
        return available, hrefs

    def _read_one(self, href: str, index: int, key: Key) -> tuple[float, grib2.Header]:
        field, run, lead = key
        if self.method == "range":
            try:
                value, header = self.reader.read_cell(href, index)
            except grib2.CellOutsideField:
                raise  # another grid: downloading the file would not help
            except grib2.Grib2Error as exc:
                logger.info("%s: %s; downloading the file", self.name, exc)
                value, header = self._read_full(href, index)
        else:
            value, header = self._read_full(href, index)
        if header.ref_time != run or header.end_hour != lead:
            raise ForcingError(
                f"{field} run {run} lead {lead}: the file holds run {header.ref_time} "
                f"lead {header.end_hour}"
            )
        expected = KINDS[field]
        if (header.step_type in INTERVAL_KINDS) != (expected in INTERVAL_KINDS) or (
            header.step_type in INTERVAL_KINDS and header.step_type != expected
        ):
            raise ForcingError(
                f"{field}: expected a {expected} field, the file holds "
                f"{header.step_type}"
            )
        if header.member not in (None, 0):
            raise ForcingError(f"{field}: member {header.member}, not the control run")
        return value, header

    def _read_full(self, href: str, index: int) -> tuple[float, grib2.Header]:
        import uuid

        target = self.cache / f"download_{uuid.uuid4().hex}.grib2"
        try:
            self.reader.download(href, target)
            try:
                decoded = grib2.decode_file(target.read_bytes())
            except grib2.Grib2Error:
                # a packing this module does not decode: ecCodes, if installed
                messages = grib2.read_cell_eccodes(target, index)
            else:
                messages = []
                for header, values in decoded:
                    if not 0 <= index < values.size:
                        raise grib2.CellOutsideField(
                            f"cell {index} outside the field of {values.size} values"
                        )
                    messages.append((float(values[index]), header))
        finally:
            target.unlink(missing_ok=True)
        if len(messages) != 1:
            raise ForcingError(f"{len(messages)} messages in one OGD file")
        return messages[0]

    def _read_all(
        self, keys: list[Key], hrefs: dict[Key, str], index: int
    ) -> dict[Key, tuple[float, grib2.Header]]:
        deadline = _clock() + self.time_budget

        def task(key: Key) -> tuple[Key, tuple[float, grib2.Header] | ForcingError]:
            if _clock() > deadline:
                return key, ForcingError(
                    f"not read: the fetch exceeded its time budget of "
                    f"{self.time_budget:.0f} s"
                )
            try:
                return key, self._read_one(hrefs[key], index, key)
            except ForcingError as exc:
                return key, exc
            except Exception as exc:  # a malformed file must not abort the fetch
                logger.warning(
                    "%s: unexpected error reading %s: %s", self.name, key, exc
                )
                logger.debug("traceback of the read of %s", key, exc_info=True)
                return key, ForcingError(f"{type(exc).__name__}: {exc}")

        results: dict[Key, tuple[float, grib2.Header]] = {}
        failures: list[tuple[Key, ForcingError]] = []
        with ThreadPoolExecutor(min(self.workers, max(1, len(keys)))) as pool:
            for key, outcome in pool.map(task, keys):
                if isinstance(outcome, ForcingError):
                    failures.append((key, outcome))
                else:
                    results[key] = outcome
        self._last_errors: list[str] = []
        if not failures:
            return results
        if len(failures) > max(2, len(keys) // 10) or _clock() > deadline:
            # systemic (the storage is down, the budget is spent): a second
            # pass would only cost time, the next update tries again
            logger.warning(
                "%s: %d of %d reads failed, e.g. %s",
                self.name,
                len(failures),
                len(keys),
                failures[0][1],
            )
            self._last_errors = sorted({str(exc) for _, exc in failures})[:3]
            return results
        # a few failures: one retry each, a transient hiccup should not cost
        # an hour
        for key, _ in failures:
            if _clock() > deadline:
                self._last_errors.append(
                    f"retries skipped: the fetch exceeded its time budget of "
                    f"{self.time_budget:.0f} s"
                )
                break
            try:
                results[key] = self._read_one(hrefs[key], index, key)
            except Exception as exc:
                logger.warning("%s: %s %s lead %d: %s", self.name, *key, exc)
                self._last_errors.append(f"{type(exc).__name__}: {exc}")
        return results

    # -------------------------------------------------------------- assembly

    def _keys_for(
        self, assignment: dict[pd.Timestamp, pd.Timestamp], fields: list[str]
    ) -> list[Key]:
        keys: set[Key] = set()
        for hour, run in assignment.items():
            lead = int((hour - run) / HOUR)
            for field in fields:
                if KINDS[field] in INTERVAL_KINDS:
                    keys.add((field, run, lead + 1))
                    if lead > 0:
                        keys.add((field, run, lead))
                else:
                    keys.add((field, run, lead))
        # hour-major: when the time budget cuts a fetch short, the early
        # hours are complete instead of every hour lacking one field
        return sorted(keys, key=lambda k: (k[1], k[2], k[0]))

    def _assemble(
        self,
        point: GridPoint,
        names: list[str],
        assignment: dict[pd.Timestamp, pd.Timestamp],
        hrefs: dict[Key, str],
    ) -> xr.Dataset:
        """Read the fields of every assigned hour and build the dataset."""
        record = self._point_for(point)
        required = self._fields_for(names)
        fields = required + self._extra_fields(required)
        hours = sorted(assignment)
        keys = [k for k in self._keys_for(assignment, fields) if k in hrefs]
        results = self._read_all(keys, hrefs, record.index)
        # files of another grid than the selected cell: their hours are
        # dropped; when no hour is left on the cell's grid, the grid changed
        other = {h.grid_uuid for _, h in results.values()} - {record.grid_uuid}
        if other:
            foreign_runs = {
                key[1] for key, (_, h) in results.items() if h.grid_uuid in other
            }
            results = {
                key: value
                for key, value in results.items()
                if value[1].grid_uuid == record.grid_uuid
            }
            if not results:
                raise GridChanged(
                    f"the data belongs to grid {', '.join(u[:8] for u in other)}, "
                    f"the selected cell to grid {record.grid_uuid[:8]}"
                )
            logger.warning(
                "%s: run(s) %s belong to grid %s, the selected cell to grid %s; "
                "their hours are left out",
                self.name,
                ", ".join(r.strftime("%Y-%m-%dT%H:%MZ") for r in sorted(foreign_runs)),
                ", ".join(u[:8] for u in other),
                record.grid_uuid[:8],
            )

        raw: dict[str, np.ndarray] = {f: np.full(len(hours), np.nan) for f in fields}
        leads = np.full(len(hours), -1, dtype=np.int16)
        for i, hour in enumerate(hours):
            run = assignment[hour]
            lead = int((hour - run) / HOUR)
            leads[i] = lead
            for field in fields:
                try:
                    if KINDS[field] in INTERVAL_KINDS:
                        end = results[(field, run, lead + 1)]
                        start = results.get((field, run, lead)) if lead > 0 else None
                        if lead > 0 and start is None:
                            continue
                        raw[field][i] = interval_value(KINDS[field], lead, end, start)
                    else:
                        raw[field][i] = results[(field, run, lead)][0]
                except KeyError:
                    continue
                except ForcingError as exc:
                    # one odd message (e.g. an unexpected interval) costs
                    # this hour, not the fetch
                    logger.warning("%s: %s at %s: %s", self.name, field, hour, exc)
                    continue
        complete = np.ones(len(hours), dtype=bool)
        for field in required:
            complete &= np.isfinite(raw[field])
        if not complete.any():
            reasons = sorted(set(getattr(self, "_last_errors", [])))
            why = f" ({'; '.join(reasons[:3])})" if reasons else ""
            raise ForcingError(f"no hour could be read completely{why}")
        if not complete.all():
            logger.warning(
                "%s: %d hour(s) dropped (a field could not be read)",
                self.name,
                int((~complete).sum()),
            )
        for field in fields:
            if field not in required and not np.isfinite(raw[field][complete]).all():
                logger.info(
                    "%s: %s missing for %d hour(s); the extra is flagged",
                    self.name,
                    field,
                    int((~np.isfinite(raw[field][complete])).sum()),
                )
        index = pd.DatetimeIndex(
            [h for h, ok in zip(hours, complete, strict=True) if ok]
        )
        raw = {f: v[complete] for f, v in raw.items()}
        leads = leads[complete]

        data: dict[str, np.ndarray] = {}
        for name in names + (list(EXTRA_NEEDS) if self.extras else []):
            data[name] = self._derive(name, raw)
        if self.adjust_heights and "tas" not in data:
            data["tas"] = self._derive("tas", raw)
        ds = xr.Dataset(
            {k: (TIME, v.astype("float32")) for k, v in data.items()},
            coords={TIME: index.values},
        )
        if self.extras:
            ds["lead"] = (TIME, leads)
            ds["lead"].attrs.update(
                long_name="lead hour of the run the hour was taken from", units="h"
            )
            ds["model_height"] = (
                TIME,
                np.full(index.size, record.cell_height, dtype="float32"),
            )
            ds["model_height"].attrs.update(
                long_name="height of the grid cell", units="m"
            )
        for name in list(data):
            flags = np.zeros(index.size, dtype=np.int8)
            if name in EXTRA_NEEDS:
                flags[~np.isfinite(data[name])] = MISSING
            ds[flag_name(name)] = (TIME, flags)
            ds[flag_name(name)].attrs.update(FLAG_ATTRS)
        ds.attrs.update(point.as_attrs())
        ds.attrs.update(
            {
                "source": (
                    f"MeteoSwiss Open Government Data, {self.collection}, control run"
                ),
                "collection": self.collection,
                "grid_uuid": record.grid_uuid,
                "runs": ", ".join(
                    r.strftime("%Y-%m-%dT%H:%MZ")
                    for r in sorted(set(assignment.values()))
                ),
            }
        )
        if (
            self.adjust_heights
            and abs(record.cell_height - record.reference_height) >= 0.01
        ):
            ds = adjust_to_height(ds, record.cell_height, record.reference_height)
        ds.attrs["ref_hgt"] = record.reference_height
        ds.attrs["cell_height"] = record.cell_height
        if "tas" not in names:
            ds = ds.drop_vars(["tas", flag_name("tas")], errors="ignore")
        return self.check_output(ds, names, gaps_ok=True)

    @staticmethod
    def _derive(name: str, raw: dict[str, np.ndarray]) -> np.ndarray:
        if name == "tas":
            return raw["T_2M"]
        if name == "pr":
            return raw["TOT_PREC"]
        if name == "prsn":
            return raw["SNOW_GSP"] + raw["GRAU_GSP"]
        if name == "hurs":
            return np.asarray(hurs_from_dewpoint(raw["T_2M"], raw["TD_2M"]))
        if name == "sfcWind":
            return np.hypot(raw["U_10M"], raw["V_10M"])
        if name == "ps":
            return raw["PS"]
        if name == "rsds":
            return np.maximum(raw["ASOD_S"], 0.0)
        if name == "rlds":
            return raw["ATHD_S"]
        if name == "clt":
            return np.clip(raw["CLCT"], 0.0, 100.0)
        if name == "snw":
            return raw["W_SNOW"]
        raise ForcingError(f"no recipe for {name!r}")

    def _fetch(
        self,
        point: GridPoint,
        names: list[str],
        assignment: dict[pd.Timestamp, pd.Timestamp],
        hrefs: dict[Key, str],
    ) -> xr.Dataset:
        """:meth:`_assemble`, once more with a fresh cell after a grid change."""
        try:
            return self._assemble(point, names, assignment, hrefs)
        except GridChanged as exc:
            logger.warning("%s: %s; searching the cell again", self.name, exc)
            record = self._point_for(point)
            grid = self._current_grid()
            if grid.uuid == record.grid_uuid:
                raise  # the constants still show the old grid: nothing to select
            new_point = self._select(grid, record.lat, record.lon, record)
            return self._assemble(new_point, names, assignment, hrefs)

    # ------------------------------------------------------------- interface

    def fetch_latest(
        self,
        point: GridPoint,
        variables: Iterable[str],
        *,
        since: pd.Timestamp | None = None,
    ) -> xr.Dataset:
        names = self.check_variables(variables)
        now = self._now().floor("h")
        start = pd.Timestamp(since).floor("h") if since is not None else None
        if start is None or start > now:
            start = (
                now - pd.Timedelta(hours=self.lookback_hours) if start is None else now
            )
        hours = list(pd.date_range(start, now, freq="1h"))
        required = self._fields_for(names)
        fields = required + self._extra_fields(required)
        # the runs that serve these hours with the shortest leads first; the
        # older runs (up to the forecast length back) only when needed
        first_run = _floor_run(hours[0], self.run_step)
        available, hrefs = self._available(fields, first_run)
        assignment = assign_runs(hours, _subset(available, required), KINDS)
        if any(run is None for run in assignment.values()):
            oldest = hours[0] - pd.Timedelta(hours=self.max_lead)
            if oldest < first_run:
                available, hrefs = self._available(fields, oldest)
                assignment = assign_runs(hours, _subset(available, required), KINDS)
        served = {h: r for h, r in assignment.items() if r is not None}
        if not served:
            raise ForcingError(
                f"no run on the storage covers {hours[0]} to {hours[-1]} "
                f"(runs found: {len({r for p in available.values() for r, _ in p})})"
            )
        if len(served) < len(hours):
            logger.info(
                "%s: %d of %d hours not on the storage (yet)",
                self.name,
                len(hours) - len(served),
                len(hours),
            )
        return self._fetch(point, names, served, hrefs)

    def fetch_forecast(
        self,
        point: GridPoint,
        variables: Iterable[str],
        *,
        horizon: pd.Timedelta | str = "5D",
    ) -> xr.Dataset:
        names = self.check_variables(variables)
        horizon_h = int(pd.Timedelta(horizon) / HOUR)
        required = self._fields_for(names)
        fields = required + self._extra_fields(required)
        now = self._now().floor("h")
        # the newest complete run wins, but a late upload must not fail the
        # forecast while older complete runs are still on the storage
        since = _floor_run(now, self.run_step) - pd.Timedelta(hours=4 * self.run_step)
        available, hrefs = self._available(fields, since)
        runs = sorted({run for f in required for run, _ in available[f]}, reverse=True)
        target = min(self.max_lead, horizon_h)
        candidates: list[tuple[pd.Timestamp, list[pd.Timestamp]]] = []
        for run in runs:
            # the leads every required field has, contiguous from 0
            hours = []
            for lead in range(0, target + 1):
                ok = all(
                    (run, lead + 1) in available[f]
                    and (lead == 0 or (run, lead) in available[f])
                    if KINDS[f] in INTERVAL_KINDS
                    else (run, lead) in available[f]
                    for f in required
                )
                if not ok:
                    break
                hours.append(run + lead * HOUR)
            if len(hours) > self.run_step:
                candidates.append((run, hours))
            if len(hours) >= target:
                break  # the newest run that reaches the target wins
        if not candidates:
            raise ForcingError(
                f"no complete run on the storage since {since} "
                f"(runs found: {len(runs)})"
            )
        # a newer run still being uploaded must not replace a longer older one
        run, hours = max(candidates, key=lambda c: (len(c[1]), c[0]))
        if len(hours) <= target:
            logger.info(
                "%s: run %s is complete to lead %d only",
                self.name,
                run,
                len(hours) - 1,
            )
        if horizon_h < self.max_lead:
            logger.info("%s: forecast cut at %d h (horizon)", self.name, horizon_h)
        return self._fetch(point, names, dict.fromkeys(hours, run), hrefs)

    def fetch_archive(self, point, variables, t0, t1) -> xr.Dataset:
        raise ForcingError(
            f"forcing source {self.name!r} has no archive: the storage keeps a day "
            "of runs; use an archive source for the past"
        )
