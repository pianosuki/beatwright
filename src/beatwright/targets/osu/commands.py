"""Strict direct osu! proof for the experimental shared-engine Rect subset."""

from __future__ import annotations

import hashlib
import io
import json
import math
import struct
from collections.abc import Callable, Iterator, MutableMapping
from contextlib import contextmanager
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import cast

from PIL import Image

from beatwright.model import JsonObject
from beatwright.runtime.scene import (
    AffineDrawable,
    Rect,
    ValidatedDrawScene,
    validate_draw_scene,
)
from beatwright.targets.osu.canvas import canvas_projection

type StoryboardCommands = tuple[list[str], dict[str, bytes], int]


class DrawOsuUnsupported(ValueError):
    """The exact graph has no proven direct storyboard translation."""


@contextmanager
def _row_proof(drawable_id: str, refusals: MutableMapping[str, str] | None) -> Iterator[None]:
    try:
        yield
    except DrawOsuUnsupported as error:
        if refusals is None:
            raise
        refusals[drawable_id] = str(error)


MAX_DIRECT_COMMANDS = 4096


@dataclass(frozen=True)
class ScalarTrack:
    """A default and scalar segments on the storyboard's integer timeline."""

    default: float
    segments: tuple[tuple[int, int, float, float], ...]
    values: tuple[float, ...]


def _rational(value: object) -> Fraction:
    if type(value) is not dict or set(value) != {"numerator", "denominator"}:
        raise DrawOsuUnsupported("Expected exact rational in prepared plan")
    try:
        return Fraction(int(value["numerator"]), int(value["denominator"]))
    except (TypeError, ValueError, ZeroDivisionError) as error:
        raise DrawOsuUnsupported("Invalid exact rational in prepared plan") from error


def _integer(value: Fraction, label: str) -> int:
    if value.denominator != 1 or value < 0 or value > 2_147_483_647:
        raise DrawOsuUnsupported(f"{label} requires a nonnegative integer millisecond anchor")
    return int(value)


def _scalar(value: object) -> float:
    if type(value) is not dict or set(value) != {"type", "bits"} or value["type"] != "scalar":
        raise DrawOsuUnsupported("Expected scalar f64 in prepared graph")
    bits = value["bits"]
    if type(bits) is not str or len(bits) != 16:
        raise DrawOsuUnsupported("Invalid scalar f64 bits")
    try:
        result = cast("float", struct.unpack(">d", bytes.fromhex(bits))[0])
    except ValueError as error:
        raise DrawOsuUnsupported("Invalid scalar f64 bits") from error
    if not math.isfinite(result):
        raise DrawOsuUnsupported("Nonfinite scalar in prepared graph")
    return result


def _number(value: float) -> str:
    if not math.isfinite(value):
        raise DrawOsuUnsupported("Nonfinite projected storyboard value")
    return repr(value) if value != 0 else "0"


def _command(code: str, start: int, end: int, *values: float) -> str:
    return f" _{code},0,{start},{end}," + ",".join(_number(value) for value in values)


def compact_line(line: str, places: int) -> str:
    """Rewrite one storyboard line's projected values at a fixed decimal precision.

    A sprite header carries its anchor position in the last two fields. In a command, values
    follow the easing and time anchors. Times stay integral and colours return to integer form
    automatically.
    """
    if line.startswith("Sprite,"):
        head, _, last = line.rpartition(",")
        head, _, first = head.rpartition(",")
        return f"{head},{_compact(float(first), places)},{_compact(float(last), places)}"
    if not line.startswith(" "):
        return line
    fields = line.split(",")
    return ",".join([*fields[:4], *(_compact(float(value), places) for value in fields[4:])])


def _compact(value: float, places: int) -> str:
    rounded = round(value, places)
    if rounded == 0:
        return "0"
    text = repr(rounded)
    return text[:-2] if text.endswith(".0") else text


def _opacity_command_count(track: ScalarTrack | None, start: int | Fraction) -> int:
    segments = () if track is None else track.segments
    return 1 + (start > 0) + len(segments) + (not segments or segments[0][0] != 0)


