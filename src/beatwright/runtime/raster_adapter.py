"""Exact rectangle and isolation operators for the encoded-byte raster profile."""

from __future__ import annotations

import hashlib
import json
import math
import struct
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Self

from beatwright.model import JsonObject

if TYPE_CHECKING:
    from beatwright.runtime.raster_binding import _AlphaBinding

type _Clip = tuple[int, int, int, int]

UPSTREAM_PROFILE = "encoded_srgb_source_over_v1"
EXPERIMENTAL_PROFILE = "experimental_encoded_straight_byte_source_over_v1"
BACKEND = "typed_raster_operators_descriptor_v1"
MAX_NODES = 256
MAX_DEPTH = 16


class AdapterRefusal(ValueError):
    """The sampled frame cannot be represented by this experimental subset."""


@dataclass(frozen=True, slots=True)
class Provenance:
    """Identify the build, scene, and source path behind a raster operator."""

    build: str
    scene: str
    frame_index: int
    item_id: str
    source_path: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Rectangle:
    """A solid rectangle on the fitted backing grid."""

    provenance: Provenance
    logical_edges: tuple[float, float, float, float]
    destination: tuple[int, int, int, int]
    rgba: tuple[int, int, int, int]
    opacity: int


@dataclass(frozen=True, slots=True)
class AlphaPaint:
    """A coverage plane painted at a destination on the backing grid."""

    provenance: Provenance
    sha256: str
    destination: tuple[int, int, int, int]
    paint: tuple[int, int, int, int]
    opacity: int


@dataclass(frozen=True, slots=True)
class Group:
    """An ordered range of operators composited inside a clipped surface."""

    provenance: Provenance
    interval: tuple[int, int]
    clip: tuple[int, int, int, int]
    opacity: int
    children: tuple[Rectangle | AlphaPaint | Group, ...]


@dataclass(frozen=True, slots=True)
class Frame:
    """Raster operators for one exact time and discontinuity side."""

    provenance: Provenance
    time: tuple[tuple[str, object], ...]
    layers: tuple[Rectangle | AlphaPaint | Group, ...]


@dataclass(frozen=True, slots=True)
class BackingGrid:
    """Logical, CSS, and device sizes used to fit the canvas."""

    logical: tuple[int, int]
    backing: tuple[int, int]
    css: tuple[float, float]
    dpr: float

    @property
    def scale(self: Self) -> Fraction:
        """Return the exact uniform scale that fits the logical canvas."""
        return min(
            Fraction(device, logical)
            for device, logical in zip(self.backing, self.logical, strict=True)
        )

    @property
    def offset(self: Self) -> tuple[Fraction, Fraction]:
        """Center the fitted canvas in the backing buffer."""
        scale = self.scale
        return (
            (self.backing[0] - self.logical[0] * scale) / 2,
            (self.backing[1] - self.logical[1] * scale) / 2,
        )

    def edges(
        self: Self, edges: tuple[Fraction | int, Fraction | int, Fraction | int, Fraction | int]
    ) -> tuple[Fraction, Fraction, Fraction, Fraction]:
        """Map logical rectangle edges to the backing grid."""
        dx, dy = self.offset
        scale = self.scale
        return (
            edges[0] * scale + dx,
            edges[1] * scale + dy,
            edges[2] * scale + dx,
            edges[3] * scale + dy,
        )

    def wire(self: Self) -> dict[str, list[int] | list[str] | str]:
        """Encode the grid with bit-exact CSS dimensions and pixel ratio."""
        return {
            "logical": list(self.logical),
            "backing": list(self.backing),
            "css": [struct.pack(">d", v).hex() for v in self.css],
            "dpr": struct.pack(">d", self.dpr).hex(),
        }


def backing_grid(
    logical: tuple[int, int],
    backing: tuple[int, int],
    *,
    css: tuple[float, float] | None = None,
    dpr: float = 1.0,
) -> BackingGrid:
    """Validate logical and backing dimensions and construct the fitted grid."""
    for size in (logical, backing):
        if (
            type(size) is not tuple
            or len(size) != 2
            or any(type(v) is not int or not 0 < v <= 4096 for v in size)
        ):
            raise AdapterRefusal("positive integral backing grid dimensions must be in 1..4096")
    css = backing if css is None else css
    if (
        type(css) is not tuple
        or len(css) != 2
        or any(type(v) not in (int, float) or not 0 < v <= 65536 for v in css)
        or type(dpr) not in (int, float)
        or not 0 < dpr <= 16
    ):
        raise AdapterRefusal("invalid backing grid CSS dimensions or DPR")
    return BackingGrid(logical, backing, (float(css[0]), float(css[1])), float(dpr))


