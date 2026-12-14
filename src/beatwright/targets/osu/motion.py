"""Prove direct motion for composition rectangle and image leaves.

The proof recognizes elementary positive diagonal maps from their structure, without
decomposition from native samples. Bounds enclose every linear segment and both sides of every
authored step.
"""

from __future__ import annotations

import hashlib
import io
import math
import struct
from dataclasses import asdict, dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import Self, cast

from PIL import Image

from beatwright.model import JsonObject
from beatwright.render.images import read_image
from beatwright.runtime.scene import AffineDrawable, ValidatedDrawScene
from beatwright.targets.osu.canvas import canvas_projection
from beatwright.targets.osu.commands import (
    MAX_DIRECT_COMMANDS,
    DrawOsuUnsupported,
    ScalarTrack,
    _command,
    _coordinate,
    _integer,
    _number,
    _opacity_commands,
    _scalar,
)
from beatwright.targets.osu.opacity import OpacityProof


class ImageAppearanceUnsupported(DrawOsuUnsupported):
    """Retain actual source inspection work when image admission refuses."""

    def __init__(self: Self, message: str, *, source_inspection_pixels: int = 0) -> None:
        super().__init__(message)
        self.source_inspection_pixels = source_inspection_pixels


def _fixed(value: float) -> ScalarTrack:
    return ScalarTrack(value, (), (value,))


def _affine(track: ScalarTrack, scale: float, offset: float = 0) -> ScalarTrack:
    def convert(value: float) -> float:
        result = value * scale + offset
        if not math.isfinite(result) or abs(result) > 1e7:
            raise DrawOsuUnsupported("Direct motion exceeds bounded numerical coordinate range")
        return result

    return ScalarTrack(
        convert(track.default),
        tuple((a, b, convert(first), convert(last)) for a, b, first, last in track.segments),
        tuple(convert(value) for value in track.values),
    )


def _add(left: ScalarTrack, right: ScalarTrack) -> ScalarTrack:
    if left.segments and right.segments:
        raise DrawOsuUnsupported(
            "Independent animated parent and child translations need a sum proof"
        )
    return _affine(left, 1, right.default) if left.segments else _affine(right, 1, left.default)


@dataclass(frozen=True, slots=True)
class DirectLeafMotion:
    """Proved axis-aligned drawable motion and its worst-case logical bounds."""

    drawable_id: str
    map_root: str
    start: int
    end: int
    x: ScalarTrack
    y: ScalarTrack
    scale_x: float
    scale_y: float
    opacity: ScalarTrack
    color: tuple[float, float, float, float]
    logical_bounds: tuple[float, float, float, float]
    numerical_error: tuple[float, float]
    simple_identity_map: bool = False
    image_appearance: str | None = None

    def to_dict(self: Self) -> JsonObject:
        """Report the proof policy, geometry bounds, and numerical error."""
        return {
            "policy": "elementary_positive_diagonal_motion_v1",
            "drawable_id": self.drawable_id,
            "map_root": self.map_root,
            "logical_bounds": list(self.logical_bounds),
            "numerical_error_logical_pixels": list(self.numerical_error),
            "image_appearance": self.image_appearance,
            "numerical_policy": "bounded_zero_pivot_forward_binary64_enclosure_v1",
            "scale": [self.scale_x, self.scale_y],
            "color": list(self.color),
            "opacity": asdict(self.opacity),
            "time_basis": "milliseconds_relative_to_operation_start",
            "x": asdict(self.x),
            "y": asdict(self.y),
        }

    def physical_bounds(
        self: Self, projection: JsonObject, guard: float = 1.0
    ) -> tuple[float, float, float, float]:
        """Project the motion bounds and expand them by a pixel guard."""
        x0, y0, x1, y1 = self.logical_bounds
        s = projection["scale"]
        return (
            x0 * s + projection["offset_x"] - guard,
            y0 * s + projection["offset_y"] - guard,
            x1 * s + projection["offset_x"] + guard,
            y1 * s + projection["offset_y"] + guard,
        )


