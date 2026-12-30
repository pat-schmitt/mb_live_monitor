"""GRIB2 messages of the OGD files, read without ecCodes.

The ICON fields on MeteoSwiss OGD are one message per file: an
unstructured grid (grid definition template 3.101 with the grid UUID), an
instantaneous (product template 4.0) or statistically processed (4.8)
field, simple packing (data representation template 5.0) and no bitmap.
The header is a few hundred bytes and the value of one grid cell sits at a
computable byte offset, so a point can be read from a remote file with two
HTTP range requests: the header and a handful of data bytes.

This module parses the header (:func:`parse_header`), decodes simple
packed values (:func:`decode_values`) and reads one cell of a remote file
(:class:`RangeReader`). A file in another packing is read by the ecCodes
fallback (:func:`read_cell_eccodes`), which needs the optional extra.
"""

from __future__ import annotations

import logging
import struct
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import numpy as np
import pandas as pd
import requests

from ...exceptions import ForcingError
from ...optional import require

logger = logging.getLogger(__name__)

#: bytes fetched for a header; the whole header of an OGD field is below 300
HEADER_BYTES = 4096
#: the largest header accepted before giving up (a local-use section)
MAX_HEADER_BYTES = 1 << 20

#: GRIB2 time unit indicator -> hours
_UNIT_HOURS: dict[int, float] = {
    0: 1 / 60,
    1: 1.0,
    2: 24.0,
    10: 3.0,
    11: 6.0,
    12: 12.0,
    13: 1 / 3600,
}
#: type of statistical processing (templates 4.8 and 4.11) -> step type
_STAT_TYPES: dict[int, str] = {0: "avg", 1: "accum", 2: "max", 3: "min"}
#: product definition template -> (statistically processed, ensemble member)
_PRODUCT_TEMPLATES: dict[int, tuple[bool, bool]] = {
    0: (False, False),
    1: (False, True),
    8: (True, False),
    11: (True, True),
}
#: typeOfFirstFixedSurface -> name
_LEVEL_TYPES: dict[int, str] = {
    1: "surface",
    101: "meanSea",
    103: "heightAboveGround",
    150: "generalVertical",
}


class Grib2Error(ForcingError):
    """A message this reader cannot handle (not GRIB2, unexpected template)."""


class CellOutsideField(Grib2Error):
    """The requested cell index lies beyond the field (another grid)."""


class NoRangeSupport(Grib2Error):
    """The server answered a range request with the whole file (``body``)."""

    def __init__(self, message: str, body: bytes) -> None:
        super().__init__(message)
        self.body = body


@dataclass(frozen=True)
class Header:
    """What the sections 0-6 of a message say."""

    discipline: int
    centre: int
    #: reference (run) time, naive UTC
    ref_time: pd.Timestamp
    #: (discipline, parameterCategory, parameterNumber)
    param: tuple[int, int, int]
    level_type: str
    level: float
    #: ``instant``, ``accum``, ``avg``, ``max`` or ``min``
    step_type: str
    #: start and end of the step in hours after ``ref_time`` (equal for
    #: an instantaneous field)
    start_hour: float
    end_hour: float
    n_points: int
    grid_uuid: str
    grid_template: int
    product_template: int
    #: perturbation number of an ensemble template (0 = control), else None
    member: int | None
    packing_template: int
    has_bitmap: bool
    reference_value: float
    binary_scale: int
    decimal_scale: int
    bits_per_value: int
    n_values: int
    #: offset of the first data byte (section 7, octet 6) in the message
    data_offset: int
    message_length: int

    @property
    def lead_hour(self) -> float:
        return self.end_hour

    @property
    def valid_time(self) -> pd.Timestamp:
        return self.ref_time + pd.Timedelta(hours=self.end_hour)

    @property
    def simple_packed(self) -> bool:
        return self.packing_template == 0 and not self.has_bitmap

    def scale(self, packed: np.ndarray | int) -> np.ndarray | float:
        """Physical value(s) of packed integer(s)."""
        return (self.reference_value + packed * 2.0**self.binary_scale) / (
            10.0**self.decimal_scale
        )