def check_profile(profile: object) -> None:
    """Require the supported sampled raster profile."""
    if type(profile) is not str or profile != EXPERIMENTAL_PROFILE:
        raise AdapterRefusal("explicit experimental profile required")


@dataclass(frozen=True, slots=True)
class Request:
    """A raster request carrying its profile, grid, and ordered frames."""

    build_id: str
    backend: str
    profile: str
    grid: BackingGrid
    frames: tuple[Frame, ...]

    @property
    def logical_size(self: Self) -> tuple[int, int]:
        """Return the project canvas width and height."""
        return self.grid.logical

    @property
    def backing_size(self: Self) -> tuple[int, int]:
        """Return the physical backing buffer width and height."""
        return self.grid.backing


def _number(value: object, name: str) -> Fraction:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AdapterRefusal(f"{name} must be finite")
    if not math.isfinite(value):
        raise AdapterRefusal(f"{name} must be finite")
    return Fraction(value)


def _byte(value: object, name: str) -> int:
    number = _number(value, name)
    result = number * 255
    if number < 0 or number > 1 or result.denominator != 1:
        raise AdapterRefusal(f"{name} is not exactly representable as a byte")
    return int(result)


_NORMALIZED_RGB_BYTES = {byte / 255: byte for byte in range(256)}


def _normalized_rgb_byte(value: object, name: str) -> int:
    # Match the binary64 encoding used by the author hex-color constructor.
    # No nearby value acquires a byte through rounding.
    if type(value) not in (int, float) or value not in _NORMALIZED_RGB_BYTES:
        raise AdapterRefusal(f"{name} is not a canonical normalized byte")
    return _NORMALIZED_RGB_BYTES[value]


def _identity(value: object, name: str) -> str:
    message = f"{name} must be a nonempty UTF-8 identity of at most 128 bytes"
    if type(value) is not str or not value or len(value) > 128:
        raise AdapterRefusal(message)
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise AdapterRefusal(message) from error
    if len(encoded) > 128:
        raise AdapterRefusal(message)
    return value


def _path(value: object) -> tuple[str, ...]:
    if type(value) is not list or any(type(x) is not str or not x for x in value):
        raise AdapterRefusal("source_path must be a list of nonempty strings")
    if len(value) > 17:
        raise AdapterRefusal("source_path exceeds depth limit")
    for part in value:
        _identity(part, "source path component")
    return tuple(value)


def _edge(value: Fraction) -> float:
    try:
        result = float(value)
    except OverflowError as error:
        raise AdapterRefusal("rectangle edge exceeds binary64") from error
    if not math.isfinite(result) or Fraction(result) != value:
        raise AdapterRefusal("rectangle edge is not exactly representable as binary64")
    return result


def _clip(bounds: object, inherited: _Clip) -> _Clip:
    if type(bounds) is not dict or set(bounds) != {"x", "y", "width", "height"}:
        raise AdapterRefusal("pass bounds are malformed")
    x, y, w, h = (_number(bounds[k], f"bounds.{k}") for k in ("x", "y", "width", "height"))
    if w < 0 or h < 0 or any(v.denominator != 1 for v in (x, y, x + w, y + h)):
        raise AdapterRefusal("pass clip edges must be integral")
    left, top, right, bottom = inherited
    return (max(left, int(x)), max(top, int(y)), min(right, int(x + w)), min(bottom, int(y + h)))


def _mapped_edges(row: JsonObject, label: str) -> tuple[Fraction, Fraction, Fraction, Fraction]:
    m = row.get("map")
    if type(m) is not dict or set(m) != {"a", "b", "c", "d", "tx", "ty"}:
        raise AdapterRefusal(f"{label} requires sampled affine map")
    a, b, c, d, tx, ty = (_number(m[k], f"map.{k}") for k in ("a", "b", "c", "d", "tx", "ty"))
    if b != 0 or c != 0 or a <= 0 or d <= 0:
        raise AdapterRefusal(f"{label} map must have positive axis-aligned scale")
    w, h = (_number(row.get(k), k) for k in ("width", "height"))
    if w <= 0 or h <= 0:
        raise AdapterRefusal(f"{label} dimensions must be positive")
    return (tx - a * w / 2, ty - d * h / 2, tx + a * w / 2, ty + d * h / 2)


