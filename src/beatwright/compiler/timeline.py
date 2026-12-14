"""Compile an authored Timeline into bounded flat image-only pages.

The worker compiles contiguous item runs into pages within the reader's frame limits.
The parent verifies pages through the playback reader and publishes them by digest.
Before lowering, each page assigns ``source_{ordinal}`` IDs to its drawables. The manifest
keeps authored IDs for diagnostics.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, cast

from beatwright.compiler.page_cache import PageCache, page_input_sha256, write_page_index
from beatwright.model.animation import Curve, Tween, _time
from beatwright.model.encoding import encoded
from beatwright.model.scene import ImageAsset
from beatwright.runtime.scene import AffineDrawable

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from beatwright.compiler.worker import CodeContext
    from beatwright.model.animation import AuthorInstant
    from beatwright.model.authoring import (
        Canvas,
        Fidelity,
        Timeline,
    )
    from beatwright.model.authoring import (
        Image as ImageRecord,
    )
    from beatwright.model.authoring import (
        Text as TextRecord,
    )
    from beatwright.model.text import TextRasterTarget
    from beatwright.render.scene import DrawScene

type _Item = ImageRecord | TextRecord

MAX_ACTIVE_IMAGES = 1024
MAX_PAGE_ITEMS = 64
# Keep the authored curve segments well below the reader's limit of 200k decoded values per page
# so lowering stays within the decode budget.
MAX_PAGE_SEGMENTS = 2_500
# Page wires stay under the reader's 32 MiB page cap with room for gzip framing. Split oversized
# runs recursively before lowering.
MAX_PAGE_WIRE_BYTES = 24 * 1024 * 1024
TIMELINE_VERSION = 2


class TimelineCompileError(ValueError):
    """The authored Timeline cannot compile within the delivery bounds."""


def _time_ms(value: AuthorInstant, label: str) -> Fraction:
    return _time(value, label)


def _item_lifetimes(item: _Item) -> tuple[tuple[Fraction, Fraction], ...]:
    """Return the drawable's visibility windows, including every window for a pooled item."""
    windows = (item.during, *item.windows)
    return tuple(
        (
            _time_ms(window[0], "Timeline start"),
            _time_ms(window[1], "Timeline end"),
        )
        for window in windows
    )


def _item_window(item: _Item) -> tuple[Fraction, Fraction]:
    """Return the union window spanned by the lowered drawable and its sprite."""
    lifetimes = _item_lifetimes(item)
    return lifetimes[0][0], lifetimes[-1][1]


def _check_curve_windows(items: Sequence[_Item]) -> None:
    """Reject property curves that extend beyond their drawable's window.

    The direct osu! path binds each curve to the drawable's exact window and rejects
    out-of-window segments at delivery. The compiler checks every curve so authors get the
    drawable, property and both clocks before running `build osu`.
    """
    for item in items:
        pooled = bool(item.windows)
        if pooled:
            # Opacity steps are exact when each segment stays inside one window.
            # Transform curves can move the sprite between visible windows.
            lifetimes = _item_lifetimes(item)
            properties: tuple[tuple[str, object], ...] = (
                ("position", item.transform.position),
                ("pivot", item.transform.pivot),
                ("rotation", item.transform.rotation),
                ("shear", item.transform.shear),
                ("scale", item.transform.scale),
                ("tint", item.tint),
            )
            for name, value in properties:
                _check_within(name, value, item.id, lifetimes[0][0], lifetimes[-1][1])
            _check_pooled_opacity(item.id, item.opacity, lifetimes)
        else:
            start, end = _item_window(item)
            transform = item.transform
            properties = (
                ("position", transform.position),
                ("pivot", transform.pivot),
                ("rotation", transform.rotation),
                ("shear", transform.shear),
                ("scale", transform.scale),
                ("opacity", item.opacity),
                ("tint", item.tint),
            )
            for name, value in properties:
                _check_within(name, value, item.id, start, end)


def _check_pooled_opacity(
    item_id: str, value: object, lifetimes: tuple[tuple[Fraction, Fraction], ...]
) -> None:
    """Every opacity segment of a pooled item must sit inside one window."""
    if type(value) is not Curve:
        return
    for segment in value.segments:
        start, end = (
            (_time_ms(segment.start, "Curve segment"), _time_ms(segment.end, "Curve segment"))
            if isinstance(segment, Tween)
            else (_time_ms(segment.at, "Curve segment"),) * 2
        )
        if any(first <= start and end <= last for first, last in lifetimes):
            continue
        raise TimelineCompileError(
            f"Timeline item {item_id!r} opacity segment at {start}..{end} ms crosses a "
            "pooled window edge. Keep each segment inside one window so the handover "
            "gate stays exact"
        )


