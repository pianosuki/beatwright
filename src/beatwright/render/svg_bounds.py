"""Bound SVG layer extents without sampling the native evaluator.

Unknown and empty rows are distinct. Use the backend's full 5W by 5H clamp for an unknown row. A
nested layer changes the coordinate origin, so keep these extent bounds separate from the
world-space viewport.
"""

from __future__ import annotations

import json
import math
import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Self, cast

from beatwright.model import JsonObject

if TYPE_CHECKING:
    from beatwright.render.scene import AffineDrawable, Rect, ValidatedDrawScene

type _AffineIntervals = tuple[_I, _I, _I, _I, _I, _I]
type _IntervalValue = _I | tuple[_I, _I] | _AffineIntervals
type _GraphCache = dict[str, tuple[list[JsonObject], dict[str, int], dict[int, _IntervalValue]]]
type _Drawable = AffineDrawable | Rect | JsonObject

BBox = tuple[float, float, float, float]
_KEYS = ("a", "b", "c", "d", "tx", "ty")
type _ImageBounds = Callable[
    [tuple[float, ...], tuple[float, ...], tuple[int, ...], int], BBox | None
]

# The verified provider binds this once on load. Source-only inspection can
# run the same proof before a native engine has been selected.
_native_image_bounds: _ImageBounds | None = None


@dataclass(frozen=True, slots=True)
class RowBounds:
    """Estimated bounds for a drawable and its individual glyphs, when known."""

    overall: BBox | None
    glyphs: tuple[BBox | None, ...] = ()


@dataclass(frozen=True, slots=True)
class _I:
    lo: float
    hi: float

    @classmethod
    def of(cls: type[Self], value: float) -> Self:
        value = float(value)
        if not math.isfinite(value):
            raise ValueError("Nonfinite bound")
        return cls(value, value)

    def __add__(self: Self, other: _I | float) -> _I:
        other = _i(other)
        return _out(self.lo + other.lo, self.hi + other.hi)

    __radd__ = __add__

    def __neg__(self: Self) -> _I:
        return _I(-self.hi, -self.lo)

    def __sub__(self: Self, other: _I | float) -> _I:
        return self + -_i(other)

    def __mul__(self: Self, other: _I | float) -> _I:
        other = _i(other)
        values = [a * b for a in (self.lo, self.hi) for b in (other.lo, other.hi)]
        return _out(min(values), max(values))

    __rmul__ = __mul__


def _i(value: _I | float) -> _I:
    return value if isinstance(value, _I) else _I.of(value)


def _out(lo: float, hi: float) -> _I:
    if not math.isfinite(lo) or not math.isfinite(hi):
        raise ValueError("Overflowed bound")
    return _I(math.nextafter(lo, -math.inf), math.nextafter(hi, math.inf))


def _f32(value: float) -> float:
    return cast("float", struct.unpack(">f", struct.pack(">f", value))[0])


def _q(value: _I | float) -> _I:
    """Enclose decimal parsing and IEEE binary32 rounding monotonically."""
    value = _i(value)
    lo, hi = _f32(value.lo), _f32(value.hi)
    if not math.isfinite(lo) or not math.isfinite(hi):
        raise ValueError("Binary32 overflow")
    return _I(lo, hi)


def _compose(p: _AffineIntervals, c: _AffineIntervals) -> _AffineIntervals:
    a, b, k, d, x, y = p
    e, f, g, h, u, v = c
    return (
        a * e + k * f,
        b * e + d * f,
        a * g + k * h,
        b * g + d * h,
        a * u + k * v + x,
        b * u + d * v + y,
    )


def _identity(x: _I | float = 0, y: _I | float = 0) -> _AffineIntervals:
    a, b, c, d, tx, ty = map(_i, (1, 0, 0, 1, x, y))
    return (a, b, c, d, tx, ty)


def _pair(value: object) -> tuple[_I, _I]:
    """Return the two components an admitted vec2 node carries."""
    if not isinstance(value, tuple) or len(value) != 2:
        raise ValueError("Affine component requires two intervals")
    return cast("_I", value[0]), cast("_I", value[1])


def _six(value: object) -> _AffineIntervals:
    """Return the six coefficients an admitted map node carries."""
    if not isinstance(value, tuple) or len(value) != 6:
        raise ValueError("Affine map requires six intervals")
    a, b, c, d, tx, ty = value
    return (
        cast("_I", a),
        cast("_I", b),
        cast("_I", c),
        cast("_I", d),
        cast("_I", tx),
        cast("_I", ty),
    )