def _rgba(row: JsonObject, constant_rgb: Collection[str], label: str) -> tuple[int, int, int, int]:
    color = row.get("color")
    if (
        type(color) is not dict
        or set(color) != {"r", "g", "b", "a", "space"}
        or color["space"] != "encoded_srgb"
    ):
        raise AdapterRefusal(f"{label} requires encoded-sRGB sampled color")
    rgb_byte = _normalized_rgb_byte if row["id"] in constant_rgb else _byte
    return (
        rgb_byte(color["r"], "color.r"),
        rgb_byte(color["g"], "color.g"),
        rgb_byte(color["b"], "color.b"),
        _byte(color["a"], "color.a"),
    )


def adapt_sampled_frames(
    frames: Sequence[JsonObject],
    *,
    build_id: str,
    scene_ids: Sequence[str],
    logical_size: tuple[int, int],
    backing_size: tuple[int, int],
    profile: str,
    grid: BackingGrid | None = None,
) -> Request:
    """Build typed operators from sampled v4 frames on an admitted backing grid."""
    return _adapt_sampled_frames(
        frames,
        build_id=build_id,
        scene_ids=scene_ids,
        logical_size=logical_size,
        backing_size=backing_size,
        profile=profile,
        grid=grid,
    )


def _adapt_sampled_frames(
    frames: Sequence[JsonObject],
    *,
    build_id: str,
    scene_ids: Sequence[str],
    logical_size: tuple[int, int],
    backing_size: tuple[int, int],
    profile: str,
    grid: BackingGrid | None,
    constant_rgb_rows: Sequence[Collection[str]] | None = None,
    alpha_rows: Sequence[Mapping[str, _AlphaBinding]] | None = None,
) -> Request:
    _identity(build_id, "build identity")
    check_profile(profile)
    if grid is None:
        if backing_size != logical_size:
            raise AdapterRefusal("positive integral unit backing grid required")
        grid = backing_grid(logical_size, backing_size)
    elif (
        type(grid) is not BackingGrid
        or grid.logical != logical_size
        or grid.backing != backing_size
        or grid != backing_grid(logical_size, backing_size, css=grid.css, dpr=grid.dpr)
    ):
        raise AdapterRefusal("admitted backing grid required")
    if (
        type(frames) not in (tuple, list)
        or type(scene_ids) not in (tuple, list)
        or len(frames) != len(scene_ids)
    ):
        raise AdapterRefusal("frame and scene identity counts must match")
    canvas = (0, 0, *logical_size)
    fitted_canvas = grid.edges(canvas)
    result = []
    count = 0
    for frame_index, (frame, scene_id) in enumerate(zip(frames, scene_ids, strict=True)):
        source_constant_rgb = () if constant_rgb_rows is None else constant_rgb_rows[frame_index]
        source_alpha_rows = {} if alpha_rows is None else alpha_rows[frame_index]
        _identity(scene_id, "scene identity")
        if type(frame) is not dict or frame.get("composition_profile") != UPSTREAM_PROFILE:
            raise AdapterRefusal("sampled composition profile required")
        rows, passes = frame.get("drawables"), frame.get("passes")
        if type(rows) is not list or type(passes) is not list:
            raise AdapterRefusal("sampled drawable and pass lists required")
        count += len(rows) + len(passes)
        if count > MAX_NODES:
            raise AdapterRefusal("operator node limit exceeded")
        row_ids = set()
        for row in rows:
            if type(row) is not dict:
                raise AdapterRefusal("malformed drawable")
            row_id = _identity(row.get("id"), "drawable identity")
            if row_id in row_ids:
                raise AdapterRefusal("duplicate drawable identity")
            row_ids.add(row_id)
        by_id: dict[str, JsonObject] = {}
        children: dict[str | None, list[JsonObject]] = {None: []}
        for p in passes:
            if type(p) is not dict:
                raise AdapterRefusal("malformed pass")
            ident = _identity(p.get("id"), "pass identity")
            if ident in by_id:
                raise AdapterRefusal("duplicate pass identity")
            first, end = p.get("first"), p.get("end")
            if type(first) is not int or type(end) is not int or not 0 <= first < end <= len(rows):
                raise AdapterRefusal("invalid pass interval")
            by_id[ident] = p
            children[ident] = []
        for p in passes:
            parent = p.get("parent_id")
            if parent is not None and type(parent) is not str:
                raise AdapterRefusal("malformed pass parent")
            if parent not in children:
                raise AdapterRefusal("missing pass parent")
            children[parent].append(p)
        opened: list[str] = []

        def provenance(
            item_id: object, path: object, scene_id: str = scene_id, frame_index: int = frame_index
        ) -> Provenance:
            return Provenance(
                build_id, scene_id, frame_index, _identity(item_id, "item identity"), _path(path)
            )

        def drawable(
            row: JsonObject,
            clip: _Clip,
            source_constant_rgb: Collection[str] = source_constant_rgb,
            source_alpha_rows: Mapping[str, _AlphaBinding] = source_alpha_rows,
        ) -> Rectangle | AlphaPaint:
            if type(row) is not dict:
                raise AdapterRefusal("malformed drawable")
            fields = {
                "id",
                "kind",
                "map",
                "source_space",
                "destination_space",
                "width",
                "height",
                "opacity",
                "source_path",
                "color",
            }
            alpha = source_alpha_rows.get(row["id"])
            if alpha is not None:
                if (
                    row.get("kind") != "image"
                    or set(row) != fields | {"asset"}
                    or row["asset"]
                    != {
                        "source_ref": f"sha256:{alpha.png_sha256}",
                        "capture_sha256": alpha.png_sha256,
                        "pixel_width": alpha.width,
                        "pixel_height": alpha.height,
                    }
                ):
                    raise AdapterRefusal("registered coverage drawable differs from preparation")
                x, y, right, bottom = grid.edges(_mapped_edges(row, "registered coverage"))
                if (right - x, bottom - y) != (Fraction(alpha.width), Fraction(alpha.height)):
                    raise AdapterRefusal(
                        "registered coverage device extent differs from coverage density"
                    )
                if x.denominator != 1 or y.denominator != 1:
                    raise AdapterRefusal("registered coverage device origin must be integral")
                left, top, canvas_right, canvas_bottom = fitted_canvas
                if not (left <= x < right <= canvas_right and top <= y < bottom <= canvas_bottom):
                    raise AdapterRefusal("registered coverage must fit inside the backing canvas")
                return AlphaPaint(
                    provenance(row["id"], row["source_path"]),
                    alpha.sha256,
                    (int(x), int(y), alpha.width, alpha.height),
                    _rgba(row, source_constant_rgb, "registered coverage"),
                    _byte(row["opacity"], "drawable opacity"),
                )
            if set(row) - fields:
                raise AdapterRefusal("unsupported drawable fields")
            if row.get("kind") != "rect":
                raise AdapterRefusal(f"unsupported drawable kind {row.get('kind')!r}")
            edges = _mapped_edges(row, "rectangle")
            logical = (_edge(edges[0]), _edge(edges[1]), _edge(edges[2]), _edge(edges[3]))
            fitted = grid.edges(edges)
            left, top, right, bottom = grid.edges(clip)
            target_left, target_top = max(left, fitted[0]), max(top, fitted[1])
            target_right, target_bottom = min(right, fitted[2]), min(bottom, fitted[3])
            if target_left >= target_right or target_top >= target_bottom:
                raise AdapterRefusal("rectangle destination is empty or exceeds producer limit")
            crosses = (
                fitted[0] < fitted_canvas[0],
                fitted[1] < fitted_canvas[1],
                fitted[2] > fitted_canvas[2],
                fitted[3] > fitted_canvas[3],
            )
            if any(
                cross and edge.denominator != 1
                for cross, edge in zip(crosses, fitted_canvas, strict=True)
            ):
                raise AdapterRefusal("rectangle crosses a fractional backing canvas edge")
            x0, y0 = math.floor(target_left), math.floor(target_top)
            x1, y1 = math.ceil(target_right), math.ceil(target_bottom)
            if x0 >= x1 or y0 >= y1 or (x1 - x0) * (y1 - y0) > 4096:
                raise AdapterRefusal("rectangle destination is empty or exceeds producer limit")
            return Rectangle(
                provenance(row.get("id"), row.get("source_path")),
                logical,
                (x0, y0, x1 - x0, y1 - y0),
                _rgba(row, source_constant_rgb, "rectangle"),
                _byte(row.get("opacity"), "drawable opacity"),
            )

        def scope(
            parent: str | None,
            start: int,
            end: int,
            clip: _Clip,
            depth: int,
            children: Mapping[str | None, list[JsonObject]] = children,
            opened: list[str] = opened,
            rows: Sequence[JsonObject] = rows,
        ) -> tuple[Rectangle | AlphaPaint | Group, ...]:
            if depth > MAX_DEPTH:
                raise AdapterRefusal("pass depth limit exceeded")
            out: list[Rectangle | AlphaPaint | Group] = []
            cursor = start
            for p in children[parent]:
                first, last = p["first"], p["end"]
                if first < cursor or last > end or p["id"] in opened:
                    raise AdapterRefusal("passes must be nested and noninterleaving")
                out.extend(drawable(rows[i], clip) for i in range(cursor, first))
                opened.append(p["id"])
                clipped = _clip(p.get("bounds"), clip)
                fitted_clip = grid.edges(clipped)
                if any(v.denominator != 1 for v in fitted_clip):
                    raise AdapterRefusal("isolation pass clip has fractional backing edges")
                group = Group(
                    provenance(p["id"], p.get("source_path")),
                    (first, last),
                    (
                        int(fitted_clip[0]),
                        int(fitted_clip[1]),
                        int(fitted_clip[2]),
                        int(fitted_clip[3]),
                    ),
                    _byte(p.get("opacity"), "pass opacity"),
                    scope(p["id"], first, last, clipped, depth + 1),
                )
                out.append(group)
                cursor = last
            out.extend(drawable(rows[i], clip) for i in range(cursor, end))
            return tuple(out)

        layers = scope(None, 0, len(rows), canvas, 0)
        if opened != [p["id"] for p in passes]:
            raise AdapterRefusal("passes must be connected canonical preorder")
        exact = frame.get("exact_time")
        if (
            type(exact) is not dict
            or set(exact) != {"numerator", "denominator"}
            or any(type(exact[k]) is not str for k in exact)
        ):
            raise AdapterRefusal("sampled exact time required")
        try:
            instant = Fraction(int(exact["numerator"]), int(exact["denominator"]))
        except (ValueError, ZeroDivisionError) as error:
            raise AdapterRefusal("malformed exact time") from error
        side = frame.get("side")
        if side not in (None, "left", "right"):
            raise AdapterRefusal("malformed frame side")
        time = (
            ("numerator", str(instant.numerator)),
            ("denominator", str(instant.denominator)),
            ("side", side),
        )
        result.append(
            Frame(Provenance(build_id, scene_id, frame_index, scene_id, ()), time, layers)
        )
    return Request(build_id, BACKEND, EXPERIMENTAL_PROFILE, grid, tuple(result))