def _check_within(name: str, value: object, item_id: str, start: Fraction, end: Fraction) -> None:
    if type(value) is not Curve:
        return
    for segment in value.segments:
        instants = (segment.start, segment.end) if isinstance(segment, Tween) else (segment.at,)
        for instant in instants:
            at = _time_ms(instant, "Curve segment")
            if not start <= at <= end:
                raise TimelineCompileError(
                    f"Timeline item {item_id!r} {name} runs at {at} ms outside its "
                    f"window {start}..{end} ms. The direct path binds each curve to "
                    "its drawable's window. Give this drawable a curve that spans it"
                )


def sweep_peak(items: Sequence[_Item]) -> int:
    """Count the most lifetimes visible at any instant.

    Count pooled windows separately. The delivery's active plans see at most one visible window
    per pooled item at any time.
    """
    events: list[tuple[Fraction, int]] = []
    for item in items:
        for start, end in _item_lifetimes(item):
            if end <= start:
                raise TimelineCompileError(f"Timeline item {item.id!r} needs a positive window")
            if start < 0:
                raise TimelineCompileError(
                    f"Timeline item {item.id!r} starts at {start} ms, before the render window "
                    "opens at 0. Give it a start at or after 0 ms"
                )
            events.append((start, 1))
            events.append((end, -1))
    active = peak = 0
    for _, change in sorted(events, key=lambda pair: (pair[0], pair[1])):
        active += change
        peak = max(peak, active)
    return peak


def build_pages(
    context: CodeContext,
    timeline: Timeline,
    target: TextRasterTarget,
    page_directory: Path,
    previous: PageCache | None = None,
) -> dict[str, object]:
    """Lower timeline item runs into page wires and manifest rows.

    Args:
        context: The captured project context resolving assets and text.
        timeline: The authored flat timeline record.
        target: The text raster density for the delivery reference grid.
        page_directory: Worker-owned directory receiving page payload files.
        previous: Verified pages from the project's previous compiled timeline.

    Returns:
        A summary with per-page digests and rows for parent verification.
    """
    items = timeline.items
    if (timeline.canvas.width, timeline.canvas.height) != (context.width, context.height):
        raise TimelineCompileError("Timeline canvas must match the project canvas")
    _check_curve_windows(items)
    peak = sweep_peak(items)
    if peak > MAX_ACTIVE_IMAGES:
        raise TimelineCompileError(
            f"Timeline frame reaches {peak} active images, and the limit is {MAX_ACTIVE_IMAGES}"
        )
    ordered = [
        item
        for _, item in sorted(
            enumerate(items), key=lambda pair: (getattr(pair[1], "order", 0), pair[0])
        )
    ]
    classes: list[dict[str, object]] = []
    named: list[tuple[_Item, int | None]] = []
    authored_ids = tuple(item.id for item in ordered)
    for ordinal, item in enumerate(ordered):
        fidelity = item.fidelity if item.fidelity is not None else timeline.fidelity
        index: int | None = None
        if fidelity is not None:
            record = _fidelity_record(fidelity)
            if record in classes:
                index = classes.index(record)
            else:
                classes.append(record)
                index = len(classes) - 1
        named.append((replace(item, id=f"source_{ordinal}"), index))
    page_directory.mkdir(parents=True, exist_ok=True)
    pages: list[dict[str, object]] = []
    page_inputs: dict[str, str] = {}
    reused: list[str] = []
    position = 0
    ordered_items = tuple(named)
    # zlib releases the GIL. Keep at most one raw page in the compressor
    # while lowering the next, and finish each write before indexing it.
    pending: Future[dict[str, object]] | None = None
    background = True
    with ThreadPoolExecutor(max_workers=1) as compressor:
        while position < len(named):
            page, raw, position = _lower_run(
                context,
                ordered_items,
                position,
                target,
                page_directory,
                previous,
                classes,
                page_inputs,
                reused,
                authored_ids,
            )
            if pending is not None:
                pages.append(pending.result())
                pending = None
            if raw is None:
                pages.append(page)
            elif background and position < len(named):
                try:
                    pending = compressor.submit(_write_page, page_directory, page, raw)
                except RuntimeError:
                    # The worker's process limit can also prevent starting a thread.
                    background = False
                    pages.append(_write_page(page_directory, page, raw))
            else:
                pages.append(_write_page(page_directory, page, raw))
    write_page_index(page_directory, page_inputs)
    return {
        "pages": [
            {key: page[key] for key in ("sha256", "bytes", "gzip_sha256", "gzip_bytes", "rows")}
            for page in pages
        ],
        "reused": reused,
        "drawables": len(named),
        "canvas": [timeline.canvas.width, timeline.canvas.height],
        "fidelity": classes,
    }