def _scalar(value: object) -> _I:
    """Return the single interval an admitted scalar node carries."""
    if not isinstance(value, _I):
        raise ValueError("Scalar node requires one interval")
    return value


# Interval adaptations of libm 0.2.16 k_sin.rs and k_cos.rs, originally
# FreeBSD /usr/src/lib/msun/src/k_sin.c and k_cos.c:
# ====================================================
# Copyright (C) 1993 by Sun Microsystems, Inc. All rights reserved.
#
# Developed at SunSoft, a Sun Microsystems, Inc. business.
# Permission to use, copy, modify, and distribute this
# software is freely granted, provided that this notice
# is preserved.
# ====================================================
def _kernel_trig(x: _I, y: _I, *, reduced: bool) -> tuple[_I, _I]:
    """Outward execution of pinned libm k_sin/k_cos, including tail y."""
    z = x * x
    w = z * z
    r = (
        8.33333333332248946124e-03
        + z * (-1.98412698298579493134e-04 + z * 2.75573137070700676789e-06)
        + z * w * (-2.50507602534068634195e-08 + z * 1.58969099521155010221e-10)
    )
    v = z * x
    s1 = -1.66666666666666324348e-01
    sine = x - ((z * (0.5 * y - v * r) - y) - v * s1) if reduced else x + v * (s1 + z * r)
    r = z * (
        4.16666666666666019037e-02
        + z * (-1.38888888888741095749e-03 + z * 2.48015872894767294178e-05)
    ) + w * w * (
        -2.75573143513906633035e-07
        + z * (2.08757232129817482790e-09 + z * -1.13596475577881948265e-11)
    )
    hz = 0.5 * z
    w = _i(1) - hz
    cosine = w + (((_i(1) - w) - hz) + (z * r - x * y))
    return sine, cosine


# Interval adaptations of libm 0.2.16 sin.rs, cos.rs and rem_pio2.rs,
# originally FreeBSD /usr/src/lib/msun/src/s_sin.c, s_cos.c and e_rem_pio2.c:
# ====================================================
# Copyright (C) 1993 by Sun Microsystems, Inc. All rights reserved.
#
# Developed at SunPro, a Sun Microsystems, Inc. business.
# Permission to use, copy, modify, and distribute this
# software is freely granted, provided that this notice
# is preserved.
# ====================================================
# Optimized by Bruce D. Evans.
def _trig(angle: _I) -> tuple[_I, _I]:
    """Run libm 0.2.16's bounded binary64 reduction and kernels.

    runtime.rs uses pinned libm and leaves host Python trigonometric functions unused. Constants
    and order match src/math/{sin,cos,rem_pio2,k_sin,k_cos}.rs. Restrict literals to |angle|<=8
    to rule out the large-argument reducer and integer overflow. For medium reduction, take the
    union of all three refinement paths to cover the cancellation-sensitive exponent tests
    without estimating them.
    """
    if angle.lo != angle.hi or abs(angle.lo) > 8:
        raise ValueError("Unqualified trigonometric argument")
    value = angle.lo
    ix = (struct.unpack(">Q", struct.pack(">d", value))[0] >> 32) & 0x7FFFFFFF
    if ix <= 0x3FE921FB:
        sine, cosine = _kernel_trig(angle, _i(0), reduced=False)
        return (angle if ix < 0x3E500000 else sine, _i(1) if ix < 0x3E46A09E else cosine)
    sign = -1 if value < 0 else 1
    medium = False
    if ix <= 0x400F6A7A:
        if (ix & 0xFFFFF) == 0x921FB:
            medium = True
        else:
            n = sign * (1 if ix <= 0x4002D97C else 2)
    elif ix <= 0x401C463B:
        if (ix <= 0x4015FDBC and ix == 0x4012D97C) or (ix > 0x4015FDBC and ix == 0x401921FB):
            medium = True
        else:
            n = sign * (3 if ix <= 0x4015FDBC else 4)
    else:
        medium = True
    if medium:
        # Exactly the pinned binary64 to-integer expression (not Python round).
        # At |value|<=8 the finite result is an exactly representable integer.
        tmp = value * 6.36619772367581382433e-01 + 6755399441055744.0
        n = int(tmp - 6755399441055744.0)
    fn = _i(n)
    r = angle - fn * 1.57079632673412561417e00
    w = fn * 6.07710050650619224932e-11
    pairs = [(r - w, (r - (r - w)) - w)]
    if medium:
        for main, tail in (
            (6.07710050630396597660e-11, 2.02226624879595063154e-21),
            (2.02226624871116645580e-21, 8.47842766036889956997e-32),
        ):
            t = r
            w = fn * main
            r = t - w
            w = fn * tail - ((t - r) - w)
            y0 = r - w
            pairs.append((y0, (r - y0) - w))
    x = _I(min(p[0].lo for p in pairs), max(p[0].hi for p in pairs))
    y = _I(min(p[1].lo for p in pairs), max(p[1].hi for p in pairs))
    sine, cosine = _kernel_trig(x, y, reduced=True)
    return ((sine, cosine), (cosine, -sine), (-sine, -cosine), (-cosine, sine))[n & 3]


