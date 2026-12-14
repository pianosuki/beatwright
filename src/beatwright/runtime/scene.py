"""Experimental bindings for drawable properties on the shared exact evaluator.

Plans use the Rust/Wasm fixture format. The evaluator samples the properties.
"""

from __future__ import annotations

import json
import math
import re
import struct
import threading
from collections.abc import Iterator
from fractions import Fraction
from typing import Self, cast

from beatwright.model.affine import Space
from beatwright.model.composition import (
    composition_roots,
    surface_admission,
    validate_composition,
)
from beatwright.model.ir.curves import identifier
from beatwright.model.ir.signals import Ref
from beatwright.model.scene import (
    _ASSET_REF as _ASSET_REF,
)
from beatwright.model.scene import (
    _HEX as _HEX,
)
from beatwright.model.scene import (
    _SHA as _SHA,
)
from beatwright.model.scene import (
    FORMAT as FORMAT,
)
from beatwright.model.scene import (
    MAX_DRAWABLES as MAX_DRAWABLES,
)
from beatwright.model.scene import (
    MAX_PLAN_BYTES as MAX_PLAN_BYTES,
)
from beatwright.model.scene import (
    VERSION as VERSION,
)
from beatwright.model.scene import (
    VERSION_WITH_AFFINE_DRAWABLES as VERSION_WITH_AFFINE_DRAWABLES,
)
from beatwright.model.scene import (
    VERSION_WITH_COMPOSITION as VERSION_WITH_COMPOSITION,
)
from beatwright.model.scene import (
    VERSION_WITH_DRAWABLE_WINDOWS as VERSION_WITH_DRAWABLE_WINDOWS,
)
from beatwright.model.scene import (
    VERSION_WITH_TEXT_RUNS as VERSION_WITH_TEXT_RUNS,
)
from beatwright.model.scene import (
    AffineDrawable as AffineDrawable,
)
from beatwright.model.scene import (
    DrawSceneError as DrawSceneError,
)
from beatwright.model.scene import (
    ImageAsset as ImageAsset,
)
from beatwright.model.scene import (
    Rect as Rect,
)
from beatwright.model.scene import (
    ValidatedDrawScene as ValidatedDrawScene,
)
from beatwright.model.scene import (
    _canonical as _canonical,
)
from beatwright.model.scene import (
    _drawable_refs as _drawable_refs,
)
from beatwright.model.scene import (
    _exact as _exact,
)
from beatwright.model.scene import (
    _positive_number as _positive_number,
)
from beatwright.model.scene import (
    _rational as _rational,
)
from beatwright.model.scene import (
    _reject_json_constant as _reject_json_constant,
)
from beatwright.model.scene import (
    _sha as _sha,
)
from beatwright.model.scene import (
    _source_draw_id as _source_draw_id,
)
from beatwright.model.scene import (
    _strict_json as _strict_json,
)
from beatwright.model.scene import (
    drawable_bindings as drawable_bindings,
)
from beatwright.model.temporal import Side
from beatwright.render.scene import (
    DrawScene as DrawScene,
)
from beatwright.runtime.engine import CancellationToken, ResourceDomain

NATIVE_SELECTION_CACHE_CAPACITY = 1
_F64_BITS = re.compile(r"[0-9a-f]{16}\Z")
_METADATA = {
    "text_sources",
    "path_sources",
    "reference_sources",
    "text_dependencies",
    "recipe_dependencies",
    "layout_dependencies",
    "data_dependencies",
    "source_file",
    "source_hash",
}


def _time_fields(time: Fraction) -> dict[str, object]:
    try:
        hint = float(time)
    except OverflowError:
        hint = None
    return {"time_ms": hint, "exact_time": _rational(time)}