def _fidelity_record(fidelity: Fidelity) -> dict[str, object]:
    """Serialize one fidelity class for the page manifest."""
    return {
        "pixel_tolerance": fidelity.pixel_tolerance,
        "opacity_tolerance": fidelity.opacity_tolerance,
        "locked": fidelity.locked,
        **({"motion_budget": "per_track"} if fidelity.motion_budget == "per_track" else {}),
        **({"time_tolerance_ms": fidelity.time_tolerance_ms} if fidelity.time_tolerance_ms else {}),
        "anchors_ms": [
            int(t) if t.denominator == 1 else [t.numerator, t.denominator]
            for t in sorted({_time_ms(anchor, "Fidelity anchor") for anchor in fidelity.anchors})
        ],
    }


def _item_segments(item: _Item) -> int:
    """Count authored curve segments, which dominate a page's decoded values."""
    from beatwright.model.authoring import Image as ImageRecord

    if type(item) is not ImageRecord:
        return 0
    curves = (
        item.transform.position,
        item.transform.pivot,
        item.transform.rotation,
        item.transform.shear,
        item.transform.scale,
        item.opacity,
        item.tint,
    )
    return sum(len(value.segments) for value in curves if type(value) is Curve)


def _lower_run(
    context: CodeContext,
    named: tuple[tuple[_Item, int | None], ...],
    first_index: int,
    target: TextRasterTarget,
    page_directory: Path,
    previous: PageCache | None,
    classes: list[dict[str, object]],
    page_inputs: dict[str, str],
    reused: list[str],
    authored_ids: tuple[str, ...],
) -> tuple[dict[str, object], bytes | None, int]:
    """Lower one contiguous run, reusing a verified page or splitting on overflow."""
    count = min(MAX_PAGE_ITEMS, len(named) - first_index)
    while (
        count > 1
        and sum(_item_segments(item) for item, _ in named[first_index : first_index + count])
        > MAX_PAGE_SEGMENTS
    ):
        count //= 2
    while True:
        run = named[first_index : first_index + count]
        ids = authored_ids[first_index : first_index + count]
        input_sha256 = page_input_sha256(
            context, target, run, first_index, classes, authored_ids=ids
        )
        cached = previous.page(input_sha256) if previous is not None else None
        if (
            cached is not None
            and previous is not None
            and previous.materialize(cached, page_directory)
        ):
            page_inputs[input_sha256] = str(cached["sha256"])
            reused.append(str(cached["sha256"]))
            return cached, None, first_index + count
        items = tuple(item for item, _ in run)
        draw_scene = _lower(context, _page_scene(context, items, first_index), target)
        payload = draw_scene.dumps()
        if len(payload) <= MAX_PAGE_WIRE_BYTES:
            raw = payload.encode("utf-8")
            digest = hashlib.sha256(raw).hexdigest()
            page = {
                "sha256": digest,
                "bytes": len(raw),
                "rows": _page_rows(draw_scene, run, first_index, ids),
            }
            page_inputs[input_sha256] = digest
            return page, raw, first_index + count
        if count == 1:
            raise TimelineCompileError("One timeline drawable exceeds the page byte budget")
        count //= 2


def _lower(context: CodeContext, page: _Page, target: TextRasterTarget) -> DrawScene:
    from beatwright.compiler.lower import _AffineLowering
    from beatwright.render.reference_sources import ReferencePreparationBudget

    # The pending-preparation budget applies per page. Each page is written and released before
    # lowering the next one.
    context.reference_budget = ReferencePreparationBudget()

    return _AffineLowering(
        page,
        context.resolve_image_asset,
        context.resolve_text,
        target,
        context.resolve_reference_text,
        context.resolve_path,
        native_text_dims=True,
    ).build()