def _bits(value: str) -> _I:
    return _i(cast("float", struct.unpack(">d", bytes.fromhex(value))[0]))


def _structural_map(
    scene: ValidatedDrawScene, row: AffineDrawable | Rect, *, _cache: _GraphCache | None = None
) -> _AffineIntervals:
    # The caller owns this cache for one bounded admission call. Plans are immutable validated
    # strings, and the cache holds nothing globally or across calls.
    graphs = {} if _cache is None else _cache
    prepared = graphs.get(scene.plan)
    if prepared is None:
        slots = json.loads(scene.plan)["instructions"]
        by_id = {node["id"]: n for n, node in enumerate(slots)}
        prepared = (slots, by_id, {})
        graphs[scene.plan] = prepared
    slots, by_id, cache = prepared
    # Keep cycle detection local to this row and cache only successfully evaluated nodes.
    visiting: set[int] = set()

    def evaluate(index: int) -> _IntervalValue:
        if index in cache:
            return cache[index]
        if index in visiting or len(visiting) > 64:
            raise ValueError("Unqualified affine graph")
        visiting.add(index)
        node = slots[index]
        op = node["op"]
        args = {arg["address"]: arg["slot"] for arg in node.get("operands", ())}

        def get(key: str) -> _IntervalValue:
            return evaluate(args[key])

        if op == "constant_v1":
            value = node["constant"]
            kind = value["type"]
            fields = {
                "scalar": ("bits",),
                "vec2": ("x", "y"),
                "angle": ("radians",),
                "point": ("x", "y"),
                "map": _KEYS,
            }[kind]
            bits = tuple(_bits(value[k]) for k in fields)
            result: _IntervalValue
            if len(bits) == 1:
                result = bits[0]
            elif len(bits) == 2:
                result = _pair(bits)
            else:
                result = _six(bits)
        elif op == "pack_vec2_v1":
            result = _pair((get("x"), get("y")))
        elif op == "spatial_v1" or op == "radians_v1":
            result = get("value")
        elif op == "affine_coefficients_v1":
            result = _six(tuple(get(k) for k in _KEYS))
        elif op == "affine_compose_v1":
            result = _compose(_six(get("parent")), _six(get("child")))
        elif op == "affine_components_v1":
            px, py = _pair(get("position"))
            ox, oy = _pair(get("pivot"))
            hx, hy = _pair(get("shear"))
            sx, sy = _pair(get("scale"))
            sine, cosine = _trig(_scalar(get("angle")))
            composed = _identity(px, py)
            for child in (
                _identity(ox, oy),
                (cosine, sine, -sine, cosine, _i(0), _i(0)),
                _six((_i(1), hy, hx, _i(1) + hy * hx, _i(0), _i(0))),
                _six((sx, _i(0), _i(0), sy, _i(0), _i(0))),
                _identity(-ox, -oy),
            ):
                composed = _compose(composed, child)
            result = composed
        else:
            raise ValueError("Unqualified affine graph")
        visiting.remove(index)
        cache[index] = result
        return result

    if hasattr(row, "map_ref"):
        return _six(evaluate(by_id[row.map_ref.id]))
    x, y = _pair(evaluate(by_id[row.center_ref.id]))
    return _identity(x, y)


def _get(row: _Drawable, key: str) -> Any:  # noqa: ANN401 - drawable fields are heterogeneous
    if key == "kind":
        return row.get(key, "rect") if isinstance(row, dict) else getattr(row, key, "rect")
    return row[key] if isinstance(row, dict) else getattr(row, key)


