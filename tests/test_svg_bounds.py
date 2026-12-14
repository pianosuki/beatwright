"""Arithmetic enclosures for sampled and pre-native SVG resource admission."""

from __future__ import annotations

import json
import math
import random
import struct
from types import SimpleNamespace

from beatwright.model import JsonObject
from beatwright.render.svg_bounds import _i, _trig, sampled_row_bounds, structural_row_bounds

SIZES = {"canvas_width": 960, "canvas_height": 540, "output_width": 960, "output_height": 540}


def _row(**changes: object) -> JsonObject:
    return {
        "kind": "rect",
        "width": 61.0,
        "height": 19.0,
        "map": {"a": 1.0, "b": 0.0, "c": 0.0, "d": 1.0, "tx": 320.0, "ty": 180.0},
        **changes,
    }


def _contains(box: tuple[float, ...], x: float, y: float) -> None:
    assert box is not None
    assert box[0] <= x <= box[2]
    assert box[1] <= y <= box[3]


def _bits(value: float) -> str:
    return struct.pack(">d", float(value)).hex()


def _scene(angle: float = 0.2, shear: tuple[float, float] = (0.2, -0.1)) -> SimpleNamespace:
    values = [
        ("position", "vec2", ("x", "y"), (320, 180)),
        ("pivot", "vec2", ("x", "y"), (3, -2)),
        ("angle", "angle", ("radians",), (angle,)),
        ("shear", "vec2", ("x", "y"), shear),
        ("scale", "vec2", ("x", "y"), (1.3, 0.7)),
    ]
    nodes = [
        {
            "id": name,
            "op": "constant_v1",
            "constant": {
                "type": kind,
                **{k: _bits(v) for k, v in zip(keys, coordinates, strict=True)},
            },
        }
        for name, kind, keys, coordinates in values
    ]
    nodes.append(
        {
            "id": "map",
            "op": "affine_components_v1",
            "operands": [{"address": n[0], "slot": i} for i, n in enumerate(values)],
        }
    )
    return SimpleNamespace(plan=json.dumps({"instructions": nodes}))


def test_sampled_identity_contains_intrinsic_and_extreme_offstage_geometry() -> None:
    for tx in (0.0, 341.9, -1e8, 1e8):
        row = _row()
        row["map"]["tx"] = tx
        box = sampled_row_bounds(row, **SIZES).overall
        if abs(tx) == 1e8:
            assert box is None  # Logical far-edge collapse cannot be excluded.
            continue
        for x in (tx - 30.5, tx + 30.5):
            for y in (170.5, 189.5):
                _contains(box, x, y)


def test_unknown_matrix_and_nonfinite_do_not_guess() -> None:
    for value in (math.inf, math.nan, 1e200):
        row = _row()
        row["map"]["a"] = value
        assert sampled_row_bounds(row, **SIZES).overall is None
    scene = _scene()
    data = json.loads(scene.plan)
    data["instructions"][-1]["op"] = "affine_inverse_v1"
    scene.plan = json.dumps(data)
    row = SimpleNamespace(kind="rect", width=61, height=19, map_ref=SimpleNamespace(id="map"))
    assert structural_row_bounds(scene, row, **SIZES).overall is None


def test_structural_rotation_pivot_and_shear_contains_sampled_envelope() -> None:
    row = SimpleNamespace(kind="rect", width=61, height=19, map_ref=SimpleNamespace(id="map"))
    box = structural_row_bounds(_scene(), row, **SIZES).overall
    # Independently expand T(position)T(pivot)R(angle)HyHxS T(-pivot).
    for x in (-30.5, 30.5):
        for y in (-9.5, 9.5):
            u, v = (x - 3) * 1.3, (y + 2) * 0.7
            u, v = u + 0.2 * v, -0.1 * u + 0.98 * v
            u, v = math.cos(0.2) * u - math.sin(0.2) * v, math.sin(0.2) * u + math.cos(0.2) * v
            _contains(box, u + 323, v + 178)
    assert box[2] - box[0] < 100