# -------------------------------------------------------------------- parsing


def _u(buf: bytes, start: int, length: int) -> int:
    return int.from_bytes(buf[start : start + length], "big")


def _signed(buf: bytes, start: int, length: int) -> int:
    """GRIB sign-magnitude integer (the top bit is the sign)."""
    raw = _u(buf, start, length)
    bits = 8 * length
    if raw >> (bits - 1):
        return -(raw & ((1 << (bits - 1)) - 1))
    return raw


def _hours(unit: int, value: int) -> float:
    try:
        return value * _UNIT_HOURS[unit]
    except KeyError:
        raise Grib2Error(f"unsupported time unit indicator {unit}") from None


def split_sections(buf: bytes) -> dict[int, tuple[int, int]]:
    """``{section number: (offset, length)}`` of one message's header.

    ``buf`` holds the start of the message; parsing stops at section 7 (the
    data), whose length is read from the section header. Raises
    :class:`Grib2Error` when ``buf`` is not GRIB2 or ends before section 7.
    """
    if len(buf) < 16 or buf[:4] != b"GRIB":
        raise Grib2Error("not a GRIB message")
    if buf[7] != 2:
        raise Grib2Error(f"GRIB edition {buf[7]}, only edition 2 is supported")
    sections: dict[int, tuple[int, int]] = {0: (0, 16)}
    pos = 16
    while pos + 5 <= len(buf):
        length = _u(buf, pos, 4)
        number = buf[pos + 4]
        if length < 5:
            raise Grib2Error(f"section {number} at byte {pos} has length {length}")
        sections[number] = (pos, length)
        if number == 7:
            return sections
        pos += length
    raise Grib2Error("header buffer ends before the data section")


def header_complete(buf: bytes) -> bool:
    """Whether ``buf`` holds a message start through its section 7 header."""
    try:
        split_sections(buf)
    except Grib2Error as exc:
        if "ends before" in str(exc):
            return False
        raise
    return True