def _local_boxes(row: _Drawable) -> tuple[tuple[BBox, ...], float | tuple[float, float]]:
    kind = _get(row, "kind")
    if kind == "text":
        from beatwright.model.text_runs import TextRun

        run = _get(row, "text_run")
        if isinstance(run, dict):
            run = TextRun.from_dict(run)
        boxes = tuple(
            (
                g.left,
                g.top,
                g.left + run.masks[g.mask_index].pixel_width,
                g.top + run.masks[g.mask_index].pixel_height,
            )
            for g in run.contributions
        )
        if not boxes:
            return ((0, 0, 1, 1),), run.font_size / run.pixel_em
        return boxes, run.font_size / run.pixel_em
    if kind not in ("image", "rect"):
        raise ValueError("Unknown geometry")
    w, h = _get(row, "width"), _get(row, "height")
    if w < 0 or h < 0:
        raise ValueError("Negative geometry")
    if kind == "image":
        asset = _get(row, "asset")
        pw, ph = _get(asset, "pixel_width"), _get(asset, "pixel_height")
        return ((-pw / 2, -ph / 2, pw / 2, ph / 2),), (w / pw, h / ph)
    return ((-w / 2, -h / 2, w / 2, h / 2),), 1.0


def _bounds(
    row: _Drawable,
    matrix: _AffineIntervals,
    *,
    canvas_width: int,
    canvas_height: int,
    output_width: int,
    output_height: int,
    depth: int,
) -> RowBounds:
    if type(depth) is not int or not 0 <= depth <= 64:
        raise ValueError("Unqualified layer depth")
    sizes = (canvas_width, canvas_height, output_width, output_height)
    if any(type(v) is not int or not 0 < v <= 16384 for v in sizes):
        raise ValueError("Unqualified output fit")
    boxes, scale = _local_boxes(row)
    sx, sy = scale if isinstance(scale, tuple) else (scale, scale)
    # usvg keeps a default local 1x1 group when its only shape disappears. A small positive
    # authored size can round to zero in SVG binary32. The mapped nominal box may then miss a
    # much larger mapped default box.
    for left, top, right, bottom in boxes:
        for low, high in ((left, right), (top, bottom)):
            start, extent = _q(low), _q(_i(high) - _i(low))
            end = _q(start + extent)
            if extent.lo <= 0 or end.lo <= start.hi:
                raise ValueError("SVG geometry may collapse to a default group")
    if _q(sx).lo <= 0 <= _q(sx).hi or _q(sy).lo <= 0 <= _q(sy).hi:
        raise ValueError("SVG scale may collapse to a default group")
    # These are the exact binary64 numbers serialized by the SVG adapter.
    fit = min(output_width / canvas_width, output_height / canvas_height)
    dx, dy = (output_width - canvas_width * fit) / 2, (output_height - canvas_height * fit) / 2
    m = _six(tuple(_q(v) for v in matrix))
    determinant = m[0] * m[3] - m[1] * m[2]
    if determinant.lo <= 0 <= determinant.hi:
        raise ValueError("SVG map may collapse to a default group")
    m = _compose(m, _six(tuple(map(_q, (sx, 0, 0, sy, 0, 0)))))
    m = _six(tuple(_q(v) for v in m))

    def minimum_abs(interval: _I) -> float:
        return 0.0 if interval.lo <= 0 <= interval.hi else min(abs(interval.lo), abs(interval.hi))

    # usvg's has_valid_transform drops elements whose row norm is within
    # f32::EPSILON of zero (tiny-skia-path Transform::is_valid). Reserve a
    # factor two around that threshold for transform-list parsing differences.
    # A dropped child can leave a parent default unit box, so it is unknown.
    if any(max(minimum_abs(m[i]), minimum_abs(m[i + 2])) <= 2**-22 for i in (0, 1)):
        raise ValueError("SVG transform may be dropped as nearly zero")
    local_magnitude = max(1.0, *(abs(v) for box in boxes for v in box))
    logical_magnitude = max(
        local_magnitude * max(1.0, *(abs(v) for part in m[:4] for v in (part.lo, part.hi))),
        *(abs(v) for part in m[4:] for v in (part.lo, part.hi)),
    )
    if not math.isfinite(logical_magnitude) or logical_magnitude > 2**100:
        raise ValueError("Unqualified intermediate logical range")
    # Parent groups get a default unit rectangle if a transformed child box
    # collapses. Prove positive logical spans before fitting, with the same
    # arithmetic reserve used below, or let the caller use the full clamp.
    a0, b0, c0, d0, tx0, ty0 = m
    for box in boxes:
        xs, ys = (box[0], box[2]), (box[1], box[3])
        xx = [_q(_q(_q(a0 * x) + _q(c0 * y)) + tx0) for x in xs for y in ys]
        yy = [_q(_q(_q(b0 * x) + _q(d0 * y)) + ty0) for x in xs for y in ys]
        logical_box = (
            min(v.lo for v in xx),
            min(v.lo for v in yy),
            max(v.hi for v in xx),
            max(v.hi for v in yy),
        )
        guarded_box = _rounding_guard(
            logical_box, m, box, canvas_width, canvas_height, 0, origin_shifts=False
        )
        error = max(
            logical_box[0] - guarded_box[0],
            logical_box[1] - guarded_box[1],
            guarded_box[2] - logical_box[2],
            guarded_box[3] - logical_box[3],
        )
        if any(
            max(v.lo for v in points) - min(v.hi for v in points) <= 2 * error
            for points in (xx, yy)
        ):
            raise ValueError("SVG transformed geometry may collapse to a default group")
    m = _six(tuple(_q(v) for v in _compose(_six(tuple(map(_q, (fit, 0, 0, fit, dx, dy)))), m)))
    a, b, c, d, tx, ty = m
    # Zero sampled paints can remove every glyph while retaining the text
    # opacity group's default local unit box, even for a nonempty run.
    union_boxes = (*boxes, (0, 0, 1, 1)) if _get(row, "kind") == "text" else boxes
    union = (
        min(v[0] for v in union_boxes),
        min(v[1] for v in union_boxes),
        max(v[2] for v in union_boxes),
        max(v[3] for v in union_boxes),
    )

    def transform(box: BBox) -> BBox:
        # Reconstruct right/bottom as SVG rect x+width, including f32 conversion.
        left, top, right, bottom = map(_i, box)
        xs = (_q(left), _q(_q(left) + _q(right - left)))
        ys = (_q(top), _q(_q(top) + _q(bottom - top)))
        xx = [_q(_q(_q(a * x) + _q(c * y)) + tx) for x in xs for y in ys]
        yy = [_q(_q(_q(b * x) + _q(d * y)) + ty) for x in xs for y in ys]
        result = (
            min(v.lo for v in xx),
            min(v.lo for v in yy),
            max(v.hi for v in xx),
            max(v.hi for v in yy),
        )
        return result

    # _rounding_guard bounds error from the renderer's arithmetic operations.
    def guarded(box: BBox) -> BBox:
        return _rounding_guard(transform(box), m, union, output_width, output_height, depth)

    overall = guarded(union)
    glyphs: tuple[BBox, ...] = ()
    if _get(row, "kind") == "text":
        run = _get(row, "text_run")
        contributions = run["contributions"] if isinstance(run, dict) else run.contributions
        glyphs = tuple(guarded(box) for box in boxes) if contributions else ()
    return RowBounds(overall, glyphs)