def test_bounded_pinned_trig_intervals_and_large_argument_refusal() -> None:
    for index in range(-8000, 8001):
        angle = index / 1000
        sine, cosine = _trig(_i(angle))
        assert sine.lo <= math.sin(angle) <= sine.hi
        assert cosine.lo <= math.cos(angle) <= cosine.hi
    row = SimpleNamespace(kind="rect", width=61, height=19, map_ref=SimpleNamespace(id="map"))
    assert structural_row_bounds(_scene(angle=9), row, **SIZES).overall is None


def test_contain_fit_and_parent_shift_rounding_are_not_canvas_clips() -> None:
    row = _row()
    row["map"].update(a=10, c=3, tx=-2000)
    sizes = {**SIZES, "output_width": 1920, "output_height": 1080}
    shallow = sampled_row_bounds(row, **sizes, depth=0).overall
    deep = sampled_row_bounds(row, **sizes, depth=64).overall
    assert deep[0] <= shallow[0] < -3000
    assert deep[2] >= shallow[2]
    assert deep[2] - deep[0] < 2000


def test_seeded_affines_enclose_binary32_mapping_with_nested_origin_shifts() -> None:
    rng = random.Random(20261115)

    def f(value: float) -> float:
        return struct.unpack(">f", struct.pack(">f", value))[0]

    for _ in range(100):
        row = _row(width=rng.uniform(1, 400), height=rng.uniform(1, 200))
        row["map"] = {k: rng.uniform(-8, 8) for k in ("a", "b", "c", "d")}
        row["map"].update(tx=rng.uniform(-4000, 4000), ty=rng.uniform(-4000, 4000))
        box = sampled_row_bounds(row, **SIZES, depth=16).overall
        # The common origin shift cancels, leaving only f32 endpoint rounding.
        shift = f(rng.uniform(-16 * 6 * 960, 16 * 6 * 960))
        for x in (-row["width"] / 2, row["width"] / 2):
            for y in (-row["height"] / 2, row["height"] / 2):
                m = row["map"]
                u = f(f(f(f(m["a"]) * f(x)) + f(f(m["c"]) * f(y))) + f(f(m["tx"]) + shift)) - shift
                v = f(f(f(f(m["b"]) * f(x)) + f(f(m["d"]) * f(y))) + f(f(m["ty"]) + shift)) - shift
                _contains(box, u, v)


def test_text_unions_local_glyph_masks_before_transforming_overall_layer() -> None:
    run = SimpleNamespace(
        font_size=10,
        pixel_em=10,
        masks=(SimpleNamespace(pixel_width=2, pixel_height=2),),
        contributions=(
            SimpleNamespace(mask_index=0, left=0, top=0),
            SimpleNamespace(mask_index=0, left=20, top=20),
        ),
    )
    row = _row(kind="text", text_run=run)
    row["map"].update(a=1, b=1, c=-1, d=1, tx=0, ty=0)
    result = sampled_row_bounds(row, **SIZES, depth=0)
    # Individual transformed glyphs occupy x near zero. The enclosing local
    # rectangle has two other corners at x=+/-22 and must retain them.
    assert result.overall[0] <= -22
    assert result.overall[2] >= 22
    assert len(result.glyphs) == 2
    assert all(box[2] - box[0] < 6 for box in result.glyphs)
    row["map"]["a"] = math.inf
    unknown = sampled_row_bounds(row, **SIZES)
    assert unknown.overall is None
    assert unknown.glyphs == (None, None)