def parse_header(buf: bytes) -> Header:
    """Parse the sections 0-6 (and the section 7 header) of one message."""
    sections = split_sections(buf)
    for number in (1, 3, 4, 5, 6, 7):
        if number not in sections:
            raise Grib2Error(f"message has no section {number}")
    discipline = buf[6]
    length = _u(buf, 8, 8)
    if length < 16 + 4:  # indicator section plus at least the end marker
        raise Grib2Error(f"implausible message length {length}")

    # section 1: identification
    s1, _ = sections[1]
    centre = _u(buf, s1 + 5, 2)
    try:
        ref_time = pd.Timestamp(
            year=_u(buf, s1 + 12, 2),
            month=buf[s1 + 14],
            day=buf[s1 + 15],
            hour=buf[s1 + 16],
            minute=buf[s1 + 17],
            second=buf[s1 + 18],
        )
    except ValueError as exc:
        raise Grib2Error(f"invalid reference time: {exc}") from None

    # section 3: grid definition
    s3, _ = sections[3]
    n_points = _u(buf, s3 + 6, 4)
    grid_template = _u(buf, s3 + 12, 2)
    grid_uuid = ""
    if grid_template == 101:
        # template 3.101: shape of earth (15), number of grid used (16-18),
        # number of grid in reference (19), UUID of the horizontal grid (20-35)
        grid_uuid = buf[s3 + 19 : s3 + 35].hex()

    # section 4: product definition
    s4, l4 = sections[4]
    product_template = _u(buf, s4 + 7, 2)
    if product_template not in _PRODUCT_TEMPLATES:
        raise Grib2Error(
            f"unsupported product definition template 4.{product_template}"
        )
    statistical, ensemble = _PRODUCT_TEMPLATES[product_template]
    category, number = buf[s4 + 9], buf[s4 + 10]
    unit = buf[s4 + 17]
    forecast_time = _u(buf, s4 + 18, 4)
    level_code = buf[s4 + 22]
    scale = _signed(buf, s4 + 23, 1)
    scaled = _u(buf, s4 + 24, 4)
    level = scaled / 10.0**scale if scaled != 0xFFFFFFFF else float("nan")
    level_type = _LEVEL_TYPES.get(level_code, str(level_code))
    start_hour = _hours(unit, forecast_time)
    # the ensemble templates insert three octets (type of ensemble forecast,
    # perturbation number, number of members) after the level block
    member = buf[s4 + 35] if ensemble else None
    stat_at = s4 + 34 + (3 if ensemble else 0)
    if not statistical:
        step_type = "instant"
        end_hour = start_hour
    else:
        if l4 < stat_at - s4 + 24:
            raise Grib2Error(f"template 4.{product_template} section is too short")
        n_ranges = buf[stat_at + 7]
        if n_ranges != 1:
            raise Grib2Error(
                f"{n_ranges} time ranges in template 4.{product_template}, expected 1"
            )
        stat = buf[stat_at + 12]
        step_type = _STAT_TYPES.get(stat)
        if step_type is None:
            raise Grib2Error(f"unsupported type of statistical processing {stat}")
        range_unit = buf[stat_at + 14]
        range_length = _u(buf, stat_at + 15, 4)
        end_hour = start_hour + _hours(range_unit, range_length)

    # section 5: data representation
    s5, _ = sections[5]
    n_values = _u(buf, s5 + 5, 4)
    packing_template = _u(buf, s5 + 9, 2)
    reference_value = binary_scale = decimal_scale = bits_per_value = 0
    if packing_template == 0:
        reference_value = struct.unpack(">f", buf[s5 + 11 : s5 + 15])[0]
        binary_scale = _signed(buf, s5 + 15, 2)
        decimal_scale = _signed(buf, s5 + 17, 2)
        bits_per_value = buf[s5 + 19]

    # section 6: bitmap
    s6, _ = sections[6]
    has_bitmap = buf[s6 + 5] != 255

    s7, _ = sections[7]
    return Header(
        discipline=discipline,
        centre=centre,
        ref_time=ref_time,
        param=(discipline, category, number),
        level_type=level_type,
        level=level,
        step_type=step_type,
        start_hour=start_hour,
        end_hour=end_hour,
        n_points=n_points,
        grid_uuid=grid_uuid,
        grid_template=grid_template,
        product_template=product_template,
        member=member,
        packing_template=packing_template,
        has_bitmap=has_bitmap,
        reference_value=float(reference_value),
        binary_scale=binary_scale,
        decimal_scale=decimal_scale,
        bits_per_value=bits_per_value,
        n_values=n_values,
        data_offset=s7 + 5,
        message_length=length,
    )


# ------------------------------------------------------------------- decoding


