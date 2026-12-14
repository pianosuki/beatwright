"""Index active scene pages at exact half-open sprite boundaries."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import threading
import zlib
from bisect import bisect_right
from collections import Counter, OrderedDict, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, NotRequired, Self, TypedDict, cast

from beatwright.model import JsonObject
from beatwright.model.limits import artwork_limits
from beatwright.runtime.engine import ResourceDomain
from beatwright.runtime.timeline_io import TimelineCanceled as TimelineCanceled
from beatwright.runtime.timeline_io import _read_timeline_file as _read_timeline_file

if TYPE_CHECKING:
    from beatwright.runtime.scene import NativeDrawSession, ValidatedDrawScene

MAX_PAGE_BYTES = 32 * 1024 * 1024
MAX_TIMELINE_BYTES = 512 * 1024 * 1024
# Cap the index at 16384 sprites, the limit shared by the authored model and the storyboard
# reader.
MAX_TIMELINE_SPRITES = 16384
MAX_TIMELINE_PAGES = 8192
MAX_RETAINED_PAGES = 192
MAX_IDLE_PAGES = 32
# Bound the total uncompressed bytes of active and idle pages.
MAX_RETAINED_BYTES = 256 * 1024 * 1024
_DIGEST = re.compile(r"[0-9a-f]{64}")


class _TimelineRow(TypedDict):
    ordinal: int
    line: int
    id: str
    start_ms: int
    end_ms: int
    asset: str
    windows: NotRequired[list[list[int]]]


class _TimelinePage(TypedDict):
    sha256: str
    bytes: int
    rows: list[_TimelineRow]
    gzip_sha256: NotRequired[str]
    gzip_bytes: NotRequired[int]


class TimelineIndex:
    """Find active pages in draw order for a half-open time interval."""

    def __init__(self: Self, pages: Sequence[_TimelinePage]) -> None:
        if not isinstance(pages, (list, tuple)) or len(pages) > MAX_TIMELINE_PAGES:
            raise ValueError(
                f"Timeline holds {len(pages)} pages; the limit is {MAX_TIMELINE_PAGES}"
            )
        changes: defaultdict[int, Counter[int]] = defaultdict(Counter)
        sprite_count = 0
        for index, page in enumerate(pages):
            rows = page["rows"]
            if not isinstance(rows, (tuple, list)) or not 1 <= len(rows) <= 64:
                raise ValueError("Timeline page requires one to 64 rows")
            sprite_count += len(rows)
            if sprite_count > MAX_TIMELINE_SPRITES:
                raise ValueError(
                    f"Timeline holds {sprite_count} sprites; the limit is {MAX_TIMELINE_SPRITES}"
                )
            for row in rows:
                start, end = row["start_ms"], row["end_ms"]
                if type(start) is not int or type(end) is not int or not 0 <= start < end:
                    raise ValueError(f"Sprite {row['id']!r} lifetime must be positive")
                # Index each visible window of a pooled sprite separately.
                spans = [
                    (window[0], window[1])
                    for window in row.get("windows", ())
                    if isinstance(window, list)
                ]
                if spans and len(spans) != len(row.get("windows", ())):
                    raise ValueError(f"Sprite {row['id']!r} has malformed pooled windows")
                if not spans:
                    spans = [(start, end)]
                previous: int | None = None
                for first, last in spans:
                    if (
                        type(first) is not int
                        or type(last) is not int
                        or not start <= first < last <= end
                    ):
                        raise ValueError(
                            f"Sprite {row['id']!r} window {first}..{last} leaves its "
                            f"sprite span {start}..{end}"
                        )
                    if previous is not None and first <= previous:
                        raise ValueError(
                            f"Sprite {row['id']!r} pooled windows must ascend disjointly"
                        )
                    previous = last
                    changes[first][index] += 1
                    changes[last][index] -= 1

        self.times = sorted(changes)
        self.active_masks = []
        counts: Counter[int] = Counter()
        mask = 0
        for time in self.times:
            for index, change in changes[time].items():
                counts[index] += change
                if counts[index] > 0:
                    mask |= 1 << index
                else:
                    if counts[index] < 0:
                        raise ValueError("Unbalanced page lifetime")
                    mask &= ~(1 << index)
            self.active_masks.append(mask)
        if mask:
            raise ValueError("Unclosed page lifetime")

    def pages_at(self: Self, clock: Fraction | float) -> Iterator[int]:
        """Yield active page numbers in draw order for the requested time."""
        position = bisect_right(self.times, clock) - 1
        mask = self.active_masks[position] if position >= 0 else 0
        while mask:
            bit = mask & -mask
            yield bit.bit_length() - 1
            mask ^= bit


def read_timeline_page(directory: Path, page: _TimelinePage) -> ValidatedDrawScene:
    """Load a page by digest and verify its drawables against its index rows."""
    from beatwright.runtime.scene import validate_draw_scene

    payload = read_timeline_payload(directory, page)
    scene = validate_draw_scene(payload.decode())
    if len(scene.rects) != len(page["rows"]):
        raise ValueError("Timeline page row count differs from its manifest")
    for drawable, row in zip(scene.rects, page["rows"], strict=True):
        if (row["start_ms"], row["end_ms"]) != drawable.exact_window:
            raise ValueError("Timeline page window differs from its manifest")
        if drawable.id != f"source_{row['ordinal']}":
            raise ValueError("Timeline page draw order differs from its manifest")
    return scene


def read_timeline_payload(directory: Path, page: _TimelinePage) -> bytes:
    """Bound the decode and verify both digests before exposing page bytes."""
    digest = page["sha256"]
    size = page["bytes"]
    if type(digest) is not str or _DIGEST.fullmatch(digest) is None:
        raise ValueError("Invalid timeline page digest")
    if type(size) is not int or not 0 < size <= MAX_PAGE_BYTES:
        raise ValueError("Invalid timeline page size")
    encoded = "gzip_sha256" in page
    if encoded:
        encoded_digest = page["gzip_sha256"]
        encoded_size = page.get("gzip_bytes")
        if type(encoded_digest) is not str or _DIGEST.fullmatch(encoded_digest) is None:
            raise ValueError("Invalid timeline gzip digest")
        if type(encoded_size) is not int or not 0 < encoded_size <= MAX_PAGE_BYTES:
            raise ValueError("Invalid timeline gzip size")
        compressed = _read_timeline_file(
            directory / f"{encoded_digest}.json.gz", encoded_size, "page"
        )
        if (
            len(compressed) != encoded_size
            or hashlib.sha256(compressed).hexdigest() != encoded_digest
        ):
            raise ValueError("Timeline gzip bytes do not match its manifest")
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
                payload = stream.read(size + 1)
        except (OSError, EOFError, zlib.error) as error:
            raise ValueError("Invalid gzip timeline page") from error
    else:
        payload = _read_timeline_file(directory / f"{digest}.json", size, "page")
    if len(payload) != size or hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError("Timeline page bytes do not match its manifest")
    return payload


def sample_timeline_frame(
    directory: Path,
    pages: Sequence[_TimelinePage],
    index: TimelineIndex,
    clock: Fraction | float,
    *,
    canvas: tuple[int, int],
    stop: Callable[[], bool] | None = None,
) -> dict[str, object]:
    """Assemble a flat frame without retaining every active native plan."""

    def page_rows() -> Iterator[list[JsonObject]]:
        for number in index.pages_at(clock):
            if stop is not None and stop():
                raise TimelineCanceled("Timeline sampling canceled")
            with _open_page(directory, pages[number], canvas) as native:
                rows = cast("list[JsonObject]", native.sample(clock)["drawables"])
            yield rows

    return _assemble_frame(page_rows())


def still_frame(
    timeline: Path,
    time_ms: int,
    *,
    canvas: tuple[int, int],
    expected_sha256: str | None = None,
) -> JsonObject:
    """Load a published timeline and assemble the exact frame for a still."""
    digest, pages, index, recorded = _load_timeline(timeline)
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("Timeline manifest does not match the publication identity")
    if recorded != canvas:
        raise ValueError("Timeline canvas differs from project canvas")
    return cast(
        "JsonObject", sample_timeline_frame(timeline, pages, index, time_ms, canvas=recorded)
    )


def _validated_page(
    directory: Path, page: _TimelinePage, canvas: tuple[int, int]
) -> ValidatedDrawScene:
    from beatwright.model.composition import ENCODED_PROFILE
    from beatwright.runtime.scene import AffineDrawable

    scene = read_timeline_page(directory, page)
    if (scene.canvas_width, scene.canvas_height) != canvas:
        raise ValueError("Timeline page canvas differs from the timeline canvas")
    if (
        scene.composition is None
        or scene.composition.profile != ENCODED_PROFILE
        or scene.composition.passes
        or any(
            not isinstance(drawable, AffineDrawable) or drawable.kind != "image"
            for drawable in scene.rects
        )
    ):
        raise ValueError("Timeline pages require flat image composition")
    return scene


def _open_page(
    directory: Path,
    page: _TimelinePage,
    canvas: tuple[int, int],
    *,
    domain: ResourceDomain | None = None,
) -> NativeDrawSession:
    from beatwright.runtime.scene import open_native

    return open_native(_validated_page(directory, page, canvas), domain=domain)


def _read_ahead[A, T](
    reader: ThreadPoolExecutor, load: Callable[[A], T], numbers: Iterable[A]
) -> Iterator[T]:
    numbers = iter(numbers)
    future = reader.submit(load, next(numbers))
    for number in numbers:
        scene = future.result()
        future = reader.submit(load, number)
        yield scene
    yield future.result()


def _assemble_frame(page_rows: Iterable[list[JsonObject]]) -> dict[str, object]:
    from beatwright.model.composition import ENCODED_PROFILE

    drawables: list[JsonObject] = []
    assets: dict[str, tuple[int, int]] = {}
    pixels = 0
    for rows in page_rows:
        if len(drawables) + len(rows) > 1024:
            raise ValueError("Timeline frame exceeds 1024 active images")
        for row in rows:
            if row["opacity"] == 0:
                continue
            asset = row["asset"]
            digest = asset["capture_sha256"]
            dimensions = asset["pixel_width"], asset["pixel_height"]
            if digest not in assets:
                pixels += dimensions[0] * dimensions[1]
                if pixels > 16 * 1024 * 1024:
                    raise ValueError("Timeline frame exceeds 16 Mi decoded image pixels")
                assets[digest] = dimensions
            elif assets[digest] != dimensions:
                raise ValueError("Timeline artwork dimensions disagree for the same digest")
        drawables.extend(rows)
    return {"drawables": drawables, "passes": [], "composition_profile": ENCODED_PROFILE}


class TimelineSession:
    """Reuse plans from one manifest across seeks.

    Sequential exporters release plans as soon as they leave the frame. A preview may retain
    recently used plans up to `idle_bytes` of uncompressed scene data. Idle and active plans
    share the page and byte limits. The byte budget measures source bytes only.
    """

    def __init__(
        self: Self,
        directory: Path,
        *,
        expected_sha256: str | None = None,
        idle_bytes: int = 0,
    ) -> None:
        from beatwright.runtime.engine import native_module
        from beatwright.runtime.scene import MAX_PLAN_BYTES

        if type(idle_bytes) is not int or not 0 <= idle_bytes <= MAX_RETAINED_BYTES:
            raise ValueError(f"idle_bytes must be an integer from 0 to {MAX_RETAINED_BYTES}")
        self._idle_bytes = idle_bytes
        self._directory = directory.resolve()
        self.manifest_sha256, self._pages, self._index, self.canvas = _load_timeline(
            self._directory
        )
        if expected_sha256 is not None and self.manifest_sha256 != expected_sha256:
            raise ValueError("Timeline manifest does not match the publication identity")
        self.duration_ms = self._index.times[-1]
        self._domain = native_module().ResourceDomain(
            plans=MAX_RETAINED_PAGES,
            selections=MAX_RETAINED_PAGES,
            results=1,
            active_calls=1,
            plan_wire_bytes=MAX_RETAINED_BYTES,
            decoded_values=200_000,
            decoded_text_bytes=MAX_PLAN_BYTES,
        )
        self._lock = threading.Lock()
        self._closed = False
        self._sessions: OrderedDict[int, NativeDrawSession] = OrderedDict()

    def sample(
        self: Self, clock: Fraction | float, *, stop: Callable[[], bool] | None = None
    ) -> dict[str, object]:
        """Sample a flat frame and keep frequently used pages open."""
        with self._lock:
            if self._closed:
                raise ValueError("Timeline session is closed")
            active = tuple(self._index.pages_at(clock))
            active_bytes = sum(self._pages[n]["bytes"] for n in active)
            if len(active) > MAX_RETAINED_PAGES or active_bytes > MAX_RETAINED_BYTES:
                self._retire_except(set())
                return sample_timeline_frame(
                    self._directory, self._pages, self._index, clock, canvas=self.canvas, stop=stop
                )
            self._make_room(set(active), active_bytes)

            def page_rows(
                prepared: Iterator[ValidatedDrawScene] | None = None,
            ) -> Iterator[list[JsonObject]]:
                from beatwright.runtime.scene import open_native

                for number in active:
                    if stop is not None and stop():
                        raise TimelineCanceled("Timeline sampling canceled")
                    if number not in self._sessions:
                        if prepared is None:
                            plan = _open_page(
                                self._directory,
                                self._pages[number],
                                self.canvas,
                                domain=self._domain,
                            )
                        else:
                            scene = next(prepared)
                            if stop is not None and stop():
                                raise TimelineCanceled("Timeline sampling canceled")
                            plan = open_native(scene, domain=self._domain)
                        self._sessions[number] = plan
                    elif self._idle_bytes:
                        self._sessions.move_to_end(number)
                    yield cast(
                        "list[JsonObject]", self._sessions[number].sample(clock)["drawables"]
                    )

            missing = tuple(number for number in active if number not in self._sessions)
            if len(missing) < 2:
                return _assemble_frame(page_rows())

            def load(number: int) -> ValidatedDrawScene:
                return _validated_page(self._directory, self._pages[number], self.canvas)

            # Decode one page ahead while native loading releases the GIL.
            # Load native plans and append output in page order.
            with ThreadPoolExecutor(max_workers=1) as reader:
                return _assemble_frame(page_rows(_read_ahead(reader, load, missing)))

    def _make_room(self: Self, active: set[int], size: int) -> None:
        # Reserve even the missing active pages before loading the first one.
        # An oversized idle plan can give way to several smaller recent plans.
        space = min(self._idle_bytes, MAX_RETAINED_BYTES - size)
        slots = min(MAX_IDLE_PAGES, MAX_RETAINED_PAGES - len(active))
        if space and slots:
            for number in reversed(self._sessions):
                if number in active:
                    continue
                cost = self._pages[number]["bytes"]
                if cost <= space:
                    active.add(number)
                    space -= cost
                    slots -= 1
                    if not space or not slots:
                        break
        self._retire_except(active)

    def _retire_except(self: Self, active: set[int]) -> None:
        for number in self._sessions.keys() - active:
            self._sessions.pop(number).close()

    def close(self: Self) -> None:
        """Close all retained page evaluators."""
        with self._lock:
            self._closed = True
            self._retire_except(set())

    def __enter__(self: Self) -> Self:
        return self

    def __exit__(self: Self, *_: object) -> None:
        self.close()


def load_timeline(directory: Path) -> tuple[list[_TimelinePage], TimelineIndex, tuple[int, int]]:
    """Read the bounded timeline manifest and build its seek index."""
    _, pages, index, canvas = _load_timeline(directory)
    return pages, index, canvas


VERIFICATION_PROFILE = "beatwright.timeline_verification_v1"
VERIFICATION_FILE = ".verified.json"


def _verification_marker(
    directory: Path, expected_sha256: str, expected_canvas: tuple[int, int]
) -> dict[str, object] | None:
    path = directory / VERIFICATION_FILE
    try:
        if path.stat().st_size > 1024 * 1024:
            return None
        document = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    if (
        not isinstance(document, dict)
        or document.get("profile") != VERIFICATION_PROFILE
        or document.get("manifest_sha256") != expected_sha256
        or document.get("canvas") != list(expected_canvas)
        or not isinstance(document.get("result"), dict)
    ):
        return None
    return cast(dict[str, object], document["result"])


def _write_verification(
    directory: Path,
    expected_sha256: str,
    expected_canvas: tuple[int, int],
    result: dict[str, object],
) -> None:
    document = {
        "profile": VERIFICATION_PROFILE,
        "manifest_sha256": expected_sha256,
        "canvas": list(expected_canvas),
        "result": result,
    }
    path = directory / VERIFICATION_FILE
    try:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(document, sort_keys=True), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        return


def timeline_content_digest(manifest: Mapping[str, object]) -> str:
    """Hash the sampled content of a timeline independently of source provenance.

    A recompile that reuses every page keeps this digest, so a review-only project edit leaves
    playback tracks built from those pages valid.
    """
    pages = manifest.get("pages")
    if not isinstance(pages, list):
        raise ValueError("Timeline manifest has no page list")
    document = {
        "version": manifest.get("version"),
        "canvas": manifest.get("canvas"),
        "fidelity": manifest.get("fidelity"),
        "pages": [
            {key: page.get(key) for key in ("sha256", "bytes", "gzip_sha256", "gzip_bytes")}
            for page in pages
            if isinstance(page, dict)
        ],
    }
    return hashlib.sha256(
        json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def admit_timeline_pages(
    directory: Path,
    pages: Sequence[_TimelinePage],
    canvas: tuple[int, int],
    visit: Callable[[_TimelinePage, ValidatedDrawScene], None],
    *,
    stop: Callable[[], bool] | None = None,
) -> None:
    """Open every selected page in Rust, with one page of bounded read-ahead."""
    from beatwright.runtime.scene import open_native

    if not pages:
        return

    def load(page: _TimelinePage) -> ValidatedDrawScene:
        return _validated_page(directory, page, canvas)

    def check_cancel() -> None:
        if stop is not None and stop():
            raise TimelineCanceled("Timeline verification canceled")

    with ThreadPoolExecutor(max_workers=1) as reader:
        prepared = _read_ahead(reader, load, pages)
        for page in pages:
            check_cancel()
            scene = next(prepared)
            check_cancel()
            with open_native(scene) as native:
                visit(page, native.scene)


def verify_timeline(
    directory: Path,
    artwork_directory: Path,
    *,
    expected_sha256: str,
    expected_canvas: tuple[int, int],
    stop: Callable[[], bool] | None = None,
    reuse: bool = False,
) -> dict[str, object]:
    """Admit every native page and captured image in a publication candidate."""
    from beatwright.render.images import MAX_PNG_BYTES, _png, read_image
    from beatwright.runtime.path_timeline import PathSession, is_path_timeline
    from beatwright.runtime.scene import AffineDrawable

    if is_path_timeline(directory):
        with PathSession(
            directory, expected_sha256=expected_sha256, expected_canvas=expected_canvas, stop=stop
        ) as paths:
            return paths.report()
    max_artwork_bytes, max_artwork_pixels = artwork_limits()
    warnings: list[str] = []
    manifest_sha256, pages, _, canvas = _load_timeline(directory)
    if manifest_sha256 != expected_sha256:
        raise ValueError("Timeline manifest does not match the publication identity")
    if canvas != expected_canvas:
        raise ValueError("Timeline canvas differs from project canvas")
    if reuse:
        cached = _verification_marker(directory, expected_sha256, expected_canvas)
        if cached is not None:
            return cached
    assets: dict[str, tuple[int, int]] = {}
    pixels = encoded_bytes = 0
    over_pixels = False

    def inspect(page: _TimelinePage, scene: ValidatedDrawScene) -> None:
        nonlocal pixels, encoded_bytes, over_pixels
        for drawable in scene.rects:
            if not isinstance(drawable, AffineDrawable) or drawable.asset is None:
                raise ValueError("Timeline pages require captured image drawables")
            asset = drawable.asset
            digest = asset.capture_sha256
            dimensions = (asset.pixel_width, asset.pixel_height)
            if digest in assets:
                if assets[digest] != dimensions:
                    raise ValueError("Timeline artwork dimensions disagree for the same digest")
                continue
            pixels += dimensions[0] * dimensions[1]
            if pixels > max_artwork_pixels and not over_pixels:
                over_pixels = True
                warnings.append(
                    f"Timeline decoded artwork is {pixels / 1048576:.1f} Mi-pixels, "
                    f"over the {max_artwork_pixels / 1048576:.0f} Mi-pixel advisory"
                )
            remaining = max(max_artwork_bytes - encoded_bytes, MAX_PNG_BYTES)
            data = read_image(artwork_directory, asdict(asset), max_bytes=remaining)
            encoded_bytes += len(data)
            _, width, height = _png(data)
            if (width, height) != dimensions:
                raise ValueError("Timeline artwork dimensions changed during decode")
            assets[digest] = dimensions

    admit_timeline_pages(directory, pages, canvas, inspect, stop=stop)
    result = {
        "manifest_sha256": manifest_sha256,
        "canvas": list(canvas),
        "pages": len(pages),
        "drawables": sum(len(page["rows"]) for page in pages),
        "artwork": len(assets),
        "decoded_artwork_pixels": pixels,
        "encoded_artwork_bytes": encoded_bytes,
        "warnings": warnings,
    }
    _write_verification(directory, expected_sha256, expected_canvas, result)
    return result


def verify_timeline_publication(
    directory: Path,
    artwork_directory: Path,
    *,
    expected_sha256: str,
    expected_canvas: tuple[int, int],
    artwork: Mapping[str, Mapping[str, object]],
) -> dict[str, object]:
    """Check a published timeline whose pages and artwork were verified earlier.

    Reused pages come from a verified publication. New pages have already been reproduced.
    Compare page bytes with the manifest lengths and digests without decoding them again.
    """
    from beatwright.render.images import MAX_PNG_BYTES, read_image

    max_artwork_bytes, max_artwork_pixels = artwork_limits()
    warnings: list[str] = []
    manifest_sha256, pages, _, canvas = _load_timeline(directory)
    if manifest_sha256 != expected_sha256:
        raise ValueError("Timeline manifest does not match the publication identity")
    if canvas != expected_canvas:
        raise ValueError("Timeline canvas differs from project canvas")
    for page in pages:
        gzip_sha256 = page["gzip_sha256"]
        payload = _read_timeline_file(
            directory / f"{gzip_sha256}.json.gz", page["gzip_bytes"], "page"
        )
        if len(payload) != page["gzip_bytes"] or hashlib.sha256(payload).hexdigest() != gzip_sha256:
            raise ValueError("Published timeline page differs from its manifest")
    pixels = encoded_bytes = 0
    over_pixels = False
    for record in artwork.values():
        digest = str(record["capture_sha256"])
        descriptor = {
            "capture_sha256": digest,
            "pixel_width": record["pixel_width"],
            "pixel_height": record["pixel_height"],
        }
        remaining = max(max_artwork_bytes - encoded_bytes, MAX_PNG_BYTES)
        data = read_image(artwork_directory, descriptor, max_bytes=remaining)
        encoded_bytes += len(data)
        width = cast("int", record["pixel_width"])
        height = cast("int", record["pixel_height"])
        pixels += width * height
        if pixels > max_artwork_pixels and not over_pixels:
            over_pixels = True
            warnings.append(
                f"Timeline decoded artwork is {pixels / 1048576:.1f} Mi-pixels, "
                f"over the {max_artwork_pixels / 1048576:.0f} Mi-pixel advisory"
            )
    return {
        "manifest_sha256": manifest_sha256,
        "canvas": list(canvas),
        "pages": len(pages),
        "drawables": sum(len(page["rows"]) for page in pages),
        "artwork": len(artwork),
        "decoded_artwork_pixels": pixels,
        "encoded_artwork_bytes": encoded_bytes,
        "warnings": warnings,
    }


def _load_timeline(
    directory: Path,
) -> tuple[str, list[_TimelinePage], TimelineIndex, tuple[int, int]]:
    from beatwright.runtime.path_timeline import KIND, UNSUPPORTED, read_manifest

    digest, manifest = read_manifest(directory)
    if manifest.get("kind") == KIND:
        raise ValueError(UNSUPPORTED)
    if (
        type(manifest) is not dict
        or type(manifest.get("version")) is not int
        or manifest["version"] not in (1, 2)
    ):
        raise ValueError("Unsupported timeline manifest version")
    allowed = {"version", "source_sha256", "artwork_manifest_sha256", "canvas", "pages"}
    if not allowed <= set(manifest) <= allowed | {"fidelity"}:
        raise ValueError("Invalid timeline manifest fields")
    for key in ("source_sha256", "artwork_manifest_sha256"):
        value = manifest[key]
        if type(value) is not str or _DIGEST.fullmatch(value) is None:
            raise ValueError(f"Invalid timeline {key}")
    canvas = manifest.get("canvas")
    if (
        type(canvas) is not list
        or len(canvas) != 2
        or any(type(value) is not int or not 1 <= value <= 16384 for value in canvas)
    ):
        raise ValueError("Invalid timeline canvas")
    artwork_payload = _read_timeline_file(
        directory / "artwork-manifest.json", 32 * 1024 * 1024, "artwork manifest"
    )
    if hashlib.sha256(artwork_payload).hexdigest() != manifest["artwork_manifest_sha256"]:
        raise ValueError("Timeline artwork manifest does not match its pin")
    pages = cast("list[_TimelinePage]", manifest.get("pages"))
    _validate_page_metadata(pages, compressed=manifest["version"] == 2)
    index = TimelineIndex(pages)
    return digest, pages, index, (canvas[0], canvas[1])


def timeline_fidelity(directory: Path) -> list[dict[str, object]]:
    """Read the optional delivery-fidelity classes bound by the manifest digest."""
    from beatwright.runtime.scene import _strict_json

    payload = _read_timeline_file(directory / "manifest.json", 4 * 1024 * 1024, "manifest")
    manifest = _strict_json(payload)
    if type(manifest) is not dict:
        raise ValueError("Invalid timeline manifest")
    classes = manifest.get("fidelity", [])
    required = {"pixel_tolerance", "opacity_tolerance", "locked", "anchors_ms"}
    if (
        type(classes) is not list
        or len(classes) > 64
        or any(
            type(item) is not dict
            or set(item) - {"motion_budget", "time_tolerance_ms"} != required
            or type(item.get("time_tolerance_ms", 0)) not in (int, float)
            or not 0 <= item.get("time_tolerance_ms", 0) <= 0.5
            or type(item.get("anchors_ms")) is not list
            or any(
                type(t) is not int
                and not (
                    type(t) is list
                    and len(t) == 2
                    and type(t[0]) is int
                    and type(t[1]) is int
                    and t[1] > 1
                )
                for t in item["anchors_ms"]
            )
            or item.get("motion_budget", "combined") not in ("combined", "per_track")
            for item in classes
        )
    ):
        raise ValueError("Invalid timeline fidelity classes")
    return classes


def _validate_row_windows(row: Mapping[str, object], windows: object) -> None:
    """A pooled row's windows ascend disjointly inside the sprite's span."""
    start, end = row["start_ms"], row["end_ms"]
    if type(windows) is not list or not 1 <= len(windows) <= 4096:
        raise ValueError("Timeline row windows require one to 4096 entries")
    previous_end: int | None = None
    for window in windows:
        if (
            type(window) is not list
            or len(window) != 2
            or any(type(value) is not int for value in window)
        ):
            raise ValueError("Timeline row windows require [start_ms, end_ms] pairs")
        first, last = window
        if not start <= first < last <= end:
            raise ValueError(
                f"Timeline row window {first}..{last} leaves its sprite span {start}..{end}"
            )
        if previous_end is not None and first <= previous_end:
            raise ValueError("Timeline row windows must ascend disjointly")
        previous_end = last


def _validate_page_metadata(pages: object, *, compressed: bool) -> None:
    """Bound all declarations and verify their source order before selecting pages."""
    if type(pages) is not list or not 1 <= len(pages) <= 8192:
        raise ValueError("Timeline requires one to 8192 pages")
    seen_digests = set()
    total_bytes = total_encoded = ordinal = 0
    fields = {"sha256", "bytes", "rows"}
    if compressed:
        fields.update(("gzip_sha256", "gzip_bytes"))
    for page in pages:
        if type(page) is not dict or set(page) != fields:
            raise ValueError("Invalid timeline page fields")
        digest = page["sha256"]
        if type(digest) is not str or _DIGEST.fullmatch(digest) is None or digest in seen_digests:
            raise ValueError("Timeline page requires a unique lowercase SHA-256")
        seen_digests.add(digest)
        size = page["bytes"]
        if type(size) is not int or not 0 < size <= MAX_PAGE_BYTES:
            raise ValueError("Invalid timeline page size")
        total_bytes += size
        if total_bytes > MAX_TIMELINE_BYTES:
            raise ValueError("Timeline exceeds 512 MiB of declared page data")
        if compressed:
            encoded_digest = page["gzip_sha256"]
            encoded_size = page["gzip_bytes"]
            if type(encoded_digest) is not str or _DIGEST.fullmatch(encoded_digest) is None:
                raise ValueError("Invalid timeline gzip digest")
            if type(encoded_size) is not int or not 0 < encoded_size <= MAX_PAGE_BYTES:
                raise ValueError("Invalid timeline gzip size")
            total_encoded += encoded_size
            if total_encoded > MAX_TIMELINE_BYTES:
                raise ValueError("Timeline exceeds 512 MiB of gzip page data")
        rows = page["rows"]
        if type(rows) is not list or not 1 <= len(rows) <= 64:
            raise ValueError("Timeline page requires one to 64 rows")
        for row in rows:
            if (
                type(row) is not dict
                or not {"ordinal", "line", "id", "start_ms", "end_ms", "asset"} <= set(row)
                or set(row)
                - {"ordinal", "line", "id", "start_ms", "end_ms", "asset", "fidelity", "windows"}
            ):
                raise ValueError("Invalid timeline row fields")
            if type(row["id"]) is not str or not 1 <= len(row["id"]) <= 512:
                raise ValueError("Timeline row requires the authored drawable id")
            windows = row.get("windows")
            if windows is not None:
                _validate_row_windows(row, windows)
            if type(row["ordinal"]) is not int or row["ordinal"] != ordinal:
                raise ValueError("Timeline row ordinals must be consecutive in draw order")
            if type(row["line"]) is not int or row["line"] <= 0:
                raise ValueError("Timeline row requires a positive source line")
            if type(row["asset"]) is not str or not row["asset"]:
                raise ValueError("Timeline row requires an asset name")
            ordinal += 1
            if ordinal > MAX_TIMELINE_SPRITES:
                raise ValueError(
                    f"Timeline holds {ordinal} sprites; the limit is {MAX_TIMELINE_SPRITES}"
                )