def test_constant_legacy_center_and_empty_text_have_support() -> None:
    node = {
        "id": "point",
        "op": "constant_v1",
        "constant": {"type": "point", "space": "canvas", "x": _bits(320), "y": _bits(180)},
    }
    scene = SimpleNamespace(plan=json.dumps({"instructions": [node]}))
    row = SimpleNamespace(width=61, height=19, center_ref=SimpleNamespace(id="point"))
    result = structural_row_bounds(scene, row, **SIZES)
    _contains(result.overall, 289.5, 170.5)
    run = SimpleNamespace(font_size=10, pixel_em=10, contributions=(), masks=())
    result = sampled_row_bounds(_row(kind="text", text_run=run), **SIZES)
    _contains(result.overall, 320, 180)


def test_structural_flat_coefficients_composed_with_parent_translation() -> None:
    nodes = []
    for key, value in zip(("a", "b", "c", "d", "tx", "ty"), (1, 0.5, -0.2, 1, 5, 9), strict=True):
        nodes.append(
            {"id": key, "op": "constant_v1", "constant": {"type": "scalar", "bits": _bits(value)}}
        )
    nodes.append(
        {
            "id": "child",
            "op": "affine_coefficients_v1",
            "operands": [
                {"address": key, "slot": index}
                for index, key in enumerate(("a", "b", "c", "d", "tx", "ty"))
            ],
        }
    )
    nodes.append(
        {
            "id": "parent",
            "op": "constant_v1",
            "constant": {
                "type": "map",
                **{
                    key: _bits(value)
                    for key, value in zip(
                        ("a", "b", "c", "d", "tx", "ty"), (1, 0, 0, 1, -300, 40), strict=True
                    )
                },
            },
        }
    )
    nodes.append(
        {
            "id": "world",
            "op": "affine_compose_v1",
            "operands": [{"address": "parent", "slot": 7}, {"address": "child", "slot": 6}],
        }
    )
    scene = SimpleNamespace(plan=json.dumps({"instructions": nodes}))
    row = SimpleNamespace(kind="rect", width=61, height=19, map_ref=SimpleNamespace(id="world"))
    result = structural_row_bounds(scene, row, **SIZES)
    for x in (-30.5, 30.5):
        for y in (-9.5, 9.5):
            _contains(result.overall, x - 0.2 * y - 295, 0.5 * x + y + 49)


def test_collapsed_geometry_uses_unknown_for_native_default_unit_group() -> None:
    # The pinned resvg rounds 1e-60 to zero in f32, leaving a local 1x1 group.
    # At scale 600 on a 64x64 stage, the allocation hits the 320x320 clamp.
    # The canvas clip adds a second allocation of 409600 bytes.
    sizes = dict.fromkeys(SIZES, 64)
    for extent in (0, 1e-60):
        row = _row(width=extent, height=extent)
        row["map"].update(a=600, d=600, tx=-180, ty=-180)
        assert sampled_row_bounds(row, **sizes).overall is None
    for matrix in (
        {"a": 0, "b": 0, "c": 0, "d": 600, "tx": -180, "ty": -180},
        {"a": 1, "b": 2, "c": 2, "d": 4, "tx": 0, "ty": 0},
    ):
        assert sampled_row_bounds(_row(map=matrix), **sizes).overall is None


def test_nearly_zero_native_transform_cannot_prove_tiny_parent_allocation() -> None:
    row = _row(width=1, height=1)
    row["map"].update(a=1e-30, d=1e-30, tx=0, ty=0)
    # usvg rejects a column norm <=f32::EPSILON, potentially leaving a
    # parent default unit box which the outer output fit can magnify.
    assert (
        sampled_row_bounds(
            row, canvas_width=1, canvas_height=1, output_width=16384, output_height=16384
        ).overall
        is None
    )


