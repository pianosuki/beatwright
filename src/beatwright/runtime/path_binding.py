"""Extract registered Alpha8 from a verified published canonical path."""

from __future__ import annotations

from dataclasses import dataclass

from beatwright.model.geometry import PROFILE, REGISTRATION
from beatwright.runtime.engine import CancellationToken
from beatwright.runtime.publication import PublishedBuild
from beatwright.runtime.raster_adapter import AdapterRefusal
from beatwright.runtime.text_binding import CapturedCoverage, _check, _decode_coverage, _sha

PATH_PROFILE = PROFILE
PATH_REGISTRATION = REGISTRATION

_MAX_PNG_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class CapturedPath:
    """Verified path coverage and its producer record for one drawable."""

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


def capture_path(
    build: PublishedBuild,
    entry: str,
    drawable_id: str,
    *,
    token: CancellationToken | None = None,
    registered_png_limit: int = _MAX_PNG_BYTES,
) -> CapturedPath:
    """Read a verified producer result without rerasterizing or retaining the PNG."""
    from beatwright.model.publication import scene_identity
    from beatwright.render.images import read_image
    from beatwright.runtime.scene import NativeDrawSession, _canonical, validate_draw_scene

    if not isinstance(build, PublishedBuild):
        raise TypeError("Path capture requires a PublishedBuild")
    if type(entry) is not str or type(drawable_id) is not str:
        raise TypeError("scene entry and drawable ID require strings")
    _check(token)
    scenes = build.scenes()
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
        for record in build._verified_path_relations
        if record[:4] == identity and record[4] == drawable_id
    ]
    if len(matches) != 1:
        raise AdapterRefusal("published path producer relationship was not verified")
    name, snapshot, manifest, plan, draw_id, profile, source_sha256, row_sha256 = matches[0]
    scene = checked.to_dict()
    rows = [row for row in scene["drawables"] if row["id"] == draw_id]
    sources = [
        source
        for source in scene.get("path_sources", {}).get("records", ())
        if source["drawable_id"] == draw_id
    ]
    if len(rows) != 1 or len(sources) != 1:
        raise AdapterRefusal("captured path drawable or source is absent or duplicated")
    row, source = rows[0], sources[0]
    row_json, source_json = _canonical(row), _canonical(source)
    asset = source["asset"]
    if (
        profile != PATH_PROFILE
        or source["registration"] != PATH_REGISTRATION
        or row["kind"] != "image"
        or row["asset"] != asset
        or _sha(row_json.encode("utf-8"), token) != row_sha256
        or _sha(source_json.encode("utf-8"), token) != source_sha256
    ):
        raise AdapterRefusal("published path producer relationship was not verified")
    if asset["pixel_width"] * asset["pixel_height"] > 256 * 1024:
        raise AdapterRefusal("registered path coverage byte limit exceeded")
    encoded = read_image(build.root, asset, max_bytes=min(registered_png_limit, _MAX_PNG_BYTES))
    plane = _decode_coverage(encoded, asset, token, registered_label="registered path")
    if plane.sha256 != source["coverage_sha256"]:
        raise AdapterRefusal("registered path Alpha8 differs from the verified source")
    return CapturedPath(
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
        (plane,),
    )