class MotionProof:
    """Prove bounded drawable transforms and paint from the evaluator plan."""

    def __init__(self: Self, plan: JsonObject) -> None:
        self.alpha = OpacityProof(plan)
        self.nodes = self.alpha._by_id
        self.slots: list[JsonObject] = plan["instructions"]
        self._map_errors: dict[int, tuple[float, float, float, float]] = {}
        self._maps: dict[
            tuple[object, ...],
            tuple[tuple[float, float, ScalarTrack, ScalarTrack], tuple[float, float, float, float]],
        ] = {}
        self._pairs: dict[tuple[object, ...], tuple[ScalarTrack, ScalarTrack]] = {}
        self._colors: dict[object, tuple[float, float, float, float]] = {}

    def position(self: Self, root_id: str, start: int, end: int) -> tuple[ScalarTrack, ScalarTrack]:
        """Read a representable position track by signal ID."""
        return self.pair(self.nodes[root_id], start, end)

    def operands(self: Self, node: JsonObject, expected: tuple[str, ...]) -> dict[str, JsonObject]:
        """Check operand names and resolve their earlier instruction slots."""
        args = node["operands"]
        if tuple(a["address"] for a in args) != expected or any(
            type(a["slot"]) is not int or not 0 <= a["slot"] < node["slot"] for a in args
        ):
            raise DrawOsuUnsupported("Malformed direct motion operands")
        return {a["address"]: self.slots[a["slot"]] for a in args}

    def literal(self: Self, node: JsonObject) -> JsonObject:
        """Read a constant after charging the proof walk."""
        self.alpha.admit(0)
        if node["op"] != "constant_v1":
            raise DrawOsuUnsupported(
                "Direct motion requires a constant basis, pivot and encoded tint"
            )
        return cast("JsonObject", node["constant"])

    def pair(self: Self, node: JsonObject, start: int, end: int) -> tuple[ScalarTrack, ScalarTrack]:
        """Prove and cache the coordinate tracks of a vector signal."""
        key = node["slot"], start, end
        if key not in self._pairs:
            result = self._pair(node, start, end)
            self.alpha._charge_segments(sum(len(track.segments) for track in result))
            fixed_x, fixed_y = (
                _fixed(track.default)
                if all(value == track.default for value in track.values)
                else track
                for track in result
            )
            self._pairs[key] = (fixed_x, fixed_y)
        return self._pairs[key]

    def _pair(
        self: Self, node: JsonObject, start: int, end: int
    ) -> tuple[ScalarTrack, ScalarTrack]:
        self.alpha.admit(0)
        if node["op"] == "constant_v1":
            x, y = (_fixed(_coordinate(node["constant"], axis)) for axis in ("x", "y"))
            return x, y
        if node["op"] == "pack_vec2_v1":
            args = self.operands(node, ("x", "y"))
            if any(
                args[axis]["op"] not in ("constant_v1", "binding_read_v1") for axis in ("x", "y")
            ):
                raise DrawOsuUnsupported(
                    "Packed translation requires elementary scalar literals or curves"
                )
            x, y = (self.alpha._alpha(args[axis], start, end) for axis in ("x", "y"))
            return x, y
        if node["op"] != "binding_read_v1":
            raise DrawOsuUnsupported(
                "Translation requires literal, packed scalar or placed vec2 curve"
            )
        x, y = (self.alpha.placed_track(node, start, end, axis=axis) for axis in ("x", "y"))
        return x, y

    def map(
        self: Self, node: JsonObject, start: int, end: int, depth: int = 0
    ) -> tuple[float, float, ScalarTrack, ScalarTrack]:
        """Prove a positive diagonal map over the requested interval."""
        key = node["slot"], start, end
        if key not in self._maps:
            result = self._map(node, start, end, depth)
            self.alpha._charge_segments(len(result[2].segments) + len(result[3].segments))
            self._maps[key] = result, self._map_errors[node["slot"]]
        result, error = self._maps[key]
        self._map_errors[node["slot"]] = error
        return result

    def _map(
        self: Self, node: JsonObject, start: int, end: int, depth: int = 0
    ) -> tuple[float, float, ScalarTrack, ScalarTrack]:
        self.alpha.admit(depth)
        if node["op"] == "affine_components_v1":
            args = self.operands(node, ("position", "pivot", "angle", "shear", "scale"))
            angle = self.literal(args["angle"])
            if (
                angle.get("type") != "angle"
                or _scalar({"type": "scalar", "bits": angle["radians"]}) != 0
            ):
                raise DrawOsuUnsupported(
                    "Rotation requires a proved anchor and elementary angle track"
                )
            pivot = self.literal(args["pivot"])
            shear = self.literal(args["shear"])
            scale = self.literal(args["scale"])
            sx, sy = (_coordinate(scale, axis) for axis in ("x", "y"))
            if sx <= 0 or sy <= 0 or any(_coordinate(shear, axis) != 0 for axis in ("x", "y")):
                raise DrawOsuUnsupported(
                    "Direct motion requires positive diagonal scale without shear"
                )
            if any(_coordinate(pivot, axis) != 0 for axis in ("x", "y")):
                raise DrawOsuUnsupported(
                    "Nonzero pivot requires bounded native intermediate arithmetic proof"
                )
            if max(sx, sy) > 1e4 or min(sx, sy) < 1e-4:
                raise DrawOsuUnsupported("Direct basis scale exceeds numerical proof range")
            x, y = self.pair(args["position"], start, end)
            # Zero pivot/angle/shear removes cancellation and trigonometric
            # evaluation. At |position|<=1e7, 1e-6 exceeds 64 binary64
            # roundoff units at the largest admitted operand. This includes
            # elementary interpolation and component construction. Compose
            # propagates these errors without cancellation below.
            self._map_errors[node["slot"]] = (1e-6, 1e-6, 0.0, 0.0)
            return (
                sx,
                sy,
                _affine(x, 1, _coordinate(pivot, "x") * (1 - sx)),
                _affine(y, 1, _coordinate(pivot, "y") * (1 - sy)),
            )
        if node["op"] == "affine_compose_v1":
            args = self.operands(node, ("parent", "child"))
            if args["parent"]["type"]["source"] != args["child"]["type"]["destination"]:
                raise DrawOsuUnsupported("Direct map composition spaces do not join")
            a, d, x, y = self.map(args["parent"], start, end, depth + 1)
            ca, cd, cx, cy = self.map(args["child"], start, end, depth + 1)
            if not all(1e-4 <= v <= 1e4 for v in (a * ca, d * cd)):
                raise DrawOsuUnsupported("Composed scale exceeds numerical proof range")
            ex, ey, ea, ed = self._map_errors[args["parent"]["slot"]]
            cex, cey, cea, ced = self._map_errors[args["child"]["slot"]]
            eps = 64 * 2**-52
            mx, my = max(abs(v) for v in cx.values), max(abs(v) for v in cy.values)
            self._map_errors[node["slot"]] = (
                ex + abs(a) * cex + mx * ea + ea * cex + eps * (1e7 + abs(a) * mx),
                ey + abs(d) * cey + my * ed + ed * cey + eps * (1e7 + abs(d) * my),
                abs(a) * cea + abs(ca) * ea + ea * cea + eps * abs(a * ca),
                abs(d) * ced + abs(cd) * ed + ed * ced + eps * abs(d * cd),
            )
            return a * ca, d * cd, _add(x, _affine(cx, a)), _add(y, _affine(cy, d))
        raise DrawOsuUnsupported(
            f"Map operation {node['op']!r} has no elementary direct motion proof"
        )

    def color(self: Self, node: JsonObject, depth: int = 0) -> tuple[float, float, float, float]:
        """Prove a constant color through the supported paint operations."""
        key = node["slot"]
        if key not in self._colors:
            self._colors[key] = self._color(node, depth)
        return self._colors[key]

    def _color(self: Self, node: JsonObject, depth: int = 0) -> tuple[float, float, float, float]:
        self.alpha.admit(depth)
        if node["op"] == "color_multiply_v1":
            args = self.operands(node, ("left", "right"))
            left = self.color(args["left"], depth + 1)
            right = self.color(args["right"], depth + 1)
            red, green, blue, alpha = (a * b for a, b in zip(left, right, strict=True))
            return red, green, blue, alpha
        value = self.literal(node)
        if value.get("type") != "color" or value.get("space") != "encoded_srgb":
            raise DrawOsuUnsupported("Direct tint requires fixed encoded-sRGB color")
        red, green, blue, alpha = (_scalar({"type": "scalar", "bits": value[c]}) for c in "rgba")
        if any(not 0 <= channel <= 1 for channel in (red, green, blue, alpha)):
            raise DrawOsuUnsupported("Direct color leaves [0,1]")
        return red, green, blue, alpha

    def opacity(self: Self, node: JsonObject, start: int, end: int, depth: int = 0) -> ScalarTrack:
        """Prove an opacity track over a bounded interval."""
        self.alpha.admit(depth)
        if node["op"] == "scalar_math_v1":
            args = self.operands(node, ("left", "right"))
            for child in args.values():
                self.opacity(child, start, end, depth + 1)
        track = self.alpha._alpha(node, start, end)
        if any(not 0 <= value <= 1 for value in track.values):
            raise DrawOsuUnsupported("Every direct opacity intermediate must stay in [0,1]")
        return track

    def prove(self: Self, row: AffineDrawable) -> DirectLeafMotion:
        """Prove that the drawable can use direct storyboard motion."""
        try:
            if row.kind not in ("rect", "image"):
                raise DrawOsuUnsupported(
                    "Direct motion supports rectangle and captured image leaves"
                )
            window = cast("tuple[Fraction, Fraction]", row.exact_window)
            start, end = (_integer(t, "Drawable anchor") for t in window)
            sx, sy, x, y = self.map(self.nodes[row.map_ref.id], start, end)
            if not x.segments and not y.segments:
                raise DrawOsuUnsupported("Constant maps retain their existing static treatment")
            if not all(math.isfinite(v) and 0 < v <= 1e7 for v in (sx, sy)):
                raise DrawOsuUnsupported("Direct scale exceeds bounded numerical range")
            color = (
                self.color(self.nodes[row.color_ref.id])
                if row.color_ref is not None
                else (1, 1, 1, 1)
            )
            opacity = _affine(self.opacity(self.nodes[row.opacity_ref.id], start, end), color[3])
            ex, ey, ea, ed = self._map_errors[self.nodes[row.map_ref.id]["slot"]]
            ex += row.width * ea / 2
            ey += row.height * ed / 2
            if max(ex, ey) > 1e-3:
                raise DrawOsuUnsupported(
                    "Composed native arithmetic exceeds 0.001 logical-pixel enclosure"
                )
            hx, hy = row.width * sx / 2 + ex, row.height * sy / 2 + ey
            bounds = (
                math.nextafter(min(x.values) - hx, -math.inf),
                math.nextafter(min(y.values) - hy, -math.inf),
                math.nextafter(max(x.values) + hx, math.inf),
                math.nextafter(max(y.values) + hy, math.inf),
            )
            return DirectLeafMotion(
                row.id,
                row.map_ref.id,
                start,
                end,
                x,
                y,
                sx,
                sy,
                opacity,
                color,
                bounds,
                (ex, ey),
                self.nodes[row.map_ref.id]["op"] == "affine_components_v1" and sx == sy == 1,
            )
        except (KeyError, TypeError, IndexError) as error:
            raise DrawOsuUnsupported(
                f"Drawable {row.source_path!r}: malformed direct motion graph"
            ) from error
        except DrawOsuUnsupported as error:
            raise DrawOsuUnsupported(f"Drawable {row.source_path!r}: {error}") from error

    def try_proof(self: Self, row: AffineDrawable) -> DirectLeafMotion | None:
        """Return a direct motion proof when the drawable qualifies."""
        try:
            return self.prove(row)
        except DrawOsuUnsupported:
            return None