@dataclass(frozen=True, slots=True)
class _Page:
    """A page of flat items that supplies the scene fields required for lowering."""

    id: str
    canvas: Canvas
    items: tuple[_Item, ...]
    name: str | None
    compositing_profile: str | None


def _page_scene(context: CodeContext, run: tuple[_Item, ...], first_index: int) -> _Page:
    from beatwright.model.authoring import Canvas
    from beatwright.model.composition import ENCODED_PROFILE

    return _Page(
        f"timeline_page_{first_index}",
        Canvas(context.width, context.height),
        run,
        f"timeline page {first_index}",
        ENCODED_PROFILE,
    )


def _write_page(page_directory: Path, page: dict[str, object], raw: bytes) -> dict[str, object]:
    gzip_bytes = _gzip(raw)
    gzip_digest = hashlib.sha256(gzip_bytes).hexdigest()
    (page_directory / f"{gzip_digest}.json.gz").write_bytes(gzip_bytes)
    return {**page, "gzip_sha256": gzip_digest, "gzip_bytes": len(gzip_bytes)}


def _page_rows(
    draw_scene: DrawScene,
    run: tuple[tuple[_Item, int | None], ...],
    first_index: int,
    authored_ids: tuple[str, ...],
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for offset, (rect, (item, fidelity)) in enumerate(zip(draw_scene.rects, run, strict=True)):
        identifier = authored_ids[offset]
        if type(rect) is not AffineDrawable or rect.exact_window is None:
            raise TimelineCompileError(f"Timeline drawable {identifier!r} requires an affine row")
        drawable = rect
        ordinal = first_index + offset
        start, end = drawable.exact_window
        row = {
            "ordinal": ordinal,
            "line": first_index + offset + 1,
            "id": identifier,
            "start_ms": _integral_ms(start, identifier, "start"),
            "end_ms": _integral_ms(end, identifier, "end"),
            "asset": _asset_path(drawable, item, identifier),
            **({"fidelity": fidelity} if fidelity is not None else {}),
        }
        if item.windows:
            row["windows"] = [
                [
                    _integral_ms(_time(window[0], "Pooled window"), identifier, "window start"),
                    _integral_ms(_time(window[1], "Pooled window"), identifier, "window end"),
                ]
                for window in (item.during, *item.windows)
            ]
        rows.append(row)
    return rows


def _integral_ms(value: Fraction | int | str | float, drawable_id: str, label: str) -> int:
    value = Fraction(value)
    if value.denominator != 1:
        raise TimelineCompileError(
            f"Timeline drawable {drawable_id}: {label} requires an integral millisecond"
        )
    return int(value)


def _asset_path(drawable: AffineDrawable, item: _Item, identifier: str) -> str:
    reference = drawable.asset.source_ref if drawable.asset is not None else None
    if type(reference) is not str or not reference.startswith("sha256:"):
        raise TimelineCompileError(f"Timeline drawable {identifier!r} requires a captured asset")
    return f"sb/{reference.removeprefix('sha256:')}.png"


def _gzip(raw: bytes) -> bytes:
    compressed = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=compressed, compresslevel=9, mtime=0) as s:
        s.write(raw)
    return compressed.getvalue()


def cast_pages(value: object) -> list[dict[str, object]]:
    """Narrow the verified page list from the worker summary."""
    assert isinstance(value, list)
    return value


def cast_page_rows(page: dict[str, object]) -> list[dict[str, object]]:
    """Narrow one published page's manifest rows."""
    rows = page["rows"]
    assert isinstance(rows, list)
    return rows


@dataclass(frozen=True, slots=True)
class VerifiedPages:
    """Verified page metadata, artwork inventory, and page input index."""

    metadata: bytes
    artwork: tuple[ImageAsset, ...]
    index: bytes