def _read_rational(value: object, label: str) -> Fraction:
    if type(value) is not dict or set(value) != {"numerator", "denominator"}:
        raise DrawSceneError(f"{label} requires numerator and denominator")
    numerator, denominator = value["numerator"], value["denominator"]
    if type(numerator) is not str or type(denominator) is not str:
        raise DrawSceneError(f"{label} requires decimal strings")
    try:
        result = Fraction(int(numerator), int(denominator))
    except (ValueError, ZeroDivisionError) as error:
        raise DrawSceneError(f"{label} requires a valid rational") from error
    if (
        _rational(result) != value
        or max(result.numerator.bit_length(), result.denominator.bit_length()) > 4096
    ):
        raise DrawSceneError(f"{label} requires a canonical bounded rational")
    return result


def drawable_assets(drawable: Rect | AffineDrawable) -> Iterator[ImageAsset]:
    """Yield image assets in row order, including unique run masks."""
    if isinstance(drawable, AffineDrawable):
        if drawable.asset is not None:
            yield drawable.asset
        if drawable.text_run is not None:
            yield from drawable.text_run.masks


def validate_draw_scene(snapshot: dict[str, object] | str) -> ValidatedDrawScene:
    """Validate complete v1/v2/v3 bytes and root types without evaluating the graph."""
    try:
        data = _strict_json(snapshot) if type(snapshot) is str else snapshot
        required = {
            "format",
            "version",
            "id",
            "name",
            "start_ms",
            "end_ms",
            "exact_window",
            "canvas",
            "plan",
            "author_sha256",
            "plan_sha256",
            "digest",
            "drawables",
            "outputs",
            "manifest",
        }
        if (
            type(data) is dict
            and type(data.get("version")) is int
            and data["version"] in (VERSION_WITH_COMPOSITION, VERSION_WITH_TEXT_RUNS)
        ):
            required.add("composition")
        if type(data) is not dict or not required <= set(data) or set(data) - required - _METADATA:
            raise DrawSceneError("Scene snapshot has unexpected fields")
        if (
            data["format"] != FORMAT
            or type(data["version"]) is not int
            or data["version"]
            not in (
                VERSION,
                VERSION_WITH_DRAWABLE_WINDOWS,
                VERSION_WITH_AFFINE_DRAWABLES,
                VERSION_WITH_COMPOSITION,
                VERSION_WITH_TEXT_RUNS,
            )
        ):
            raise DrawSceneError("Unsupported draw scene format or version")
        identifier(data["id"])
        if type(data["name"]) is not str or not data["name"].strip() or len(data["name"]) > 256:
            raise DrawSceneError("Scene name is invalid")
        window = data["exact_window"]
        if type(window) is not dict or set(window) != {"start", "end"}:
            raise DrawSceneError("Scene exact window is invalid")
        start = _read_rational(window["start"], "Scene start")
        end = _read_rational(window["end"], "Scene end")
        if data["version"] == VERSION and start >= end:
            raise DrawSceneError("Scene window must have positive duration")
        for field_name, exact_value in (("start_ms", start), ("end_ms", end)):
            if (
                type(data[field_name]) not in (int, float)
                or not math.isfinite(data[field_name])
                or data[field_name] != float(exact_value)
            ):
                raise DrawSceneError(f"Scene {field_name} does not match exact window")
        canvas = data["canvas"]
        if type(canvas) is not dict or set(canvas) != {"width", "height", "space"}:
            raise DrawSceneError("Scene canvas is invalid")
        for name in ("width", "height"):
            if type(canvas[name]) is not int or not 1 <= canvas[name] <= 16_384:
                raise DrawSceneError(f"Canvas {name} is invalid")
        space = Space(canvas["space"])
        plan = data["plan"]
        if type(plan) is not str or len(plan.encode("utf-8")) > MAX_PLAN_BYTES:
            raise DrawSceneError("Scene plan exceeds 8 MiB experimental limit")
        # Exact canonical readback detects duplicates without a Python hook
        # for every object in a valid plan.
        plan_data = json.loads(plan, parse_constant=_reject_json_constant)
        if (
            type(plan_data) is not dict
            or _canonical(plan_data) != plan
            or plan_data.get("format") != "beatwright.exact_fixture"
            or plan_data.get("version") != 1
        ):
            _strict_json(plan)
            raise DrawSceneError("Scene plan is not canonical exact fixture v1")
        for name in ("author_sha256", "plan_sha256", "digest"):
            if type(data[name]) is not str or _SHA.fullmatch(data[name]) is None:
                raise DrawSceneError(f"Scene {name} is invalid")
        if (
            _sha(plan.encode("utf-8")) != data["plan_sha256"]
            or plan_data.get("author_sha256") != data["author_sha256"]
        ):
            raise DrawSceneError("Scene plan identity mismatch")
        author_payload = plan_data.get("author_payload")
        if (
            type(author_payload) is not str
            or _sha(author_payload.encode("utf-8")) != data["author_sha256"]
        ):
            raise DrawSceneError("Scene author identity mismatch")
        if space.id not in plan_data.get("spaces", ()):
            raise DrawSceneError("Canvas space is not declared by plan")
        rows = data["drawables"]
        if type(rows) is not list or len(rows) > MAX_DRAWABLES:
            raise DrawSceneError("Scene supports at most 64 drawables")
        rects: list[Rect | AffineDrawable] = []
        for row in rows:
            if data["version"] in (
                VERSION_WITH_AFFINE_DRAWABLES,
                VERSION_WITH_COMPOSITION,
                VERSION_WITH_TEXT_RUNS,
            ):
                if type(row) is not dict or row.get("kind") not in (
                    ("rect", "image", "text")
                    if data["version"] == VERSION_WITH_TEXT_RUNS
                    else ("rect", "image")
                ):
                    raise DrawSceneError("Affine drawable requires rect or image kind")
                fields = {
                    "id",
                    "kind",
                    "map_ref",
                    "opacity_ref",
                    "local_space",
                    "width",
                    "height",
                    "exact_window",
                    "source_path",
                }
                if row["kind"] == "text":
                    fields.update(("text_run", "paint_refs"))
                else:
                    if row["kind"] == "image":
                        fields.add("asset")
                    elif data["version"] < VERSION_WITH_COMPOSITION:
                        fields.add("fill")
                    if data["version"] >= VERSION_WITH_COMPOSITION:
                        fields.add("color_ref")
                if set(row) != fields:
                    raise DrawSceneError("Affine drawable has unexpected fields")
                wire_window = row["exact_window"]
                if type(wire_window) is not dict or set(wire_window) != {"start", "end"}:
                    raise DrawSceneError("Drawable exact window is invalid")
                asset = None
                if row["kind"] == "image":
                    image_data = row["asset"]
                    if type(image_data) is not dict or set(image_data) != {
                        "source_ref",
                        "capture_sha256",
                        "pixel_width",
                        "pixel_height",
                    }:
                        raise DrawSceneError("Image asset descriptor is invalid")
                    asset = ImageAsset(**image_data)
                if type(row["source_path"]) is not list:
                    raise DrawSceneError("Drawable source_path requires an array")
                from beatwright.model.text_runs import TextRun

                if row["kind"] == "text" and type(row["paint_refs"]) is not list:
                    raise DrawSceneError("Text paint_refs require an array")
                rects.append(
                    AffineDrawable(
                        row["id"],
                        row["kind"],
                        Ref(row["map_ref"]),
                        Ref(row["opacity_ref"]),
                        row["local_space"],
                        row["width"],
                        row["height"],
                        (
                            _read_rational(wire_window["start"], "Drawable start"),
                            _read_rational(wire_window["end"], "Drawable end"),
                        ),
                        tuple(row["source_path"]),
                        row.get("fill"),
                        asset,
                        Ref(row["color_ref"])
                        if data["version"] >= VERSION_WITH_COMPOSITION and row["kind"] != "text"
                        else None,
                        TextRun.from_dict(row["text_run"]) if row["kind"] == "text" else None,
                        tuple(Ref(ref) for ref in row["paint_refs"])
                        if row["kind"] == "text"
                        else (),
                    )
                )
                continue
            fields = {"id", "kind", "center_ref", "opacity_ref", "width", "height", "fill"}
            if data["version"] == VERSION_WITH_DRAWABLE_WINDOWS:
                fields.add("exact_window")
            if type(row) is not dict or set(row) != fields or row["kind"] != "rect":
                raise DrawSceneError(f"Drawable requires the exact Rect v{data['version']} fields")
            rect_window = None
            if data["version"] == VERSION_WITH_DRAWABLE_WINDOWS:
                wire_window = row["exact_window"]
                if type(wire_window) is not dict or set(wire_window) != {"start", "end"}:
                    raise DrawSceneError("Drawable exact window is invalid")
                rect_window = (
                    _read_rational(wire_window["start"], "Rect start"),
                    _read_rational(wire_window["end"], "Rect end"),
                )
            rects.append(
                Rect(
                    row["id"],
                    Ref(row["center_ref"]),
                    Ref(row["opacity_ref"]),
                    row["width"],
                    row["height"],
                    row["fill"],
                    rect_window,
                )
            )
        if data["version"] == VERSION_WITH_TEXT_RUNS and not any(
            getattr(r, "kind", None) == "text" for r in rects
        ):
            raise DrawSceneError("Draw scene v5 requires a text run")
        if "reference_sources" in data and data["version"] != VERSION_WITH_TEXT_RUNS:
            raise DrawSceneError("Reference sources require draw scene v5")
        if len({rect.id for rect in rects}) != len(rects):
            raise DrawSceneError("Scene drawable IDs must be unique")
        if data["version"] in (
            VERSION_WITH_DRAWABLE_WINDOWS,
            VERSION_WITH_AFFINE_DRAWABLES,
            VERSION_WITH_COMPOSITION,
            VERSION_WITH_TEXT_RUNS,
        ):
            windows = [cast("tuple[Fraction, Fraction]", rect.exact_window) for rect in rects]
            expected = (
                (min(w[0] for w in windows), max(w[1] for w in windows))
                if windows
                else (Fraction(0), Fraction(0))
            )
            if (start, end) != expected:
                raise DrawSceneError("Scene window must match drawable envelope")
        composition = (
            validate_composition(data["composition"], rows)
            if data["version"] >= VERSION_WITH_COMPOSITION
            else None
        )
        if composition is not None:
            surface_admission(canvas["width"], canvas["height"], composition.passes)
        outputs = (
            list(composition_roots(rects, composition.passes))
            if composition is not None
            else list(dict.fromkeys(ref.id for rect in rects for ref in _drawable_refs(rect)))
        )
        if type(data["outputs"]) is not list or data["outputs"] != outputs:
            raise DrawSceneError("Scene outputs must match drawable roots in first-use order")
        instructions = plan_data.get("instructions")
        if type(instructions) is not list:
            raise DrawSceneError("Scene plan lacks instructions")
        by_id = {row.get("id"): row for row in instructions if type(row) is dict}
        root_specs: list[tuple[Ref, str, Rect | AffineDrawable | None]] = [
            (ref, kind, rect) for rect in rects for ref, kind in drawable_bindings(rect)
        ]
        if composition is not None:
            root_specs.extend((p.opacity_ref, "scalar", None) for p in composition.passes)
        for ref, kind, rect in root_specs:
            instruction = by_id.get(ref.id)
            if instruction is None or type(instruction.get("type")) is not dict:
                raise DrawSceneError(f"Unknown composition root {ref.id!r}")
            result_type = instruction["type"]
            if (
                result_type.get("kind") != kind
                or (kind == "point" and result_type.get("source") != space.id)
                or (
                    kind == "map"
                    and isinstance(rect, AffineDrawable)
                    and (
                        result_type.get("source") != rect.local_space
                        or result_type.get("destination") != space.id
                    )
                )
                or (kind == "color" and result_type.get("color_space") != "encoded_srgb")
            ):
                raise DrawSceneError(f"Root {ref.id!r} has wrong type, space or color encoding")
            query = instruction.get("query")
            if query is not None and (
                type(query) is not dict or query.get("local_domain") is not None
            ):
                raise DrawSceneError(f"Root {ref.id!r} requires global query")
        manifest = data["manifest"]
        semantic = {
            key: value
            for key, value in data.items()
            if key not in {"plan", "manifest", "digest"} | _METADATA
        }
        if type(manifest) is not str or manifest != _canonical(semantic):
            raise DrawSceneError("Scene manifest is not canonical or disagrees with snapshot")
        if _sha(manifest.encode("utf-8")) != data["digest"]:
            raise DrawSceneError("Scene digest mismatch")
        if "text_sources" in data:
            from beatwright.render.text import validate_text_sources

            validate_text_sources(data["text_sources"], data["drawables"])
        if "path_sources" in data:
            from beatwright.render.paths import validate_path_sources

            validate_path_sources(data["path_sources"], rows, data.get("text_sources"))
        if "reference_sources" in data:
            from beatwright.render.reference_sources import validate_reference_sources

            validate_reference_sources(data["reference_sources"], rows)
        elif any(r.kind == "text" for r in rects if type(r) is AffineDrawable):
            raise DrawSceneError("Text rows require reference sources")
        return ValidatedDrawScene(
            _canonical(data),
            data["id"],
            data["name"],
            space,
            canvas["width"],
            canvas["height"],
            start,
            end,
            tuple(rects),
            plan,
            data["author_sha256"],
            data["plan_sha256"],
            data["digest"],
            data["version"],
            composition,
        )
    except (TypeError, ValueError, KeyError, OverflowError, UnicodeError) as error:
        if type(error) is DrawSceneError:
            raise
        raise DrawSceneError(f"Invalid draw scene snapshot: {error}") from error


