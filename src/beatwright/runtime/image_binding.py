"""Bind PNG bytes from a verified publication to native image handles."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field

from beatwright.runtime.engine import CancellationToken, RasterOwner, RasterPublication
from beatwright.runtime.publication import PublishedBuild
from beatwright.runtime.raster_adapter import AdapterRefusal

PNG_PROFILE = "png-rgb8-rgba8-opaque-unmanaged-v1"
PNG_BACKEND = "miniz_oxide-0.8.9-beatwright.1-v1"


@dataclass(frozen=True, slots=True)
class CapturedPng:
    """Verified PNG bytes tied to a drawable in a captured generation."""

    build_id: str
    engine_json: bytes
    entry: str
    scene_id: str
    scene_version: int
    manifest_sha256: str
    plan_sha256: str
    snapshot_sha256: str
    canvas: tuple[str, int, int]
    drawable_id: str
    source_ref: str
    source_sha256: str
    encoded_sha256: str
    width: int
    height: int
    data: bytes


@dataclass(frozen=True, slots=True)
class BoundPng:
    """A decoded PNG handle retained by its native publication."""

    handle: str
    capture: CapturedPng
    rgba_sha256: str
    profile: str
    backend: str
    _publication: RasterPublication = field(repr=False, compare=False)


def capture_png(build: PublishedBuild, entry: str, drawable_id: str) -> CapturedPng:
    """Capture the canonical bytes of an image in a validated published scene."""
    from beatwright.render.images import _content_bytes, read_image
    from beatwright.runtime.publication import PublishedBuild
    from beatwright.runtime.scene import NativeDrawSession, validate_draw_scene

    if not isinstance(build, PublishedBuild):
        raise TypeError("PNG capture requires a PublishedBuild")
    if type(entry) is not str or type(drawable_id) is not str:
        raise TypeError("scene entry and drawable ID require strings")
    # Immutable publication metadata can be read without taking the sampling lock.
    scenes = build.scenes()
    if entry not in scenes:
        raise AdapterRefusal("unknown published scene entry")
    checked = validate_draw_scene(scenes[entry])
    session = build._draw_sessions.get(checked.id)
    if type(session) is not NativeDrawSession or session.scene != checked:
        raise AdapterRefusal("native session disagrees with published scene snapshot")
    matches = [
        row
        for row in checked.rects
        if row.id == drawable_id and getattr(row, "kind", None) == "image"
    ]
    asset = getattr(matches[0], "asset", None) if len(matches) == 1 else None
    if asset is None:
        raise AdapterRefusal("published scene has no unique image drawable")
    scene_sha256 = hashlib.sha256(checked.raw.encode("utf-8")).hexdigest()
    if (
        entry,
        scene_sha256,
        checked.digest,
        checked.plan_sha256,
        drawable_id,
        asset,
    ) not in build._verified_png_relations:
        raise AdapterRefusal("published image source relationship was not verified")
    source_sha256 = asset.source_ref.removeprefix("sha256:")
    # Publication reproduced this descriptor from the source. Verify that
    # source still exists under its content hash without rewriting the cache.
    _content_bytes(build.root, source_sha256)
    data = read_image(build.root, asdict(asset))
    return CapturedPng(
        build.id,
        build._engine_json,
        entry,
        checked.id,
        checked.version,
        checked.digest,
        checked.plan_sha256,
        scene_sha256,
        (checked.canvas.id, checked.canvas_width, checked.canvas_height),
        drawable_id,
        asset.source_ref,
        source_sha256,
        asset.capture_sha256,
        asset.pixel_width,
        asset.pixel_height,
        data,
    )


def bind_png(
    owner: RasterOwner, capture: CapturedPng, token: CancellationToken | None = None
) -> BoundPng:
    """Decode captured bytes into the current owner and bind its observed identity."""
    from beatwright.runtime.engine import engine_identity, native_module

    native = native_module()
    if type(owner) is not native.RasterOwner:
        raise TypeError("PNG binding requires the current native RasterOwner")
    if type(capture) is not CapturedPng:
        raise TypeError("PNG binding requires a CapturedPng")
    if json.loads(capture.engine_json) != engine_identity():
        raise AdapterRefusal("captured PNG engine identity is stale")
    if hashlib.sha256(capture.data).hexdigest() != capture.encoded_sha256:
        raise AdapterRefusal("captured PNG bytes disagree with identity")
    # Start the rollback guard before ingest. The bound record keeps it alive
    # if the return is interrupted before the caller stores the record.
    publication = owner._publication()
    try:
        reply = publication.ingest_png(capture.data, token=token)
        result = json.loads(reply)
        handle = result.get("handle") if type(result) is dict else None
        identity = result.get("identity") if type(result) is dict else None
        if (
            type(result) is not dict
            or result.get("status") != "ok"
            or type(handle) is not str
            or not handle
            or type(identity) is not dict
            or set(identity)
            != {"encoded_sha256", "rgba_sha256", "width", "height", "profile", "backend"}
            or identity["encoded_sha256"] != capture.encoded_sha256
            or type(identity["width"]) is not int
            or type(identity["height"]) is not int
            or (identity["width"], identity["height"]) != (capture.width, capture.height)
            or type(identity["rgba_sha256"]) is not str
            or re.fullmatch(r"[0-9a-f]{64}", identity["rgba_sha256"]) is None
            or identity["profile"] != PNG_PROFILE
            or identity["backend"] != PNG_BACKEND
        ):
            raise AdapterRefusal("PNG codec identity disagrees with captured input")
        return BoundPng(
            handle,
            capture,
            identity["rgba_sha256"],
            identity["profile"],
            identity["backend"],
            publication,
        )
    except BaseException as failure:
        try:
            publication.abort()
        except BaseException:
            # Avoid allocating a context manager while preserving MemoryError.
            try:  # noqa: SIM105
                failure.add_note("Unpublished PNG cleanup failed. Close the raster owner.")
            except BaseException:
                pass
        raise
