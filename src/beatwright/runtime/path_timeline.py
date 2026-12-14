"""Read connected paths without importing a project's author modules."""

from __future__ import annotations

import base64
import hashlib
import io
import math
import re
import threading
import zlib
from bisect import bisect_right
from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path
from struct import Struct
from typing import Literal, Self

from PIL import Image

from beatwright.model import JsonObject
from beatwright.model.authoring import Canvas
from beatwright.model.path_exposure import Panorama, PathExposure, PathTint
from beatwright.model.scene import _strict_json
from beatwright.runtime.path_paint import PathCancellation, paint_sample
from beatwright.runtime.timeline_io import TimelineCanceled, _read_timeline_file

KIND = "connected_paths"
VERSION = 1
MAX_SAMPLES = 65_536
MAX_BYTES = 512 << 20
PAGE_BYTES = 8 << 20
PAGE_FRAMES = 32
HEADER = Struct("<II")
MAX_HEADER = 4096
MAX_PAGES = 8192
MAX_MANIFEST = 4 << 20
UNSUPPORTED = (
    "This timeline contains connected paths. Use build video for the native image. "
    "For osu! or sprite playback, compile a separate image timeline with wireframe()."
)


def read_manifest(directory: Path) -> tuple[str, JsonObject]:
    """Read one bounded manifest, including its exact file identity."""
    raw = _read_timeline_file(directory / "manifest.json", MAX_MANIFEST, "manifest")
    if len(raw) > MAX_MANIFEST:
        raise ValueError("Timeline manifest exceeds 4 MiB")
    try:
        doc = _strict_json(raw)
    except RecursionError as error:
        raise ValueError("Timeline manifest nested too deeply") from error
    if not isinstance(doc, dict):
        raise ValueError("Invalid timeline manifest")
    return hashlib.sha256(raw).hexdigest(), doc


def is_path_timeline(directory: Path) -> bool:
    """Select a reader. Each reader independently checks the manifest and its pin."""
    return (directory / "manifest.json").is_file() and read_manifest(directory)[1].get(
        "kind"
    ) == KIND


def _number(value: object, maximum: int, label: str) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"Invalid path timeline {label}")
    return value


def _sha(value: object) -> str:
    if type(value) is not str or not re.fullmatch("[a-f0-9]{64}", value):
        raise ValueError("Invalid path timeline digest")
    return value


@dataclass(frozen=True, slots=True)
class PathFile:
    """Only content-addressed regular files can enter a project."""

    digest: str
    size: int

    def read(self: Self, directory: Path) -> bytes:
        """Recheck the digest on every cache miss, including after publication."""
        data = _read_timeline_file(directory / (self.digest + ".bwp"), self.size, "path data")
        if len(data) != self.size or hashlib.sha256(data).hexdigest() != self.digest:
            raise ValueError("Path file does not match its manifest")
        return data


@dataclass(frozen=True, slots=True)
class _Record:
    time: Fraction
    exposure: PathExposure
    packet: bytes


def _metadata(data: bytes) -> tuple[Fraction, PathExposure]:
    try:
        doc = _strict_json(data)
        if not isinstance(doc, list) or len(doc) != 3:
            raise ValueError("Invalid path sample header")
        n, d, levels = doc
        if (
            type(n) is not int
            or type(d) is not int
            or d <= 0
            or n < 0
            or max(n.bit_length(), d.bit_length()) > 4096
            or math.gcd(n, d) != 1
            or not isinstance(levels, dict)
        ):
            raise ValueError("Invalid path sample time or exposure")
        for field in ("wipe", "fade", "cross_glow"):
            if levels.get(field) is not None:
                if type(levels[field]) is not list:
                    raise ValueError("Invalid path exposure")
                levels[field] = tuple(levels[field])
        tint = levels.get("tint")
        if tint is not None:
            if not isinstance(tint, dict) or type(tint.get("yuv")) is not list:
                raise ValueError("Invalid path tint")
            tint["yuv"] = tuple(tint["yuv"])
            if tint.get("ring") is not None:
                if type(tint["ring"]) is not list:
                    raise ValueError("Invalid path ring")
                tint["ring"] = tuple(tint["ring"])
            levels["tint"] = PathTint(**tint)
        return Fraction(n, d), PathExposure(**levels)
    except (TypeError, OverflowError, RecursionError) as error:
        raise ValueError("Invalid path sample header") from error


def _json_fields(fields: list[tuple[str, object]]) -> JsonObject:
    return {key: list(value) if isinstance(value, tuple) else value for key, value in fields}