def open_native(
    snapshot: DrawScene | ValidatedDrawScene | dict[str, object] | str,
    *,
    domain: ResourceDomain | None = None,
) -> NativeDrawSession:
    """Validate a snapshot and open a caller-owned evaluator session."""
    if isinstance(snapshot, ValidatedDrawScene):
        scene = snapshot
    elif isinstance(snapshot, DrawScene):
        scene = validate_draw_scene(snapshot.to_dict())
    else:
        scene = validate_draw_scene(snapshot)
    return NativeDrawSession(scene, domain=domain)


def _visible(scene: ValidatedDrawScene, time: Fraction, side: Side | None) -> bool:
    return _window_visible(scene.start_ms, scene.end_ms, time, side)


def _window_visible(start: Fraction, end: Fraction, time: Fraction, side: Side | None) -> bool:
    return (time > start or (time == start and side is not Side.LEFT)) and (
        time < end or (time == end and side is Side.LEFT)
    )


def _active_rects(
    scene: ValidatedDrawScene, time: Fraction, side: Side | None
) -> tuple[Rect | AffineDrawable, ...]:
    if scene.version == VERSION:
        return scene.rects if _visible(scene, time, side) else ()
    return tuple(
        rect
        for rect in scene.rects
        if _window_visible(*cast("tuple[Fraction, Fraction]", rect.exact_window), time, side)
    )