def unpack_bits(raw: bytes, bits: int, n: int, *, first_bit: int = 0) -> np.ndarray:
    """``n`` unsigned integers of ``bits`` bits each, packed big-endian in
    ``raw`` from bit ``first_bit`` on."""
    if bits <= 0 or n <= 0:
        return np.zeros(n, dtype=np.uint64)
    needed = (first_bit + n * bits + 7) // 8
    if len(raw) < needed:
        raise Grib2Error(f"{len(raw)} data bytes, {needed} needed")
    if first_bit == 0 and bits in (8, 16, 32):
        dtype = {8: ">u1", 16: ">u2", 32: ">u4"}[bits]
        return np.frombuffer(raw, dtype=dtype, count=n).astype(np.uint64)
    if first_bit == 0 and bits == 24:
        b = np.frombuffer(raw, dtype=np.uint8, count=3 * n).astype(np.uint64)
        return (b[0::3] << np.uint64(16)) | (b[1::3] << np.uint64(8)) | b[2::3]
    # general case, in chunks: the bit matrix of a million cells is large
    weights = np.left_shift(np.uint64(1), np.arange(bits - 1, -1, -1, dtype=np.uint64))
    out = np.empty(n, dtype=np.uint64)
    chunk = max(1, (1 << 22) // bits)
    for i in range(0, n, chunk):
        m = min(chunk, n - i)
        b0 = first_bit + i * bits
        first, last = b0 // 8, (b0 + m * bits + 7) // 8
        bits_of = np.unpackbits(np.frombuffer(raw, dtype=np.uint8, count=last)[first:])
        matrix = bits_of[b0 - 8 * first : b0 - 8 * first + m * bits].reshape(m, bits)
        out[i : i + m] = (matrix.astype(np.uint64) * weights).sum(axis=1)
    return out


def decode_values(header: Header, data: bytes) -> np.ndarray:
    """All values of a simple packed message from its data section bytes
    (the message from ``header.data_offset`` on)."""
    if not header.simple_packed:
        raise Grib2Error(
            f"data representation template 5.{header.packing_template}"
            + (" with bitmap" if header.has_bitmap else "")
            + " is not simple packing"
        )
    if header.bits_per_value == 0:
        return np.full(header.n_values, header.scale(0), dtype=np.float64)
    packed = unpack_bits(data, header.bits_per_value, header.n_values)
    return np.asarray(header.scale(packed.astype(np.float64)), dtype=np.float64)


def cell_byte_range(header: Header, index: int) -> tuple[int, int, int]:
    """``(first byte, number of bytes, bit offset in the first byte)`` of
    the packed value of cell ``index``, relative to the message start."""
    if not 0 <= index < header.n_values:
        raise CellOutsideField(
            f"cell {index} outside the field of {header.n_values} values"
        )
    bit = index * header.bits_per_value
    start = header.data_offset + bit // 8
    n_bytes = (bit % 8 + header.bits_per_value + 7) // 8
    return start, n_bytes, bit % 8


def cell_value(header: Header, raw: bytes, bit_offset: int) -> float:
    """Value of one cell from the bytes :func:`cell_byte_range` names."""
    if header.bits_per_value == 0:
        return float(header.scale(0))
    packed = unpack_bits(raw, header.bits_per_value, 1, first_bit=bit_offset)
    return float(header.scale(int(packed[0])))


def split_messages(buf: bytes) -> list[tuple[int, int]]:
    """``(offset, length)`` of every message of a GRIB file in memory."""
    out = []
    pos = 0
    while pos < len(buf):
        if buf[pos : pos + 4] != b"GRIB":
            raise Grib2Error(f"no GRIB message at byte {pos}")
        length = _u(buf, pos + 8, 8)
        if length < 16 or pos + length > len(buf):
            raise Grib2Error(f"message at byte {pos} claims {length} bytes")
        out.append((pos, length))
        pos += length
    return out


def decode_file(buf: bytes) -> list[tuple[Header, np.ndarray]]:
    """Headers and values of every message of a GRIB2 file in memory."""
    out = []
    for offset, length in split_messages(buf):
        message = buf[offset : offset + length]
        header = parse_header(message)
        out.append((header, decode_values(header, message[header.data_offset :])))
    return out


# -------------------------------------------------------------- remote reads


class RangeReader:
    """Reads parts of remote GRIB files with HTTP range requests."""

    def __init__(self, session: requests.Session, *, timeout: float = 60.0) -> None:
        self.session = session
        self.timeout = timeout

    def get_range(self, url: str, start: int, end: int) -> tuple[bytes, int]:
        """Bytes ``start..end`` (inclusive) of ``url`` and the file size.

        A server that ignores the range answers with the whole file; that
        body is handed on in :class:`NoRangeSupport` so that the caller can
        decode it instead of downloading the file a second time.
        """
        try:
            response = self.session.get(
                url, headers={"Range": f"bytes={start}-{end}"}, timeout=self.timeout
            )
            response.raise_for_status()
            content = response.content
        except requests.RequestException as exc:
            raise ForcingError(f"range request failed: {exc}") from exc
        if response.status_code != 206:
            raise NoRangeSupport("server does not support range requests", content)
        try:
            size = int(response.headers["Content-Range"].rsplit("/", 1)[1])
        except (KeyError, ValueError):
            raise Grib2Error("range response without Content-Range") from None
        return content, size

    def read_header(self, url: str, offset: int = 0) -> tuple[Header, int]:
        """Header of the message at ``offset`` and the file size."""
        n = HEADER_BYTES
        while True:
            buf, size = self.get_range(url, offset, offset + n - 1)
            if header_complete(buf) or len(buf) < n:
                return parse_header(buf), size
            n *= 4
            if n > MAX_HEADER_BYTES:
                raise Grib2Error("message header longer than a megabyte")

    def scan(self, url: str) -> list[tuple[int, Header]]:
        """Offsets and headers of every message of a remote file."""
        out: list[tuple[int, Header]] = []
        pos, size = 0, None
        while size is None or pos < size:
            header, size = self.read_header(url, pos)
            out.append((pos, header))
            pos += header.message_length
        return out

    def read_cell(
        self, url: str, index: int, *, offset: int = 0, single: bool = True
    ) -> tuple[float, Header]:
        """Value of cell ``index`` of the message at ``offset``.

        With ``single`` the file must hold exactly this one message (the
        OGD field files), otherwise :class:`Grib2Error` is raised.
        """
        try:
            header, size = self.read_header(url, offset)
        except NoRangeSupport as exc:
            if not single:
                raise  # a multi-message file: the caller uses the whole body
            # the whole file arrived: decode the message in memory
            messages = dict(split_messages(exc.body))
            if offset not in messages:
                raise Grib2Error(f"no message at byte {offset}") from None
            if single and offset == 0 and len(messages) != 1:
                raise Grib2Error(f"{len(messages)} messages in one file") from None
            message = exc.body[offset : offset + messages[offset]]
            header = parse_header(message)
            if not 0 <= index < header.n_values:
                raise CellOutsideField(
                    f"cell {index} outside the field of {header.n_values} values"
                ) from None
            values = decode_values(header, message[header.data_offset :])
            return float(values[index]), header
        if single and offset == 0 and header.message_length != size:
            raise Grib2Error(
                f"file holds more than one message ({size} bytes, first message "
                f"{header.message_length})"
            )
        if not header.simple_packed:
            raise Grib2Error(
                f"data representation template 5.{header.packing_template}"
                + (" with bitmap" if header.has_bitmap else "")
            )
        if header.bits_per_value == 0:
            return cell_value(header, b"", 0), header
        start, n_bytes, bit = cell_byte_range(header, index)
        raw, _ = self.get_range(url, offset + start, offset + start + n_bytes - 1)
        return cell_value(header, raw, bit), header

    def download(self, url: str, target: Path) -> Path:
        """Download a whole file to ``target`` (temporary name, then rename),
        verifying the SHA-256 the OGD storage sends when present."""
        import hashlib

        from ...io.atomic import atomic_replace

        try:
            with self.session.get(url, stream=True, timeout=self.timeout) as response:
                response.raise_for_status()
                expected = response.headers.get("X-Amz-Meta-Sha256")
                hasher = hashlib.sha256()
                with atomic_replace(target) as tmp, open(tmp, "wb") as handle:
                    for chunk in response.iter_content(1 << 16):
                        handle.write(chunk)
                        hasher.update(chunk)
                    if expected is not None and expected != hasher.hexdigest():
                        raise ForcingError(
                            f"checksum mismatch downloading {_name(url)}"
                        )
        except requests.RequestException as exc:
            raise ForcingError(f"download of {_name(url)} failed: {exc}") from exc
        return target


def _name(url: str) -> str:
    return Path(urlparse(url).path).name


def read_cell_eccodes(path: Path, index: int) -> list[tuple[float, Header]]:
    """Value of cell ``index`` of every message of a local file, decoded by
    ecCodes (the fallback for packings this module does not decode)."""
    eccodes = require("eccodes", extra="icon_ogd", purpose="decoding this GRIB packing")
    out = []
    buf = Path(path).read_bytes()
    for offset, length in split_messages(buf):
        header = parse_header(buf[offset : offset + length])
        handle = eccodes.codes_new_from_message(bytes(buf[offset : offset + length]))
        try:
            values = eccodes.codes_get_values(handle)
        finally:
            eccodes.codes_release(handle)
        if not 0 <= index < len(values):
            raise Grib2Error(f"cell {index} outside the field of {len(values)} values")
        out.append((float(values[index]), header))
    return out