def _opacity_commands(track: ScalarTrack | None, start: int, end: int) -> list[str]:
    """Emit a proved relative track with explicit pre-hide and exclusive end."""
    lines = [_command("F", 0, 0, 0)] if start > 0 else []
    segments = () if track is None else track.segments
    if not segments or segments[0][0] != 0:
        lines.append(_command("F", start, start, 1 if track is None else track.default))
    for a, b, first, last in segments:
        lines.append(
            _command("F", start + a, start + b, last)
            if a == b
            else _command("F", start + a, start + b, first, last)
        )
    lines.append(_command("F", end, end, 0))
    return lines


def _coordinate(value: object, axis: str) -> float:
    if type(value) is not dict or set(value) != {"type", "x", "y"} or value["type"] != "vec2":
        raise DrawOsuUnsupported("Expected vec2 f64 in prepared graph")
    return _scalar({"type": "scalar", "bits": value[axis]})


def _curve_track(curve: JsonObject, duration: int, *, axis: str | None = None) -> ScalarTrack:
    def component(value: JsonObject) -> float:
        return _scalar(value) if axis is None else _coordinate(value, axis)

    default = component(curve["default"])
    steps = curve.get("steps", [])
    tweens = curve.get("tweens", [])
    if steps and tweens:
        raise DrawOsuUnsupported("Mixed steps and tweens require a later direct proof")
    segments = []
    values = [default]
    if steps:
        for step in steps:
            at = _integer(_rational(step["start"]), "Step")
            if at >= duration:
                raise DrawOsuUnsupported("Step must occur inside the scene window")
            value = component(step["value"])
            segments.append((at, at, value, value))
            values.append(value)
    else:
        previous_end = -1
        for tween in tweens:
            if tween["ease"] != "linear_v1":
                raise DrawOsuUnsupported("Nonlinear easing has no direct osu! command proof")
            start = _integer(_rational(tween["start"]), "Tween start")
            end = _integer(_rational(tween["end"]), "Tween end")
            if start < previous_end or not start < end <= duration:
                raise DrawOsuUnsupported("Tween writers must be ordered inside the scene window")
            first, last = component(tween["from"]), component(tween["to"])
            segments.append((start, end, first, last))
            values.extend((first, last))
            previous_end = end
    return ScalarTrack(default, tuple(segments), tuple(values))


def _crop_track(track: ScalarTrack, begin: int, end: int) -> ScalarTrack:
    """Restrict a proven track without evaluating any tween interior."""
    default = track.default
    segments = []
    for a, b, first, last in track.segments:
        if b <= begin:
            default = last
            continue
        if a >= end:
            break
        if a < begin < b or a < end < b:
            raise DrawOsuUnsupported(
                "Clipping through a tween interior requires a later direct proof"
            )
        segments.append((a - begin, b - begin, first, last))
    values = (default, *(value for segment in segments for value in segment[2:]))
    return ScalarTrack(default, tuple(segments), tuple(values))