def _roots(rects: tuple[Rect | AffineDrawable, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(ref.id for rect in rects for ref in _drawable_refs(rect)))


def _f64_bits(value: object, label: str) -> float:
    if type(value) is not str or _F64_BITS.fullmatch(value) is None:
        raise DrawSceneError(f"{label} requires f64 hex bits")
    result = cast("float", struct.unpack(">d", bytes.fromhex(value))[0])
    if not math.isfinite(result):
        raise DrawSceneError(f"{label} must be finite")
    return result


def _decode_color(color: object) -> dict[str, float | str]:
    if (
        type(color) is not dict
        or set(color) != {"type", "r", "g", "b", "a", "space"}
        or color["type"] != "color"
        or color["space"] != "encoded_srgb"
    ):
        raise DrawSceneError("Composition color result requires encoded-sRGB RGBA")
    result = {k: _f64_bits(color[k], f"Color {k}") for k in ("r", "g", "b", "a")}
    if any(not 0 <= v <= 1 for v in result.values()):
        raise DrawSceneError("Composition color outside [0,1]")
    return {**result, "space": "encoded_srgb"}


def _decode_frame(
    scene: ValidatedDrawScene,
    result_bytes: bytes,
    time: Fraction,
    side: Side | None,
    rects: tuple[Rect | AffineDrawable, ...],
    output_ids: tuple[str, ...],
) -> dict[str, object]:
    try:
        result = _strict_json(result_bytes)
    except (ValueError, TypeError) as error:
        raise DrawSceneError("Native evaluator returned invalid JSON") from error
    if type(result) is not dict or set(result) != {
        "format",
        "version",
        "author_sha256",
        "plan_sha256",
        "results",
    }:
        raise DrawSceneError("Native result envelope has unexpected fields")
    if type(result["version"]) is not int or (
        result["format"],
        result["version"],
        result["author_sha256"],
        result["plan_sha256"],
    ) != ("beatwright.exact_result", 1, scene.author_sha256, scene.plan_sha256):
        raise DrawSceneError("Native result identity mismatch")
    rows = result["results"]
    if type(rows) is not list or len(rows) != 1 or type(rows[0]) is not dict:
        raise DrawSceneError("Native result must contain one query row")
    row = rows[0]
    if (
        type(row.get("query_index")) is not int
        or row.get("query_index") != 0
        or row.get("status") != "success"
        or set(row) != {"query_index", "status", "values"}
    ):
        raise DrawSceneError("Native query failed or returned a malformed row")
    values = row["values"]
    if type(values) is not list or len(values) != len(output_ids):
        raise DrawSceneError("Native result root count mismatch")
    decoded = {}
    for expected, entry in zip(output_ids, values, strict=True):
        if (
            type(entry) is not dict
            or set(entry) != {"output", "value"}
            or entry["output"] != expected
        ):
            raise DrawSceneError("Native result root order mismatch")
        decoded[expected] = entry["value"]
    drawables = []
    for rect in rects:
        opacity = decoded[rect.opacity_ref.id]
        if (
            type(opacity) is not dict
            or set(opacity) != {"type", "bits"}
            or opacity["type"] != "scalar"
        ):
            raise DrawSceneError(f"Rect {rect.id!r} opacity result has wrong type")
        alpha = _f64_bits(opacity["bits"], "Opacity")
        if not 0 <= alpha <= 1:
            raise DrawSceneError(f"Rect {rect.id!r} opacity is outside [0,1]")
        if isinstance(rect, AffineDrawable):
            transform = decoded[rect.map_ref.id]
            if (
                type(transform) is not dict
                or set(transform)
                != {"type", "source", "destination", "a", "b", "c", "d", "tx", "ty"}
                or transform["type"] != "map"
                or transform["source"] != rect.local_space
                or transform["destination"] != scene.canvas.id
            ):
                raise DrawSceneError(f"Drawable {rect.id!r} map has wrong type or space")
            frame_row = {
                "id": rect.id,
                "kind": rect.kind,
                "map": {
                    name: _f64_bits(transform[name], f"Map {name}")
                    for name in ("a", "b", "c", "d", "tx", "ty")
                },
                "source_space": rect.local_space,
                "destination_space": scene.canvas.id,
                "width": rect.width,
                "height": rect.height,
                "opacity": alpha,
                "source_path": list(rect.source_path),
            }
            if rect.color_ref is not None:
                frame_row["color"] = _decode_color(decoded[rect.color_ref.id])
            if rect.kind == "text":
                frame_row["text_run"] = rect.text_run.to_dict()
                frame_row["paints"] = [_decode_color(decoded[ref.id]) for ref in rect.paint_refs]
            elif rect.kind == "rect":
                if rect.color_ref is None:
                    frame_row["fill"] = rect.fill
            else:
                assert rect.asset is not None
                frame_row["asset"] = {
                    "source_ref": rect.asset.source_ref,
                    "capture_sha256": rect.asset.capture_sha256,
                    "pixel_width": rect.asset.pixel_width,
                    "pixel_height": rect.asset.pixel_height,
                }
            drawables.append(frame_row)
            continue
        point = decoded[rect.center_ref.id]
        if (
            type(point) is not dict
            or set(point) != {"type", "space", "x", "y"}
            or point["type"] != "point"
            or point["space"] != scene.canvas.id
        ):
            raise DrawSceneError(f"Rect {rect.id!r} center result has wrong type or space")
        drawables.append(
            {
                "id": rect.id,
                "kind": "rect",
                "center_x": _f64_bits(point["x"], "Center x"),
                "center_y": _f64_bits(point["y"], "Center y"),
                "width": rect.width,
                "height": rect.height,
                "fill": rect.fill,
                "opacity": alpha,
            }
        )
    frame = {
        **_time_fields(time),
        "side": None if side is None else side.value,
        "drawables": drawables,
    }
    if scene.composition is not None:
        passes = []
        indices = []
        if scene.composition.passes:
            active_ids = {r.id for r in rects}
            indices = [i for i, r in enumerate(scene.rects) if r.id in active_ids]
        for p in scene.composition.passes:
            first = sum(i < p.first for i in indices)
            end = sum(i < p.end for i in indices)
            if first == end:
                continue
            value = decoded[p.opacity_ref.id]
            if (
                type(value) is not dict
                or set(value) != {"type", "bits"}
                or value["type"] != "scalar"
            ):
                raise DrawSceneError("Pass opacity result requires scalar")
            alpha = _f64_bits(value["bits"], "Pass opacity")
            if not 0 <= alpha <= 1:
                raise DrawSceneError("Pass opacity outside [0,1]")
            wire = p.to_dict()
            del wire["opacity_ref"]
            wire.update(first=first, end=end, opacity=alpha)
            passes.append(wire)
        frame.update(composition_profile=scene.composition.profile, passes=passes)
    return frame


class NativeDrawSession:
    """Serialize access to one native plan and at most one retained selection."""

    def __init__(
        self: Self, scene: ValidatedDrawScene, *, domain: ResourceDomain | None = None
    ) -> None:
        if type(scene) is not ValidatedDrawScene:
            raise TypeError("NativeDrawSession requires validated draw scene")
        from beatwright.runtime.engine import engine_identity, native_module

        native = native_module()
        self.scene = scene
        self.native = native
        self._lock = threading.RLock()
        self._token_lock = threading.Lock()
        self._current_token = None
        self._closing = False
        self._closed = False
        self.domain = (
            domain
            if domain is not None
            else native.ResourceDomain(
                plans=1,
                selections=1,
                results=1,
                active_calls=1,
                plan_wire_bytes=MAX_PLAN_BYTES,
                decoded_values=200_000,
                decoded_text_bytes=MAX_PLAN_BYTES,
            )
        )
        self.identity = {
            "bundle": engine_identity(),
            "native": native.identity(),
            "decode_policy": self.domain.decode_policy(),
        }
        self.evaluator = native.Evaluator(self.domain)
        self.selection = None
        self._selection_roots: tuple[str, ...] | None = None
        try:
            self.plan_handle = self.evaluator.load(scene.plan.encode("utf-8"))
            if scene.version == VERSION:
                self.selection = self.evaluator.select(self.plan_handle, scene.output_ids)
                self._selection_roots = scene.output_ids
        except BaseException as error:
            self.evaluator.close()
            if isinstance(
                error,
                (
                    native.RequestError,
                    native.CancelledError,
                    native.InvalidHandleError,
                    native.ClosedError,
                ),
            ):
                raise DrawSceneError(f"Native scene preparation failed: {error}") from error
            raise

    def sample(
        self: Self,
        time_ms: Fraction | int | str | float,
        *,
        side: Side | None = None,
        token: CancellationToken | None = None,
    ) -> dict[str, object]:
        """Sample active drawables at an exact millisecond time."""
        time = _exact(time_ms, "Frame time")
        if side is not None and type(side) is not Side:
            raise TypeError("Frame side requires Side or None")
        with self._lock:
            if self._closed:
                raise DrawSceneError("Native draw session is closed")
            token = token if token is not None else self.native.CancellationToken()
            if not isinstance(token, self.native.CancellationToken):
                raise TypeError("Frame cancellation requires a native CancellationToken")
            if token.is_cancelled():
                raise DrawSceneError("Native scene evaluation cancelled before sampling")
            rects = _active_rects(self.scene, time, side)
            if not rects and (
                self.scene.version != VERSION or not _visible(self.scene, time, side)
            ):
                empty = {
                    **_time_fields(time),
                    "side": None if side is None else side.value,
                    "drawables": [],
                }
                if self.scene.composition is not None:
                    empty.update(composition_profile=self.scene.composition.profile, passes=[])
                return empty
            roots = (
                composition_roots(
                    self.scene.rects,
                    self.scene.composition.passes,
                    [i for i, r in enumerate(self.scene.rects) if r in rects],
                )
                if self.scene.composition is not None and self.scene.composition.passes
                else _roots(rects)
            )
            batch = _canonical(
                {
                    "format": "beatwright.exact_batch",
                    "version": 1,
                    "outputs": list(roots),
                    "queries": [
                        {
                            "kind": "global",
                            "time": _rational(time),
                            "side": None if side is None else side.value,
                        }
                    ],
                }
            )
            try:
                with self._token_lock:
                    self._current_token = token
                    if self._closing:
                        token.cancel()
                if self._selection_roots != roots:
                    if self.selection is not None:
                        self.evaluator.drop(self.selection)
                        self.selection = None
                        self._selection_roots = None
                    if token.is_cancelled():
                        raise DrawSceneError("Native scene evaluation cancelled before selection")
                    self.selection = self.evaluator.select(self.plan_handle, roots, token)
                    self._selection_roots = roots
                if token.is_cancelled():
                    raise DrawSceneError("Native scene evaluation cancelled before sampling")
                handle = self.evaluator.evaluate(self.selection, batch.encode("utf-8"), token)
                try:
                    payload = self.evaluator.read(handle)
                finally:
                    self.evaluator.drop(handle)
            except (
                self.native.RequestError,
                self.native.CancelledError,
                self.native.InvalidHandleError,
                self.native.ClosedError,
            ) as error:
                raise DrawSceneError(f"Native scene evaluation failed: {error}") from error
            finally:
                with self._token_lock:
                    self._current_token = None
            return _decode_frame(self.scene, payload, time, side, rects, roots)

    def cancel(self: Self) -> None:
        """Signal the cancellation token for an active sample."""
        with self._token_lock:
            if self._current_token is not None:
                self._current_token.cancel()

    def close(self: Self) -> None:
        """Cancel active work and release the evaluator and retained handles."""
        with self._token_lock:
            self._closing = True
            if self._current_token is not None:
                self._current_token.cancel()
        with self._lock:
            if not self._closed:
                self._closed = True
                self.evaluator.close()

    def __enter__(self: Self) -> NativeDrawSession:
        return self

    def __exit__(self: Self, *_: object) -> None:
        self.close()

    def __del__(self: Self) -> None:
        if hasattr(self, "_lock") and hasattr(self, "evaluator"):
            self.close()