def test_pinned_reduction_cancellation_and_quadrant_boundaries() -> None:
    for center in (
        math.pi / 4,
        math.pi / 2,
        3 * math.pi / 4,
        math.pi,
        3 * math.pi / 2,
        2 * math.pi,
        7.068583470577,
    ):
        for angle in (math.nextafter(center, -math.inf), center, math.nextafter(center, math.inf)):
            for value in (angle, -angle):
                sine, cosine = _trig(_i(value))
                assert sine.lo <= math.sin(value) <= sine.hi
                assert cosine.lo <= math.cos(value) <= cosine.hi
    row = SimpleNamespace(kind="rect", width=61, height=19, map_ref=SimpleNamespace(id="map"))
    for angle in (math.pi / 2, math.pi, 2 * math.pi):
        bounds = structural_row_bounds(_scene(angle=angle), row, **SIZES).overall
        assert bounds is not None
        assert bounds[2] - bounds[0] < 120


def test_text_overall_includes_default_local_unit_when_paint_removes_all_glyphs() -> None:
    run = SimpleNamespace(
        font_size=10,
        pixel_em=10,
        masks=(SimpleNamespace(pixel_width=2, pixel_height=2),),
        contributions=(SimpleNamespace(mask_index=0, left=-500, top=0),),
    )
    row = _row(kind="text", text_run=run)
    row["map"].update(tx=500, ty=0)
    result = sampled_row_bounds(row, **SIZES)
    _contains(result.overall, 0, 0)  # Present glyph support.
    _contains(result.overall, 501, 1)  # Empty text opacity group's unit box.
    assert result.glyphs[0][2] < 20  # Glyph masks retain their own local boxes.


def test_legacy_spatial_center_reads_public_value_operand() -> None:
    nodes = [
        {"id": axis, "op": "constant_v1", "constant": {"type": "scalar", "bits": _bits(value)}}
        for axis, value in (("x", 320), ("y", 180))
    ]
    nodes.extend(
        [
            {
                "id": "pair",
                "op": "pack_vec2_v1",
                "operands": [{"address": "x", "slot": 0}, {"address": "y", "slot": 1}],
            },
            {"id": "point", "op": "spatial_v1", "operands": [{"address": "value", "slot": 2}]},
        ]
    )
    scene = SimpleNamespace(plan=json.dumps({"instructions": nodes}))
    row = SimpleNamespace(width=61, height=19, center_ref=SimpleNamespace(id="point"))
    _contains(structural_row_bounds(scene, row, **SIZES).overall, 289.5, 170.5)


def test_guaranteed_default_group_unit_and_small_rows_at_large_canvas_sizes() -> None:
    from beatwright.render.svg_bounds import default_group_bounds

    for width in (3840, 7680, 16384):
        sizes = {
            "canvas_width": width,
            "canvas_height": width // 2,
            "output_width": 960,
            "output_height": 540,
        }
        box = default_group_bounds(**sizes)
        assert box is not None
        assert box[2] - box[0] < 40
        row = _row(width=1, height=1)
        row["map"].update(tx=0, ty=0)
        assert sampled_row_bounds(row, **sizes).overall is not None


def test_structural_admission_cache_parses_once_and_failures_do_not_poison_rows() -> None:
    from unittest.mock import patch

    import beatwright.render.svg_bounds as bounds

    scene = _scene()
    data = json.loads(scene.plan)
    data["instructions"].append(
        {
            "id": "unsupported",
            "op": "affine_inverse_v1",
            "operands": [{"address": "transform", "slot": 5}],
        }
    )
    scene.plan = json.dumps(data)
    good = SimpleNamespace(kind="rect", width=61, height=19, map_ref=SimpleNamespace(id="map"))
    bad = SimpleNamespace(
        kind="rect", width=61, height=19, map_ref=SimpleNamespace(id="unsupported")
    )
    cache = {}
    loads = json.loads
    with patch.object(bounds.json, "loads", wraps=loads) as decode:
        for row in (bad, good, bad, good):
            result = structural_row_bounds(scene, row, **SIZES, _cache=cache)
            assert (result.overall is None) == (row is bad)
        assert decode.call_count == 1
        # A new admission scope gets a fresh parse and value memo.
        assert structural_row_bounds(scene, good, **SIZES, _cache={}).overall is not None
        assert decode.call_count == 2
    assert len(cache) == 1
