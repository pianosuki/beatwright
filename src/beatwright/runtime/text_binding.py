"""Transfer private text coverage produced on the host.

The compiler attests that host reproduction succeeded. Rust and Wasm verify the transferred
coverage bytes. Pillow RAQM and the reference outline producer stay on the host, and coverage
transfer adds no renderer.
"""

from __future__ import annotations

import hashlib
import io
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from PIL import Image

from beatwright.model import JsonObject
from beatwright.runtime.engine import CancellationToken, RasterOwner, RasterPublication
from beatwright.runtime.publication import PublishedBuild
from beatwright.runtime.raster_adapter import AdapterRefusal

if TYPE_CHECKING:
    from beatwright.runtime.path_binding import CapturedPath


@dataclass(frozen=True, slots=True)
class CapturedCoverage:
    """One verified alpha plane and the hashes tying it to its encoded source."""

    encoded_sha256: str
    sha256: str
    width: int
    height: int
    data: bytes
    encoded_bytes: int


@dataclass(frozen=True, slots=True)
class CapturedText:
    """Verified glyph coverage tied to a text drawable and its generation."""

    build_id: str
    engine_json: bytes
    entry: str
    scene_id: str
    snapshot_sha256: str
    manifest_sha256: str
    plan_sha256: str
    drawable_id: str
    profile: str
    source_json: str
    drawable_json: str
    planes: tuple[CapturedCoverage, ...]


@dataclass(frozen=True, slots=True)
class BoundCoverage:
    """A native alpha handle owned by its publication."""

    handle: str
    capture: CapturedText | CapturedPath
    plane: int
    _publication: RasterPublication = field(repr=False, compare=False)


def _check(token: CancellationToken | None) -> None:
    if token is not None and token.is_cancelled():
        from beatwright.runtime.engine import native_module

        raise native_module().CancelledError("Coverage capture cancelled")


def _sha(data: bytes, token: CancellationToken | None) -> str:
    digest = hashlib.sha256()
    for start in range(0, len(data), 8192):
        _check(token)
        digest.update(memoryview(data)[start : start + 8192])
    _check(token)
    return digest.hexdigest()


def _decode_coverage(
    encoded: bytes,
    asset: JsonObject,
    token: CancellationToken | None,
    *,
    registered_label: str | None = None,
) -> CapturedCoverage:
    with Image.open(io.BytesIO(encoded)) as image:
        if image.mode != "RGBA" or image.size != (asset["pixel_width"], asset["pixel_height"]):
            raise AdapterRefusal("coverage differs from captured descriptor")
        if registered_label is None:
            with image.getchannel("A") as alpha:
                data = alpha.tobytes()
        else:
            # Transparent RGB has no effect on alpha paint. Visible RGB must be white.
            rgba = image.tobytes()
            white = b"\xff\xff\xff"
            for index in range(0, len(rgba), 4 * 8192):
                _check(token)
                end = min(index + 4 * 8192, len(rgba))
                if any(
                    rgba[pixel + 3] and rgba[pixel : pixel + 3] != white
                    for pixel in range(index, end, 4)
                ):
                    raise AdapterRefusal(f"{registered_label} has non-white visible source pixels")
            data = rgba[3::4]
    _check(token)
    return CapturedCoverage(
        asset["capture_sha256"],
        _sha(data, token),
        asset["pixel_width"],
        asset["pixel_height"],
        data,
        len(encoded),
    )