def descriptor_wire(request: Request) -> JsonObject:
    """Return a deterministic experimental JSON-compatible wire with no ABI guarantee."""

    def identity(provenance: Provenance) -> str:
        # The digest is a collision-resistant caller label. Source identity needs separate checks.
        payload = json.dumps(
            asdict(provenance), ensure_ascii=True, sort_keys=True, separators=(",", ":")
        )
        return "sampled-v1:" + hashlib.sha256(payload.encode("ascii")).hexdigest()

    def layer(item: Rectangle | AlphaPaint | Group) -> JsonObject:
        if isinstance(item, Rectangle):
            return {
                "kind": "rectangle",
                "provenance": asdict(item.provenance),
                "source_identity": identity(item.provenance),
                "logical_edges_f64_bits": [struct.pack(">d", v).hex() for v in item.logical_edges],
                "destination": list(item.destination),
                "rgba": list(item.rgba),
                "opacity": item.opacity,
            }
        if isinstance(item, AlphaPaint):
            return {
                "kind": "alpha",
                "provenance": asdict(item.provenance),
                "source_identity": f"alpha8:{item.sha256}",
                "destination": list(item.destination),
                "paint": list(item.paint),
                "opacity": item.opacity,
                "translation": list(item.destination[:2]),
            }
        x0, y0, x1, y1 = item.clip
        return {
            "kind": "group",
            "provenance": asdict(item.provenance),
            "interval": list(item.interval),
            "clip": [x0, y0, max(0, x1 - x0), max(0, y1 - y0)],
            "opacity": item.opacity,
            "children": [layer(child) for child in item.children],
        }

    wire = {
        "build_id": request.build_id,
        "backend": request.backend,
        "profile": request.profile,
        "logical_size": list(request.logical_size),
        "backing_size": list(request.backing_size),
        "grid": request.grid.wire(),
        "frames": [
            {
                "provenance": asdict(frame.provenance),
                "time": dict(frame.time),
                "layers": [layer(item) for item in frame.layers],
            }
            for frame in request.frames
        ],
    }
    payload = json.dumps(wire, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    wire["request_identity"] = (
        "sampled-request-v1:" + hashlib.sha256(payload.encode("ascii")).hexdigest()
    )
    return wire