def _rounding_guard(
    box: BBox,
    matrix: _AffineIntervals,
    local: BBox,
    width: int,
    height: int,
    depth: int,
    *,
    origin_shifts: bool = True,
) -> BBox:
    """Reserve binary32 arithmetic for group bbox reconstruction and shifts.

    tiny-skia-path 0.12.0 rect.rs NonZeroRect::to_rect reconstructs far edges via RN32(left +
    RN32(right-left)). transform.rs maps four corners with two products and two additions. A
    group edge has at most eight rounding operations (two reconstructions plus mapping). Reserve
    twice that per ancestor and 64 for use/image normalization, masks and outer SVG groups.

    resvg 0.48.1 render.rs shifts into parent surfaces. Each axis shift has magnitude
    <=6*output_dimension (RN32(x-RN32(x-i)), |i|<=3*dimension). The shifts are common
    translations and cancel from exact edge differences. The same operation reserve covers their
    rounding.
    """
    # The per-edge route totals <=44 operations, rounded up to 64. It includes local rect
    # reconstruction <=4, intrinsic use translation/reconstruction <=4, transform-list
    # parse/concat <=8, local bbox mapping <=8, viewport layout/division <=8, fitted concat/map
    # <=8 and final reconstruction/width <=4. Each ancestor totals <=9 operations, rounded up to
    # 16, from reconstruction <=2, corner map <=4, shift concat <=2 and width <=1. The absolute
    # product in M below amplifies local errors and includes the row coefficient, normalization
    # scale and fit. Transforms after the flat row map are diagonal scales and translations.
    n = 64 + 16 * depth
    local_max = max(1.0, *(abs(v) for v in local))
    coefficient = max(1.0, *(abs(v) for p in matrix[:4] for v in (p.lo, p.hi)))
    magnitude = max(
        1.0,
        *(abs(v) for v in box),
        4 * local_max * coefficient,
        *(abs(v) for p in matrix[4:] for v in (p.lo, p.hi)),
    )
    # usvg's logical bbox phase has no renderer-local origin shifts.
    if origin_shifts:
        magnitude += 6 * (depth + 1) * max(width, height)
    # M leaves a factor of four for sums, reconstructed widths and reserved rounding errors.
    # Since n<2**11, n ulps consume <1/1024 of M.
    magnitude *= 4
    if not math.isfinite(magnitude) or magnitude > 2**100:
        raise ValueError("Unqualified numeric range")
    exponent = math.frexp(magnitude)[1]
    ulp = math.ldexp(1.0, max(-149, exponent - 24))
    guard = n * ulp
    return (
        math.nextafter(box[0] - guard, -math.inf),
        math.nextafter(box[1] - guard, -math.inf),
        math.nextafter(box[2] + guard, math.inf),
        math.nextafter(box[3] + guard, math.inf),
    )