def _plan_tracks(
    scene: ValidatedDrawScene, refusals: MutableMapping[str, str] | None = None
) -> Iterator[tuple[Rect, ScalarTrack, ScalarTrack, ScalarTrack, int, int]]:
    plan = json.loads(scene.plan)
    slots: list[JsonObject] = plan["instructions"]
    bindings = {row["id"]: row for row in plan["bindings"]}
    curves = {row["id"]: row for row in plan["curves"]}
    clocks = {row["id"]: row for row in plan["clocks"]}
    domains = {row["id"]: row["unit"] for row in plan["domains"]}
    if scene.version == 1:
        start = _integer(scene.start_ms, "Scene start")
        end = _integer(scene.end_ms, "Scene end")

    def operand(node: JsonObject, name: str) -> JsonObject:
        matches = [item["slot"] for item in node["operands"] if item["address"] == name]
        if len(matches) != 1 or type(matches[0]) is not int or not 0 <= matches[0] < len(slots):
            raise DrawOsuUnsupported(f"Malformed {name} operand in prepared graph")
        return slots[matches[0]]

    def placed_curve(node: JsonObject) -> tuple[JsonObject, int, int]:
        if node["op"] != "binding_read_v1":
            raise DrawOsuUnsupported(f"Unsupported curve operation {node['op']}")
        binding = bindings.get(node["binding"])
        if binding is None or "clock" not in binding:
            raise DrawOsuUnsupported("Curve requires a placed global binding")
        clock = clocks.get(binding["clock"])
        curve = curves.get(binding["curve"])
        if clock is None or curve is None:
            raise DrawOsuUnsupported("Binding references missing clock or curve")
        if (
            domains.get(curve["domain"]) != "milliseconds"
            or clock["source_domain"] != curve["domain"]
        ):
            raise DrawOsuUnsupported("Binding requires a millisecond source domain")
        origin = _rational(clock["start_ms"])
        finish = _rational(clock["end_ms"])
        extent = _rational(clock["duration"])
        if (
            origin.denominator != 1
            or extent <= 0
            or finish - origin != extent
            or not origin <= start < end <= finish
            or _rational(clock["source_start"]) != 0
            or _rational(clock["source_rate"]) != 1
            or _rational(clock["source_extent"]) != extent
            or clock["start_side"] != "right"
            or clock["end_side"] != "right"
            or (scene.version == 1 and (origin != scene.start_ms or finish != scene.end_ms))
        ):
            raise DrawOsuUnsupported(
                "Placed clock must be forward identity covering the drawable window"
            )
        return curve, _integer(extent, "Clock duration"), int(origin)

    def binding_track(node: JsonObject, *, axis: str | None = None) -> ScalarTrack:
        curve, extent, origin = placed_curve(node)
        track = _curve_track(curve, extent, axis=axis)
        return _crop_track(track, start - origin, end - origin)

    def scalar_node(node: JsonObject) -> ScalarTrack:
        if node["op"] == "constant_v1":
            value = _scalar(node["constant"])
            return ScalarTrack(value, (), (value,))
        return binding_track(node)

    def point_node(node: JsonObject) -> tuple[ScalarTrack, ScalarTrack]:
        if node["op"] == "constant_v1":
            value = node["constant"]
            if value.get("type") != "point" or value.get("space") != scene.canvas.id:
                raise DrawOsuUnsupported("Constant center must be a canvas point")

            def coordinate(bits: str) -> float:
                return _scalar({"type": "scalar", "bits": bits})

            x, y = coordinate(value["x"]), coordinate(value["y"])
            return ScalarTrack(x, (), (x,)), ScalarTrack(y, (), (y,))
        if (
            node["op"] != "spatial_v1"
            or node.get("kind") != "point"
            or node.get("space") != scene.canvas.id
        ):
            raise DrawOsuUnsupported("Center requires a canvas point or spatial vec2 graph")
        pair = operand(node, "value")
        if pair["op"] == "binding_read_v1":
            return binding_track(pair, axis="x"), binding_track(pair, axis="y")
        if pair["op"] == "constant_v1":
            x, y = (_coordinate(pair["constant"], axis) for axis in ("x", "y"))
            return ScalarTrack(x, (), (x,)), ScalarTrack(y, (), (y,))
        if pair["op"] != "pack_vec2_v1":
            raise DrawOsuUnsupported("Point coordinates require vec2 constant, curve or pack_vec2")
        return scalar_node(operand(pair, "x")), scalar_node(operand(pair, "y"))

    by_id = {row["id"]: row for row in slots}
    for rect in scene.rects:
        if isinstance(rect, AffineDrawable):
            raise DrawOsuUnsupported("Rect plan requires legacy rectangle drawables")
        with _row_proof(rect.id, refusals):
            if scene.version == 2:
                window = cast("tuple[Fraction, Fraction]", rect.exact_window)
                start = _integer(window[0], "Drawable start")
                end = _integer(window[1], "Drawable end")
            center = by_id[rect.center_ref.id]
            opacity = by_id[rect.opacity_ref.id]
            x, y = point_node(center)
            alpha = scalar_node(opacity)
            if any(value < 0 or value > 1 for value in alpha.values):
                raise DrawOsuUnsupported(f"Rect {rect.id!r} opacity leaves [0,1]")
            if any(
                value - rect.width / 2 < 0 or value + rect.width / 2 > scene.canvas_width
                for value in x.values
            ):
                raise DrawOsuUnsupported(f"Rect {rect.id!r} can leave horizontal canvas bounds")
            if any(
                value - rect.height / 2 < 0 or value + rect.height / 2 > scene.canvas_height
                for value in y.values
            ):
                raise DrawOsuUnsupported(f"Rect {rect.id!r} can leave vertical canvas bounds")
            yield rect, x, y, alpha, start, end