@dataclass(frozen=True, slots=True)
class _Page:
    file: PathFile
    size: int

    def load(self: Self, directory: Path) -> tuple[_Record, ...]:
        compressed = self.file.read(directory)
        inflater = zlib.decompressobj()
        try:
            data = inflater.decompress(compressed, self.size + 1)
        except zlib.error as error:
            raise ValueError("Invalid compressed path page") from error
        if (
            len(data) != self.size
            or not inflater.eof
            or inflater.unused_data
            or inflater.unconsumed_tail
        ):
            raise ValueError("Invalid path page length or trailing data")
        records: list[_Record] = []
        pos = 0
        while pos < len(data):
            if len(records) >= PAGE_FRAMES or pos + HEADER.size > len(data):
                raise ValueError("Invalid path page framing")
            header, size = HEADER.unpack_from(data, pos)
            pos += HEADER.size
            if (
                not 1 <= header <= MAX_HEADER
                or not 8 <= size <= 4 << 20
                or pos + header + size > len(data)
            ):
                raise ValueError("Invalid path record bounds")
            time, levels = _metadata(data[pos : pos + header])
            pos += header
            records.append(_Record(time, levels, data[pos : pos + size]))
            pos += size
        return tuple(records)


class PathSession:
    """Verify all samples once, then keep at most four decoded pages for seeks."""

    def __init__(
        self: Self,
        directory: Path,
        *,
        expected_sha256: str | None = None,
        expected_canvas: tuple[int, int] | None = None,
        stop: Callable[[], bool] | None = None,
    ) -> None:
        digest, doc = read_manifest(directory)
        if expected_sha256 is not None and digest != expected_sha256:
            raise ValueError("Timeline manifest does not match the publication identity")
        self.manifest_sha256 = digest
        self._directory = directory
        if (
            set(doc)
            != {
                "kind",
                "version",
                "canvas",
                "fps",
                "max_work",
                "end_ms",
                "panorama",
                "pages",
                "source_sha256",
            }
            or doc["kind"] != KIND
            or type(doc["version"]) is not int
            or doc["version"] != VERSION
        ):
            raise ValueError("Invalid connected path timeline manifest")
        _sha(doc["source_sha256"])
        size = doc["canvas"]
        if type(size) is not list or len(size) != 2:
            raise ValueError("Invalid path timeline canvas")
        canvas = Canvas(*size)
        self.canvas = (canvas.width, canvas.height)
        if expected_canvas is not None and self.canvas != expected_canvas:
            raise ValueError("Timeline canvas differs from project canvas")
        if canvas.width % 2 or canvas.height % 2 or canvas.width * canvas.height > 16_777_216:
            raise ValueError("Connected path video needs even canvas dimensions up to 16 Mi-pixels")
        self.fps = _number(doc["fps"], 1000, "frame rate")
        self.duration_ms = _number(doc["end_ms"], 2**31 - 1, "duration")
        self._work = _number(doc["max_work"], 536_870_912, "work limit")
        self._texture: Panorama | None = None
        self._sky: PathFile | None = None
        sky = doc["panorama"]
        if sky is not None:
            if type(sky) is not dict or set(sky) != {"width", "height", "sha256"}:
                raise ValueError("Invalid path panorama")
            w, h = (_number(sky[k], 16384, k) for k in ("width", "height"))
            self._sky = PathFile(_sha(sky["sha256"]), _number(w * h, 1 << 24, "panorama size"))
            self._texture = Panorama(w, h, self._sky.read(directory))
        rows = doc["pages"]
        if type(rows) is not list or not 1 <= len(rows) <= MAX_PAGES:
            raise ValueError("Invalid path page count")
        self._pages: list[_Page] = []
        total = self._sky.size if self._sky else 0
        for row in rows:
            if type(row) is not dict or set(row) != {"sha256", "bytes", "decoded"}:
                raise ValueError("Invalid path page metadata")
            file = PathFile(
                _sha(row["sha256"]), _number(row["bytes"], PAGE_BYTES + 65536, "page size")
            )
            page = _Page(file, _number(row["decoded"], PAGE_BYTES, "decoded page size"))
            total += max(page.size, file.size)
            if total > MAX_BYTES:
                raise ValueError("Path timeline exceeds 512 MiB")
            self._pages.append(page)
        self._lock = threading.Lock()
        self._cache: OrderedDict[int, tuple[_Record, ...]] = OrderedDict()
        self._closed = False
        self._starts: list[Fraction] = []
        self._frames = 0
        self._runs = 0
        self._verify(stop)

    def _verify(self: Self, stop: Callable[[], bool] | None) -> None:
        # The Rust reader walks nested layers and validates every geometry
        # record even at reduced resolution. Full output still pays its own
        # work budget when the caller selects a delivery size.
        step = Fraction(1000, self.fps)
        previous = Fraction(-1)
        tick: Fraction | None = None
        w, h = self.canvas
        # Avoid a full-size probe for near-coprime canvas dimensions. Make
        # sure a very wide picture still rounds to at least one scanline.
        width = min(w, max(math.ceil(w / h), min(32, math.ceil(32 * w / h))))
        for i in range(len(self._pages)):
            if stop is not None and stop():
                raise TimelineCanceled("Timeline verification canceled")
            page = self._page(i)
            self._starts.append(page[0].time)
            for record in page:
                if stop is not None and stop():
                    raise TimelineCanceled("Timeline verification canceled")
                t = record.time
                if tick is None:
                    tick = math.ceil(t / step) * step
                if not previous < t < self.duration_ms or t > tick or self._frames >= MAX_SAMPLES:
                    raise ValueError("Path samples must increase and include every frame tick")
                if t == tick:
                    tick += step
                previous = t
                paint_sample(
                    record.packet,
                    self.canvas,
                    width,
                    self._work,
                    None,
                    self._texture,
                    record.exposure,
                    "gray8",
                )
                self._frames += 1
                self._runs += int.from_bytes(record.packet[4:8], "little")
        if tick is None or tick < self.duration_ms:
            raise ValueError("Path timeline is missing its final frame ticks")

    def files(self: Self) -> Iterator[PathFile]:
        """Enumerate exactly the files admitted during verification."""
        if self._sky is not None:
            yield self._sky
        for page in self._pages:
            yield page.file

    def report(self: Self) -> JsonObject:
        """Describe the verified representation independently of sprite counts."""
        pixels = self._sky.size if self._sky else 0
        return {
            "kind": KIND,
            "manifest_sha256": self.manifest_sha256,
            "canvas": list(self.canvas),
            "pages": len(self._pages),
            "samples": self._frames,
            "runs": self._runs,
            "fps": self.fps,
            "duration_ms": self.duration_ms,
            "artwork": int(bool(self._sky)),
            "decoded_artwork_pixels": pixels,
            "encoded_artwork_bytes": pixels,
            "warnings": [],
        }

    def _page(self: Self, index: int) -> tuple[_Record, ...]:
        with self._lock:
            if self._closed:
                raise ValueError("Path timeline is closed")
            if index not in self._cache:
                if len(self._cache) >= 4:
                    self._cache.popitem(last=False)
                self._cache[index] = self._pages[index].load(self._directory)
            self._cache.move_to_end(index)
            return self._cache[index]

    def _record(self: Self, time: Fraction | int) -> _Record | None:
        if self._closed:
            raise ValueError("Path timeline is closed")
        index = bisect_right(self._starts, time) - 1
        if index < 0 or time >= self.duration_ms:
            return None
        records = self._page(index)
        return records[bisect_right(records, time, key=lambda row: row.time) - 1]

    def inspect(self: Self, time: Fraction | int) -> JsonObject:
        """Describe the exact held sample at this instant."""
        record = self._record(time)
        return {
            "kind": KIND,
            "time_ms": str(time),
            "canvas": list(self.canvas),
            "sample_ms": str(record.time) if record else None,
            "packet_sha256": hashlib.sha256(record.packet).hexdigest() if record else None,
            "runs": int.from_bytes(record.packet[4:8], "little") if record else 0,
            "exposure": asdict(record.exposure, dict_factory=_json_fields) if record else None,
        }

    def render(
        self: Self,
        time: Fraction | int,
        *,
        width: int,
        format: Literal["rgb24", "yuv420p", "gray8"],
        cancel: PathCancellation | None = None,
    ) -> bytes:
        """Render the last sample at or before time, black outside the capture."""
        record = self._record(time)
        return paint_sample(
            record.packet if record else b"BWP1\0\0\0\0",
            self.canvas,
            width,
            self._work,
            cancel,
            self._texture,
            record.exposure if record else PathExposure(16, 235),
            format,
        )

    def preview(
        self: Self, time: Fraction, cancel: PathCancellation | None
    ) -> tuple[str, str, bytes]:
        """Send the held timestamp and omit neutral chroma on monochrome frames."""
        row = self._record(time)
        mode: Literal["gray8", "yuv420p"] = (
            "yuv420p" if row is not None and row.exposure.tint is not None else "gray8"
        )
        return (
            mode,
            str(row.time) if row is not None else "black",
            self.render(time, width=self.canvas[0], format=mode, cancel=cancel),
        )

    def png(self: Self, time: Fraction | int, *, cancel: PathCancellation | None = None) -> bytes:
        """Paint at the project canvas size for still inspection."""
        raw = self.render(time, width=self.canvas[0], format="rgb24", cancel=cancel)
        stream = io.BytesIO()
        Image.frombytes("RGB", self.canvas, raw).save(stream, format="PNG", compress_level=1)
        return stream.getvalue()

    def svg(self: Self, time: Fraction | int) -> str:
        """Embed the native raster in a portable, self-contained still."""
        width, height = self.canvas
        data = base64.b64encode(self.png(time)).decode("ascii")
        return f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"><image width="{width}" height="{height}" href="data:image/png;base64,{data}"/></svg>'

    def close(self: Self) -> None:
        """Release the cache and prevent further sampling."""
        with self._lock:
            self._closed = True
            self._cache.clear()
            self._texture = None

    def __enter__(self: Self) -> Self:
        return self

    def __exit__(self: Self, *_exc: object) -> None:
        self.close()