def capture_text(
    build: PublishedBuild,
    entry: str,
    drawable_id: str,
    *,
    token: CancellationToken | None = None,
    registered_png_limit: int | None = None,
) -> CapturedText:
    """Observe verified producer output without shaping, repairing or publishing.

    Pillow decoding and Python bytes are outside the Rust resource domain. Each
    mask is prebounded by its validated descriptor. Decode itself cannot poll.
    """
    from beatwright.model.publication import scene_identity
    from beatwright.render.images import read_image
    from beatwright.render.typography import _load_font_bytes
    from beatwright.runtime.publication import PublishedBuild
    from beatwright.runtime.scene import NativeDrawSession, _canonical, validate_draw_scene

    if not isinstance(build, PublishedBuild):
        raise TypeError("Text capture requires a PublishedBuild")
    if type(entry) is not str or type(drawable_id) is not str:
        raise TypeError("scene entry and drawable ID require strings")
    _check(token)
    # Immutable publication metadata can be read without taking the sampling lock.
    scenes = build.scenes()
    _check(token)
    if entry not in scenes:
        raise AdapterRefusal("unknown published scene entry")
    checked = validate_draw_scene(scenes[entry])
    _check(token)
    session = build._draw_sessions.get(checked.id)
    if type(session) is not NativeDrawSession or session.scene != checked:
        raise AdapterRefusal("native session disagrees with published scene snapshot")
    identity = scene_identity(entry, checked)
    matches = [
        record
        for record in build._verified_text_relations
        if record[:4] == identity and record[4] == drawable_id
    ]
    if len(matches) != 1:
        raise AdapterRefusal("published text producer relationship was not verified")
    name, snapshot, manifest, plan, draw_id, profile, source_sha256, row_sha256 = matches[0]
    scene = checked.to_dict()
    rows = [row for row in scene["drawables"] if row["id"] == draw_id]
    if len(rows) != 1:
        raise AdapterRefusal("captured text drawable is absent or duplicated")
    row_json = _canonical(rows[0])
    if _sha(row_json.encode("utf-8"), token) != row_sha256:
        raise AdapterRefusal("published text producer relationship was not verified")
    if profile == "host-raqm-whole-run-v1":
        sources = [
            source
            for source in scene.get("text_sources", {}).get("records", ())
            if source["drawable_id"] == draw_id
        ]
        if len(sources) != 1:
            raise AdapterRefusal("captured RAQM source is absent or duplicated")
        source_json = _canonical(sources[0])
    elif profile == "host-reference-glyph-paint-v1":
        reference = scene.get("reference_sources", {})
        bindings = [
            binding
            for binding in reference.get("bindings", ())
            if binding["drawable_id"] == draw_id
        ]
        if len(bindings) != 1 or bindings[0]["source_sha256"] != source_sha256:
            raise AdapterRefusal("published text producer relationship was not verified")
        source_json = reference["sources"][source_sha256]
    else:
        raise AdapterRefusal("captured text producer profile is unsupported")
    if _sha(source_json.encode("utf-8"), token) != source_sha256:
        raise AdapterRefusal("published text producer relationship was not verified")
    source = json.loads(source_json)
    if registered_png_limit is not None and (
        profile != "host-raqm-whole-run-v1"
        or source.get("density", {}).get("registration") != "baseline_union_v1"
        or source.get("selected_font") is None
    ):
        raise AdapterRefusal("prepared text requires registered RAQM with a pinned project font")
    if profile == "host-raqm-whole-run-v1":
        font_ref, font_sha = source["selected_font"], source["font_sha256"]
        assets = (source["asset"],)
    else:
        font_ref, font_sha = source["geometry"]["font_ref"], source["geometry"]["font_sha256"]
        assets = tuple(source["run"]["masks"])
    _check(token)
    if _sha(_load_font_bytes(str(build.root.resolve()), font_ref), token) != font_sha:
        raise AdapterRefusal("captured text font identity changed")
    planes = []
    for asset in assets:
        _check(token)
        encoded = (
            read_image(build.root, asset)
            if registered_png_limit is None
            else read_image(build.root, asset, max_bytes=registered_png_limit)
        )
        planes.append(
            _decode_coverage(
                encoded,
                asset,
                token,
                registered_label="registered text" if registered_png_limit is not None else None,
            )
        )
    _check(token)
    return CapturedText(
        build.id,
        build._engine_json,
        name,
        checked.id,
        snapshot,
        manifest,
        plan,
        draw_id,
        profile,
        source_json,
        row_json,
        tuple(planes),
    )


def bind_coverage(
    owner: RasterOwner,
    capture: CapturedText | CapturedPath,
    plane: int,
    *,
    token: CancellationToken | None = None,
) -> BoundCoverage:
    """Transfer one plane and keep the bound record until its request retains it."""
    from beatwright.runtime.engine import engine_identity, native_module
    from beatwright.runtime.path_binding import CapturedPath

    native = native_module()
    if type(owner) is not native.RasterOwner or type(capture) not in (CapturedText, CapturedPath):
        raise TypeError("coverage binding requires the current owner and captured coverage")
    if type(plane) is not int or not 0 <= plane < len(capture.planes):
        raise ValueError("coverage plane index is outside the captured inventory")
    if json.loads(capture.engine_json) != engine_identity():
        raise AdapterRefusal("captured coverage engine identity is stale")
    coverage = capture.planes[plane]
    if _sha(coverage.data, token) != coverage.sha256:
        raise AdapterRefusal("captured coverage bytes disagree with identity")
    publication = owner._publication()
    try:
        reply = publication.ingest_alpha(
            coverage.width, coverage.height, coverage.data, token=token
        )
        result = json.loads(reply)
        if (
            type(result) is not dict
            or result.get("status") != "ok"
            or type(result.get("handle")) is not str
            or not result["handle"]
            or result.get("identity")
            != {
                "profile": "raw-alpha8-v1",
                "width": coverage.width,
                "height": coverage.height,
                "sha256": coverage.sha256,
            }
        ):
            raise AdapterRefusal("alpha transport identity disagrees with captured coverage")
        return BoundCoverage(result["handle"], capture, plane, publication)
    except BaseException as failure:
        try:
            publication.abort()
        except BaseException:
            try:  # noqa: SIM105
                failure.add_note("Unpublished alpha cleanup failed. Close the raster owner.")
            except BaseException:
                pass
        raise