def sampled_row_bounds(
    row: JsonObject,
    *,
    canvas_width: int,
    canvas_height: int,
    output_width: int,
    output_height: int,
    depth: int = 16,
) -> RowBounds:
    """Bound one framed row, or return None for unknown/unsafe geometry."""
    try:
        if _native_image_bounds is not None and row.get("kind") == "image" and "map" in row:
            sizes = (canvas_width, canvas_height, output_width, output_height)
            if type(depth) is not int or any(type(size) is not int for size in sizes):
                return RowBounds(None)
            asset = row["asset"]
            pw, ph = asset["pixel_width"], asset["pixel_height"]
            if type(pw) is int and type(ph) is int and 0 < pw <= 2**31 and 0 < ph <= 2**31:
                return RowBounds(
                    _native_image_bounds(
                        tuple(row["map"][key] for key in _KEYS),
                        (row["width"], row["height"], pw, ph),
                        sizes,
                        depth,
                    )
                )
        matrix = (
            _six(tuple(_i(row["map"][k]) for k in _KEYS))
            if "map" in row
            else _identity(row["center_x"], row["center_y"])
        )
        return _bounds(
            row,
            matrix,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            output_width=output_width,
            output_height=output_height,
            depth=depth,
        )
    except ValueError, TypeError, KeyError, AttributeError, OverflowError, struct.error:
        return _unknown(row)


def structural_row_bounds(
    scene: ValidatedDrawScene,
    row: AffineDrawable | Rect,
    *,
    canvas_width: int,
    canvas_height: int,
    output_width: int,
    output_height: int,
    depth: int = 16,
    _cache: _GraphCache | None = None,
) -> RowBounds:
    """Bound a validated constant affine graph before any native query."""
    try:
        return _bounds(
            row,
            _structural_map(scene, row, _cache=_cache),
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            output_width=output_width,
            output_height=output_height,
            depth=depth,
        )
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OverflowError,
        struct.error,
    ):
        return _unknown(row)


def _unknown(row: _Drawable) -> RowBounds:
    try:
        if _get(row, "kind") == "text":
            run = _get(row, "text_run")
            contributions = run["contributions"] if isinstance(run, dict) else run.contributions
            return RowBounds(None, tuple(None for _ in contributions))
    except KeyError, AttributeError, TypeError:
        pass
    return RowBounds(None)


def default_group_bounds(
    *, canvas_width: int, canvas_height: int, output_width: int, output_height: int, depth: int = 16
) -> BBox:
    """Bound usvg's guaranteed local unit box, bypassing authored-shape tests."""
    fit = min(output_width / canvas_width, output_height / canvas_height)
    dx, dy = (output_width - canvas_width * fit) / 2, (output_height - canvas_height * fit) / 2
    matrix = _six(tuple(map(_q, (fit, 0, 0, fit, dx, dy))))
    box = (dx, dy, dx + fit, dy + fit)
    return _rounding_guard(box, matrix, (0, 0, 1, 1), output_width, output_height, depth)