def publish_timeline(
    directory: Path,
    timeline: Mapping[str, object],
    expected_revision: int,
    capture_root: Path,
) -> dict[str, object]:
    """Write the verified compiled timeline into the project and register it.

    The parent has already checked the pages in the native reader. Verify the
    staged file digests before registering the new directory.
    """
    import shutil
    import time
    import uuid

    from PIL import __version__ as pillow_version

    publish_started = time.perf_counter()

    from beatwright.compiler.config import register_timeline
    from beatwright.runtime.timeline import (
        _read_timeline_file,
        _write_verification,
        verify_timeline_publication,
    )

    directory = directory.resolve()
    from beatwright.runtime.path_timeline import KIND

    if timeline.get("kind") == KIND:
        from beatwright.compiler.path_pages import publish_paths

        return publish_paths(directory, timeline, expected_revision)
    page_directory = Path(str(timeline["page_directory"]))
    canvas = cast("list[int]", timeline["canvas"])
    published_pages = cast("list[dict[str, object]]", timeline["pages"])
    fidelity = timeline.get("fidelity", [])
    proof = timeline.get("verified_pages")
    if type(proof) is not VerifiedPages or proof.metadata != encoded(
        (canvas, published_pages, fidelity)
    ):
        raise TimelineCompileError("Timeline metadata changed after verification")
    staged = directory / f".timeline-{uuid.uuid4().hex}"
    staged.mkdir()
    try:
        (staged / "page-inputs.json").write_bytes(proof.index)
        artwork: dict[str, dict[str, object]] = {}
        for asset in proof.artwork:
            artwork[f"sb/{asset.capture_sha256}.png"] = {
                "original_sha256": asset.source_ref.removeprefix("sha256:"),
                "capture_sha256": asset.capture_sha256,
                "pixel_width": asset.pixel_width,
                "pixel_height": asset.pixel_height,
            }
        for page in published_pages:
            digest = str(page["gzip_sha256"])
            source = page_directory / f"{digest}.json.gz"
            data = _read_timeline_file(source, cast("int", page["gzip_bytes"]), "page")
            (staged / source.name).write_bytes(data)
        imported = directory / "assets" / "imported"
        for capture_digest in {str(record["capture_sha256"]) for record in artwork.values()}:
            target = imported / f"{capture_digest}.png"
            if not target.exists():
                imported.mkdir(parents=True, exist_ok=True)
                candidates: list[Path] = [
                    capture_root / ".cache" / "assets" / f"{capture_digest}.png",
                    capture_root / "assets" / "imported" / f"{capture_digest}.png",
                    directory / ".cache" / "assets" / f"{capture_digest}.png",
                ]
                capture_source = next(
                    (candidate for candidate in candidates if candidate.is_file()), None
                )
                if capture_source is None:
                    raise TimelineCompileError(
                        f"Timeline capture {capture_digest} disappeared before publication"
                    )
                shutil.copyfile(capture_source, target)
        inventory = json.dumps(artwork, sort_keys=True, separators=(",", ":")).encode("utf-8")
        artwork_manifest = {
            "version": 1,
            "inventory_sha256": hashlib.sha256(inventory).hexdigest(),
            "pillow_version": pillow_version,
            "assets": artwork,
        }
        artwork_bytes = (
            json.dumps(artwork_manifest, sort_keys=True, indent=2, ensure_ascii=False).encode(
                "utf-8"
            )
            + b"\n"
        )
        (staged / "artwork-manifest.json").write_bytes(artwork_bytes)
        manifest = {
            "version": TIMELINE_VERSION,
            "canvas": canvas,
            "fidelity": fidelity,
            "source_sha256": str(timeline["source_sha256"]),
            "artwork_manifest_sha256": hashlib.sha256(artwork_bytes).hexdigest(),
            "pages": published_pages,
        }
        manifest_bytes = (
            json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False).encode("utf-8")
            + b"\n"
        )
        (staged / "manifest.json").write_bytes(manifest_bytes)
        manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()
        verification = verify_timeline_publication(
            staged,
            directory,
            expected_sha256=manifest_digest,
            expected_canvas=(canvas[0], canvas[1]),
            artwork=artwork,
        )
        _write_verification(staged, manifest_digest, (canvas[0], canvas[1]), verification)
        receipt = register_timeline(
            directory,
            expected_revision,
            staged,
            manifest_sha256=manifest_digest,
            source_sha256=str(timeline["source_sha256"]),
            page_inputs_sha256=hashlib.sha256(proof.index).hexdigest(),
        )
    finally:
        shutil.rmtree(staged, ignore_errors=True)
    reused_value = timeline.get("reused")
    worker_timing = timeline.get("timing_ms")
    return {
        "timeline_sha256": manifest_digest,
        "pages": len(published_pages),
        "reused": len(reused_value) if isinstance(reused_value, list) else 0,
        "drawables": sum(len(cast_page_rows(page)) for page in published_pages),
        "artwork": len(artwork),
        "warnings": verification.get("warnings", []),
        "timing_ms": {
            **(worker_timing if isinstance(worker_timing, dict) else {}),
            "publish": round((time.perf_counter() - publish_started) * 1000),
        },
        **receipt,
    }