def _f32_exact(value: float) -> bool:
    try:
        return math.isfinite(value) and struct.unpack("f", struct.pack("f", value))[0] == value
    except OverflowError, struct.error:
        return False


def _exact_operation(left: float, right: float, *, multiply: bool = False) -> float | None:
    result = left * right if multiply else left + right
    exact = Fraction(left) * Fraction(right) if multiply else Fraction(left) + Fraction(right)
    return result if _f32_exact(result) and Fraction(result) == exact else None


def qualify_image_motion(
    scene: ValidatedDrawScene, row: AffineDrawable, proof: DirectLeafMotion, projection: JsonObject
) -> DirectLeafMotion:
    """Verify 1:1 pixel alignment for a held image in native and osu! playback.

    The image must stay fully opaque and align to the same pixel grid
    after storyboard command values are formatted and parsed.
    """
    if row.kind != "image":
        return proof
    asset = row.asset
    if asset is None:
        raise DrawOsuUnsupported("Image motion requires a captured asset")
    message = (
        f"Drawable {row.source_path!r}: image fractional filtering appearance is "
        "unqualified. Use a held pixel-aligned pose or video"
    )
    if not proof.simple_identity_map or any(
        a != b for track in (proof.x, proof.y) for a, b, _, _ in track.segments
    ):
        raise DrawOsuUnsupported(message)
    fit = projection["scale"]
    # A power-of-two fit preserves texel geometry without decimal or binary32
    # rounding. Every subsequent native intermediate is checked independently.
    if not _f32_exact(fit) or fit <= 0 or math.frexp(fit)[0] != 0.5:
        raise DrawOsuUnsupported(message)
    if (
        not _f32_exact(row.width)
        or not _f32_exact(row.height)
        or _exact_operation(row.width, fit, multiply=True) != asset.pixel_width
        or _exact_operation(row.height, fit, multiply=True) != asset.pixel_height
    ):
        raise DrawOsuUnsupported(message)
    # Intrinsic-pixel SVG definitions remove the dimension reciprocal. Prove both the explicit
    # local scale and its complete stage product exactly, since matching final dimensions alone
    # cannot certify intermediate steps.
    for logical, pixels in (
        (row.width, asset.pixel_width),
        (row.height, asset.pixel_height),
    ):
        ratio = logical / pixels
        if (
            not _f32_exact(ratio)
            or Fraction(ratio) != Fraction(logical) / pixels
            or _exact_operation(ratio, fit, multiply=True) != 1
        ):
            raise DrawOsuUnsupported(message)
    target_scale = fit * 480 / 540
    sx = float(_number(row.width / asset.pixel_width * target_scale))
    sy = float(_number(row.height / asset.pixel_height * target_scale))
    if sx / (480 / 540) != 1 or sy / (480 / 540) != 1:
        raise DrawOsuUnsupported(message)
    for axis, track, extent in (
        ("x", proof.x, asset.pixel_width),
        ("y", proof.y, asset.pixel_height),
    ):
        offset = projection[f"offset_{axis}"]
        if not _f32_exact(offset):
            raise DrawOsuUnsupported(message)
        for value in track.values:
            if not _f32_exact(value):
                raise DrawOsuUnsupported(message)
            product = _exact_operation(value, fit, multiply=True)
            center = None if product is None else _exact_operation(product, offset)
            if center is None:
                raise DrawOsuUnsupported(message)
            first = _exact_operation(center, -extent / 2)
            last = _exact_operation(center, extent / 2)
            if first is None or last is None or not first.is_integer() or not last.is_integer():
                raise DrawOsuUnsupported(message)
            if axis == "x":
                encoded = float(_number(320 + (value * fit + offset - 480) * 480 / 540))
                reparsed = 480 + (encoded - 320) / (480 / 540)
            else:
                encoded = float(_number((value * fit + offset) * 480 / 540))
                reparsed = encoded / (480 / 540)
            if reparsed != center or not _f32_exact(reparsed):
                raise DrawOsuUnsupported(message)
    if any(value != 1 for value in proof.opacity.values):
        raise DrawOsuUnsupported(
            f"Drawable {row.source_path!r}: held direct image requires final opacity identically one. "
            "A separate color-error contract must cover transparent straight-RGBA quantization"
        )
    return replace(proof, image_appearance="held_pixel_aligned_1to1_candidate_v2")