def plan_draw_osu(
    snapshot: JsonObject | ValidatedDrawScene,
    project: JsonObject,
    *,
    directory: Path | None = None,
) -> StoryboardCommands:
    """Prove and emit all commands before the delivery writer touches output."""
    scene = snapshot if isinstance(snapshot, ValidatedDrawScene) else validate_draw_scene(snapshot)
    if scene.version == 5:
        for row in scene.rects:
            if isinstance(row, AffineDrawable) and row.kind == "text":
                raise DrawOsuUnsupported(
                    f"Text run {row.source_path!r}: direct osu! export is not supported. Use video"
                )
    if scene.version in (4, 5):
        composition = scene.composition
        if composition is None:
            raise DrawOsuUnsupported("Composed scenes require a composition profile")
        if composition.passes:
            source_path = composition.passes[0].source_path
            raise DrawOsuUnsupported(
                f"Isolated group {source_path!r}: direct osu! composition is not supported. "
                "Author a nonisolated portable variant or use video"
            )
        first = scene.rects[0] if scene.rects else None
        path = first.source_path if isinstance(first, AffineDrawable) else ()
        raise DrawOsuUnsupported(
            f"Composition {path!r}: encoded paint/tint requires a direct target proof. "
            "Author a legacy-compatible variant or use video"
        )
    if scene.version == 3:
        from beatwright.targets.osu.affine import plan_affine_osu

        return plan_affine_osu(scene, project, directory=directory)
    return _plan_rect_osu(scene, project)


def _plan_rect_osu(
    scene: ValidatedDrawScene,
    project: JsonObject,
    *,
    refusals: MutableMapping[str, str] | None = None,
) -> StoryboardCommands:
    projection = canvas_projection(project)
    if (scene.canvas_width, scene.canvas_height) != (
        projection["source_width"],
        projection["source_height"],
    ):
        raise DrawOsuUnsupported("Scene canvas differs from project canvas")
    image = Image.new("RGBA", (1, 1), "white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=False, compress_level=9)
    asset = buffer.getvalue()
    path = f"sb/{hashlib.sha256(asset).hexdigest()}.png"
    lines = []
    count = 0
    fit = float(projection["scale"])
    offset_x, offset_y = float(projection["offset_x"]), float(projection["offset_y"])
    scale = fit * 480 / 540

    def px(value: float) -> float:
        return 320 + (value * fit + offset_x - 480) * 480 / 540

    def py(value: float) -> float:
        return (value * fit + offset_y) * 480 / 540

    def add(
        lines_for_rect: list[str],
        code: str,
        track: ScalarTrack,
        convert: Callable[[float], tuple[float, ...]],
        start: int,
    ) -> None:
        lines_for_rect.append(_command(code, start, start, *convert(track.default)))
        for a, b, first, last in track.segments:
            absolute_a, absolute_b = start + a, start + b
            if a == b:
                lines_for_rect.append(_command(code, absolute_a, absolute_a, *convert(last)))
            else:
                lines_for_rect.append(_command(code, absolute_a, absolute_a, *convert(first)))
                lines_for_rect.append(
                    _command(code, absolute_a, absolute_b, *convert(first), *convert(last))
                )

    for rect, x, y, alpha, start, end in _plan_tracks(scene, refusals):
        item = [
            f'Sprite,Foreground,Centre,"{path}",{_number(px(x.default))},{_number(py(y.default))}'
        ]
        add(item, "MX", x, lambda v: (px(v),), start)
        add(item, "MY", y, lambda v: (py(v),), start)
        item.append(_command("V", start, start, rect.width * scale, rect.height * scale))
        rgb = tuple(int(rect.fill[index : index + 2], 16) for index in (1, 3, 5))
        item.append(_command("C", start, start, *rgb))
        item.extend(_opacity_commands(alpha, start, end))
        lines.extend(item)
        count += len(item) - 1
        if count > MAX_DIRECT_COMMANDS:
            raise DrawOsuUnsupported("Direct storyboard command count exceeds 4096")
    return lines, {path: asset} if lines else {}, count