def inside_canvas(
    scene: ValidatedDrawScene, proof: DirectLeafMotion, projection: JsonObject
) -> bool:
    """Require the same guarded swept support in logical clip and stage."""
    x0, y0, x1, y1 = proof.physical_bounds(projection)
    fit = float(cast("float", projection["scale"]))
    offset_x, offset_y = (
        float(cast("float", projection["offset_x"])),
        float(cast("float", projection["offset_y"])),
    )
    left = max(0.0, offset_x)
    top = max(0.0, offset_y)
    right = min(960.0, offset_x + scene.canvas_width * fit)
    bottom = min(540.0, offset_y + scene.canvas_height * fit)
    return left < x0 < x1 < right and top < y0 < y1 < bottom


def emit_direct_leaf(
    scene: ValidatedDrawScene,
    row: AffineDrawable,
    project: JsonObject,
    directory: Path | None = None,
    *,
    proof: DirectLeafMotion | None = None,
    asset_facts: dict[tuple[str, int, int], bool] | None = None,
    allow_unqualified_appearance: bool = False,
) -> tuple[list[str], dict[str, bytes], int, JsonObject]:
    """Emit a storyboard sprite and commands from a direct motion proof."""
    import json

    proof = proof or MotionProof(json.loads(scene.plan)).prove(row)
    projection = project if "source_width" in project else canvas_projection(project)
    if proof.drawable_id != row.id or proof.map_root != row.map_ref.id:
        raise DrawOsuUnsupported("Direct motion proof belongs to a different drawable")
    if not inside_canvas(scene, proof, projection):
        raise DrawOsuUnsupported(
            f"Drawable {row.source_path!r}: guarded swept support is not strictly interior"
        )
    inspection_pixels = 0
    inspection_cached = False
    if row.kind == "image":
        if allow_unqualified_appearance:
            proof = replace(proof, image_appearance="diagnostic_unqualified_image_filtering_v1")
        else:
            proof = qualify_image_motion(scene, row, proof, projection)
        if directory is None:
            raise DrawOsuUnsupported("Image motion requires captured build directory")
        asset = row.asset
        if asset is None:
            raise DrawOsuUnsupported(f"Drawable {row.source_path!r}: missing captured asset")
        try:
            data = read_image(directory, asdict(asset))
        except (ValueError, OSError) as error:
            raise DrawOsuUnsupported(f"Drawable {row.source_path!r}: {error}") from error
        pw, ph = asset.pixel_width, asset.pixel_height
        if not allow_unqualified_appearance:
            facts = {} if asset_facts is None else asset_facts
            key = (asset.capture_sha256, pw, ph)
            inspection_cached = key in facts
            if not inspection_cached:
                with Image.open(io.BytesIO(data)) as source:
                    opaque = source.getchannel("A").getextrema() == (255, 255)
                facts[key] = opaque
                inspection_pixels = pw * ph
            if facts[key] is not True:
                raise ImageAppearanceUnsupported(
                    f"Drawable {row.source_path!r}: held direct image requires opaque captured pixels. "
                    "A separate color-error contract must cover transparent straight-RGBA quantization",
                    source_inspection_pixels=inspection_pixels,
                )
            proof = replace(proof, image_appearance="opaque_held_pixel_aligned_1to1_v2")
    else:
        buffer = io.BytesIO()
        Image.new("RGBA", (1, 1), "white").save(buffer, format="PNG", compress_level=9)
        data, pw, ph = buffer.getvalue(), 1, 1
    path = f"sb/{hashlib.sha256(data).hexdigest()}.png"
    fit = float(cast("float", projection["scale"]))
    offset_x, offset_y = (
        float(cast("float", projection["offset_x"])),
        float(cast("float", projection["offset_y"])),
    )
    s = fit * 480 / 540

    def px(v: float) -> float:
        return 320 + (v * fit + offset_x - 480) * 480 / 540

    def py(v: float) -> float:
        return (v * fit + offset_y) * 480 / 540

    lines = [
        f'Sprite,Foreground,Centre,"{path}",{_number(px(proof.x.default))},{_number(py(proof.y.default))}'
    ]
    for code, track, convert in (("MX", proof.x, px), ("MY", proof.y, py)):
        if not track.segments or track.segments[0][0] != 0:
            lines.append(_command(code, proof.start, proof.start, convert(track.default)))
        for a, b, first, last in track.segments:
            lines.append(
                _command(code, proof.start + a, proof.start + b, convert(last))
                if a == b
                else _command(code, proof.start + a, proof.start + b, convert(first), convert(last))
            )
    target_x = row.width * proof.scale_x / pw * s
    target_y = row.height * proof.scale_y / ph * s
    if not all(1e-9 <= value <= 1e7 for value in (target_x, target_y)):
        raise DrawOsuUnsupported("Direct sprite registration scale exceeds target numerical range")
    lines.append(
        _command(
            "V",
            proof.start,
            proof.start,
            target_x,
            target_y,
        )
    )
    lines.append(
        _command("C", proof.start, proof.start, *(round(c * 255) for c in proof.color[:3]))
    )
    lines.extend(_opacity_commands(proof.opacity, proof.start, proof.end))
    if len(lines) - 1 > MAX_DIRECT_COMMANDS:
        raise DrawOsuUnsupported("Direct motion exceeds 4096 storyboard commands")
    return (
        lines,
        {path: data},
        len(lines) - 1,
        {
            "policy": "elementary_positive_diagonal_motion_v1",
            "logical_bounds": list(proof.logical_bounds),
            "physical_bounds": list(proof.physical_bounds(projection)),
            "appearance_contract": "fixed encoded-sRGB tint rounded to nearest 8-bit target channel",
            "image_appearance": proof.image_appearance,
            "image_alpha_inspection_pixels": inspection_pixels,
            "image_alpha_inspection_cached": inspection_cached,
        },
    )
