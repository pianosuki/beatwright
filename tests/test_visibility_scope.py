"""Check visibility-state order, provenance and admission against independent results."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest
from pytest import MonkeyPatch

from beatwright.author import (
    Canvas,
    CanvasRect,
    Group,
    Isolation,
    Rect,
    Scene,
    Transform,
    at_ms,
    srgb,
)
from beatwright.model import JsonObject
from beatwright.model.affine import Point, Space
from beatwright.model.composition import ENCODED_PROFILE
from beatwright.model.curves import Scalar
from beatwright.model.ir.signals import Constant, EvaluationProgram, Ref, Signal
from beatwright.runtime.resources import ValidatedSceneSet, validate_scene_set
from beatwright.runtime.scene import DrawScene
from beatwright.runtime.scene import Rect as LegacyRect
from beatwright.targets.osu.commands import DrawOsuUnsupported
from beatwright.targets.osu.planning import plan_draw_set, prepare_draw_set
from beatwright.targets.osu.scene_plan import OsuScenePlan
from beatwright.targets.osu.set_plan import SourceUnit

PROJECT = {"canvas": {"width": 127, "height": 129}}


def _legacy(
    rows: list[tuple[str, str, str, Fraction, Fraction] | tuple[str, str, str, int, int]]
    | list[tuple[str, str, str, int, int]],
    name: str = "shared",
) -> ValidatedSceneSet:
    space = Space("canvas")
    centers = {"edge": (63.5, 64.5), "inner": (32, 32)}
    program = EvaluationProgram(
        "constant",
        spaces=(space,),
        signals=(
            *(Signal(k, Constant(Point(*v, space))) for k, v in centers.items()),
            Signal("alpha", Constant(Scalar(1.0))),
        ),
    )
    drawables = tuple(
        LegacyRect(
            ident,
            Ref(placement),
            Ref("alpha"),
            *((127, 129) if placement == "edge" else (12, 12)),
            color,
            (start, end),
        )
        for ident, placement, color, start, end in rows
    )
    doc = DrawScene(
        program,
        name,
        name,
        space,
        127,
        129,
        min(r.exact_window[0] for r in drawables),
        max(r.exact_window[1] for r in drawables),
        drawables,
        version=2,
    ).to_dict()
    return validate_scene_set({name: doc})


def _plan(held: ValidatedSceneSet, path: Path) -> JsonObject:
    _, report = plan_draw_set(held, PROJECT, directory=path, allow_static_bake=True)
    assert report["ready"], report["issue"]
    return report


def test_retained_prefix_and_suffix_have_distinct_physical_ids(tmp_path: Path) -> None:
    held = _legacy(
        [
            ("prefix", "inner", "#abcdef", 0, 40),
            ("border", "edge", "#fedcba", 0, 40),
            ("suffix", "inner", "#aabbcc", 0, 40),
        ]
    )
    slots = _plan(held, tmp_path)["outputs"]
    assert [s["kind"] for s in slots] == ["scene", "canvas_scope", "scene"]
    assert [slots[n]["source_ranges"] for n in (0, 2)] == [[[0, 1]], [[2, 3]]]
    assert len({s["output_id"] for s in slots}) == len(slots)


def test_scope_receipt_includes_later_pass_in_original_scene_order(tmp_path: Path) -> None:
    docs = {}
    for name, start, color in (("back", 10, "#ff0000"), ("front", 0, "#0000ff")):
        window = (at_ms(start), at_ms(20))
        leaf = Rect("same", window, 127, 129, srgb(color))
        grouped = Group("pass", window, (leaf,), isolation=Isolation(CanvasRect(0, 0, 127, 129), 1))
        docs[name] = (
            Scene(name, Canvas(127, 129), (grouped,), compositing_profile=ENCODED_PROFILE)
            .lower()
            .to_dict()
        )
    (slot,) = _plan(validate_scene_set(docs), tmp_path)["outputs"]
    assert slot["source_scene_ids"] == ["back", "front"]
    assert [m["scene_id"] for m in slot["members"]] == ["back", "front"]
    assert [p["scene_id"] for p in slot["passes"]] == ["back", "front"]


def test_repeated_state_admission_counts_every_run_before_native(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    import beatwright.targets.osu.bake as limits

    held = _legacy(
        [
            ("base", "edge", "#ff0000", 0, 30),
            ("flash", "edge", "#0000ff", 10, 20),
        ]
    )
    costs = _plan(held, tmp_path)["estimated_costs"]
    assert (costs["scope_captures"], costs["scope_visible_runs"], costs["scope_scene_samples"]) == (
        2,
        3,
        2,
    )
    # The start-at-zero sprite needs four commands. Later starts need a pre-hide.
    assert costs["commands_upper_bound"] == 4 + 5 + 5
    monkeypatch.setattr(limits, "MAX_DIRECT_COMMANDS", 13)
    with pytest.raises(DrawOsuUnsupported):
        prepare_draw_set(
            held,
            PROJECT,
            directory=tmp_path,
            allow_static_bake=True,
            sample=lambda *_: pytest.fail("sampled before counting the repeated visibility run"),
        )


def test_unrepresentable_intermediate_visibility_is_refused_before_sampling(tmp_path: Path) -> None:
    held = _legacy(
        [
            ("base", "edge", "#ff0000", 0, 3),
            ("flash", "edge", "#0000ff", Fraction(11, 10), Fraction(12, 10)),
        ]
    )
    with pytest.raises(DrawOsuUnsupported, match="11/10"):
        prepare_draw_set(
            held,
            PROJECT,
            directory=tmp_path,
            allow_static_bake=True,
            sample=lambda *_: pytest.fail("rounded a submillisecond state before capture"),
        )


def test_empty_composition_profile_affects_legacy_capture_and_costs_no_sample(
    tmp_path: Path,
) -> None:
    from io import BytesIO

    from PIL import Image

    base = _legacy([("border", "edge", "#ff0000", 0, 20)])
    empty = Scene("empty", Canvas(127, 129), (), compositing_profile=ENCODED_PROFILE)
    docs = {name: scene.to_dict() for name, scene in base.draws.items()}
    docs["empty"] = empty.lower().to_dict()
    held = validate_scene_set(docs)
    calls = []

    def sample(scene_id: str, time: Fraction) -> JsonObject:
        calls.append((scene_id, time))
        return {
            "drawables": [
                {
                    "id": "border",
                    "kind": "rect",
                    "center_x": 63.5,
                    "center_y": 64.5,
                    "width": 127,
                    "height": 129,
                    "fill": "#ff0000",
                    "opacity": 1,
                }
            ]
        }

    def alpha(resources: ValidatedSceneSet) -> int:
        outputs, report = prepare_draw_set(
            resources, PROJECT, directory=tmp_path, allow_static_bake=True, sample=sample
        )
        assert report["estimated_costs"]["scope_scene_samples"] == 1
        (capture,) = (o for o in outputs if o.scope_id is not None)
        left, top = capture.bakes[0]["crop"][:2]
        with Image.open(BytesIO(capture.assets[0][1])) as image:
            return image.getpixel((214 - left, 200 - top))[3]

    # The viewport and the red edge cover the same 3/4 pixel. The presence
    # of an encoded composition scene adds one further 3/4 logical clip.
    assert abs(alpha(base) - 144) <= 1
    assert abs(alpha(held) - 108) <= 1
    assert calls == [("shared", 0), ("shared", 0)]


def test_nested_pass_ranges_track_active_ordinals_and_preserve_crop(tmp_path: Path) -> None:
    from io import BytesIO

    from PIL import Image

    full = (at_ms(0), at_ms(30))
    centered = Transform(position=(63.5, 64.5))
    red = Rect("red", (at_ms(10), at_ms(20)), 127, 129, srgb("#ff0000"), transform=centered)
    blue = Rect("blue", full, 127, 129, srgb("#0000ff"), transform=centered)
    inner = Group("inside", full, (blue,), isolation=Isolation(CanvasRect(0, 45, 127, 84), 0.5))
    outer = Group(
        "outside", full, (red, inner), isolation=Isolation(CanvasRect(0, 0, 127, 90), 0.5)
    )
    scene = Scene("scene", Canvas(127, 129), (outer,), compositing_profile=ENCODED_PROFILE)
    held = validate_scene_set({"scene": scene.lower().to_dict()})
    validated = held.draws["scene"]
    calls = []

    def sample(_: str, time: Fraction) -> JsonObject:
        calls.append(time)
        rows = [r for r in validated.rects if r.exact_window[0] <= time < r.exact_window[1]]
        layers = []
        for row in rows:
            red_component = int(row.source_path[-1] == "red")
            layers.append(
                {
                    "id": row.id,
                    "kind": "rect",
                    "width": 127,
                    "height": 129,
                    "opacity": 1,
                    "map": {"a": 1, "b": 0, "c": 0, "d": 1, "tx": 63.5, "ty": 64.5},
                    "color": {
                        "space": "encoded_srgb",
                        "r": red_component,
                        "g": 0,
                        "b": 1 - red_component,
                        "a": 1,
                    },
                }
            )
        passes = []
        for p in validated.composition.passes:
            first = len(rows) - 1 if p.parent_id else 0
            passes.append({**p.to_dict(), "first": first, "end": len(rows), "opacity": 0.5})
        return {"composition_profile": ENCODED_PROFILE, "drawables": layers, "passes": passes}

    outputs, report = prepare_draw_set(
        held, PROJECT, directory=tmp_path, allow_static_bake=True, sample=sample
    )
    assert calls == [0, 10]
    assert report["estimated_costs"]["scope_visible_runs"] == 3
    first, middle, last = (o.assets[0][0] for o in outputs)
    assert first == last and first != middle
    for i, output in enumerate(outputs):
        left, top, _, bottom = output.bakes[0]["crop"]
        # The outer bound at logical y=90 excludes all paint below stage y=377.
        assert bottom <= 378
        with Image.open(BytesIO(output.assets[0][1])) as texture:
            pixel = texture.getpixel((400 - left, 260 - top))
            expected = (127, 0, 128, 128) if i == 1 else (0, 0, 255, 64)
            assert max(abs(a - b) for a, b in zip(pixel, expected, strict=True)) <= 2


def test_scope_output_id_cannot_collide_with_retained_author_scene_id(tmp_path: Path) -> None:
    docs = {}
    for name, placement in (("implicit_canvas_clip", "inner"), ("edge_scene", "edge")):
        held = _legacy([("rect", placement, "#aabbcc", 0, 10)], name=name)
        docs[name] = held.draws[name].to_dict()
    slots = _plan(validate_scene_set(docs), tmp_path)["outputs"]
    assert [s["source_scene_ids"] for s in slots] == [["implicit_canvas_clip"], ["edge_scene"]]
    assert len({s["output_id"] for s in slots}) == 2


def _composition_units(
    *children: Rect,
) -> tuple[ValidatedSceneSet, tuple[SourceUnit, ...]] | tuple[ValidatedSceneSet, tuple[SourceUnit]]:
    from beatwright.targets.osu.canvas import canvas_projection
    from beatwright.targets.osu.set_plan import source_units

    wire = Scene("scene", Canvas(127, 129), children, compositing_profile=ENCODED_PROFILE).lower()
    held = validate_scene_set({"scene": wire.to_dict()})
    return held, source_units(tuple(held.draws.values()), canvas_projection(PROJECT))


def test_literal_translation_obeys_guard_on_both_sides_of_one_pixel() -> None:
    from math import inf, nextafter

    # distance from the edge in logical units that equals one reference pixel
    required = Fraction(129, 540)
    left = float(10 + required)
    right = float(127 - 10 - required)
    full = (at_ms(0), at_ms(20))
    positions = (
        (nextafter(left, inf), True),
        (nextafter(left, -inf), False),
        (nextafter(right, -inf), True),
        (nextafter(right, inf), False),
    )
    for x, accepted in positions:
        rect = Rect("tile", full, 20, 20, srgb("#ffffff"), transform=Transform(position=(x, 64)))
        _, (unit,) = _composition_units(rect)
        assert unit.interior == accepted


def test_general_transforms_cannot_inherit_literal_translation_clearance() -> None:
    from beatwright.author import curve, rad, step

    full = (at_ms(0), at_ms(20))
    cases = [
        Transform(position=(64, 64), scale=(-1, 1)),
        Transform(position=(64, 64), scale=(10, 1)),
        Transform(position=(64, 64), shear=(8, 0)),
        Transform(position=(64, 64), pivot=(200, 0)),
        Transform(position=(64, 64), rotation=rad(0.5)),
        Transform(position=curve((64, 64), (step(at_ms(11), (0, 0)),))),
    ]
    rects = [Rect(f"r{i}", full, 20, 20, srgb("#ffffff"), transform=t) for i, t in enumerate(cases)]
    # A parent's translation composes the local transform and can undo clearance.
    local = Rect("local", full, 20, 20, srgb("#ffffff"), transform=Transform(position=(64, 64)))
    parent = Group("group", full, (local,), transform=Transform(position=(-64, -64)))
    _, units = _composition_units(*rects, parent)
    assert len(units) == len(cases) + 1
    assert all(not u.interior for u in units)


def test_interior_pass_with_changing_membership_keeps_visibility_treatment(tmp_path: Path) -> None:
    full = (at_ms(0), at_ms(30))
    middle = (at_ms(10), at_ms(20))
    rects = tuple(
        Rect(name, window, 20, 20, srgb(color), transform=Transform(position=(64, 64)))
        for name, window, color in (("base", full, "#ff0000"), ("flash", middle, "#0000ff"))
    )
    from dataclasses import replace

    from beatwright.model.composition import Composition, IsolationPass, pass_identity
    from beatwright.runtime.scene import _source_draw_id
    from beatwright.targets.osu.canvas import canvas_projection
    from beatwright.targets.osu.set_plan import source_units

    # A native scene can isolate already placed canvas rows without composing
    # their maps with a group transform. This is a valid public wire variant.
    base = Scene("scene", Canvas(127, 129), rects, compositing_profile=ENCODED_PROFILE).lower()
    group_path = ("pass",)
    children = []
    for row in base.rects:
        path = group_path + row.source_path
        children.append(replace(row, id=_source_draw_id(path), source_path=path))
    isolation = IsolationPass(
        pass_identity(group_path),
        group_path,
        None,
        0,
        2,
        children[0].opacity_ref,
        CanvasRect(0, 0, 127, 129),
    )
    native = replace(
        base, rects=tuple(children), composition=Composition(ENCODED_PROFILE, (isolation,))
    )
    held = validate_scene_set({"scene": native.to_dict()})
    (unit,) = source_units(tuple(held.draws.values()), canvas_projection(PROJECT))
    assert unit.interior and len(unit.windows) == 2
    report = _plan(held, tmp_path)
    assert report["estimated_costs"]["scope_captures"] == 2
    assert report["estimated_costs"]["scope_visible_runs"] == 3


def _fading_rect(name: str, width: float, height: float, transform: Transform) -> Rect:
    from beatwright.author import curve, step

    full = (at_ms(0), at_ms(30))
    fade = curve(0.25, (step(at_ms(12), 0.75),))
    return Rect(name, full, width, height, srgb("#ff0000"), opacity=fade, transform=transform)


def _rect_set_plan(
    canvas: tuple[int, int], rows: tuple[Rect, Rect] | tuple[Rect], directory: Path
) -> tuple[tuple[OsuScenePlan], JsonObject]:
    scene = Scene("edge", Canvas(*canvas), rows, compositing_profile=ENCODED_PROFILE).lower()
    held = validate_scene_set({"edge": scene.to_dict()})
    project = {"canvas": {"width": canvas[0], "height": canvas[1]}}
    return plan_draw_set(held, project, directory=directory, allow_static_bake=True)


@pytest.mark.parametrize(
    ("canvas", "axis", "edge"),
    [
        ((127, 129), "x", 0),
        ((127, 129), "x", 127),
        ((129, 64), "y", 0),
        ((129, 64), "y", 64),
    ],
)
def test_simultaneous_fades_with_disjoint_guarded_pixels_on_each_edge(
    canvas: tuple[int, ...], axis: str, edge: int, tmp_path: Path
) -> None:
    def make(name: str, across: float) -> Rect:
        size, center = ((20, 8), (edge, across)) if axis == "x" else ((8, 20), (across, edge))
        return _fading_rect(name, *size, Transform(position=center))

    plans, separate = _rect_set_plan(canvas, (make("first", 24), make("second", 34)), tmp_path)
    assert separate["ready"], separate["issue"]
    assert separate["estimated_costs"]["scope_captures"] == 0
    assert all(op.outer_opacity for op in plans[0].operations)
    (a,), (b,) = [row["boundary_pixel_intervals"] for row in separate["boundary_units"]]
    assert a[0] == b[0] == axis and a[1] == b[1] and a[3] <= b[2]

    # The rectangles have a geometric gap. Their coverage with a one-pixel guard
    # can overlap, so changing paints at the same time prevents fusion.
    _, near = _rect_set_plan(canvas, (make("first", 24), make("second", 32.125)), tmp_path)
    assert not near["ready"] and "varying" in near["issue"]


def test_canceling_large_rectangle_coordinates_cannot_supply_pixel_clearance(
    tmp_path: Path,
) -> None:
    from beatwright.targets.osu.canvas import canvas_projection
    from beatwright.targets.osu.set_plan import source_units

    # In the fitted transparent resvg image the first painted row is 249.
    # Exact corners alone predict 255.35 and miss the lower rectangle's support.
    huge = _fading_rect("huge", 20, 2**25, Transform(position=(0, 2**24 + 61)))
    neighbor = _fading_rect("neighbor", 20, 2, Transform(position=(0, 59)))
    wire = Scene(
        "scene", Canvas(127, 129), (huge, neighbor), compositing_profile=ENCODED_PROFILE
    ).lower()
    held = validate_scene_set({"scene": wire.to_dict()})
    big, small = source_units(tuple(held.draws.values()), canvas_projection(PROJECT))
    assert big.boundary_pixels is None and small.boundary_pixels
    _, report = plan_draw_set(held, PROJECT, directory=tmp_path, allow_static_bake=True)
    assert not report["ready"] and "varying" in report["issue"]


def test_known_empty_fractional_support_is_independent_of_unknown_transform(tmp_path: Path) -> None:
    no_fractional_edge = _fading_rect("top", 20, 20, Transform(position=(64, 0)))
    unknown = _fading_rect("left", 20, 20, Transform(position=(0, 0), scale=(-1, 1)))
    plans, report = _rect_set_plan((127, 129), (no_fractional_edge, unknown), tmp_path)
    assert report["ready"], report["issue"]
    assert [u["boundary_pixel_intervals"] for u in report["boundary_units"]] == [[], None]
    assert report["estimated_costs"]["scope_captures"] == 0
    assert all(op.outer_opacity for op in plans[0].operations)


@pytest.mark.parametrize(
    ("canvas", "center", "size", "axis"),
    [
        ((127, 129), (0, 1811.125), (20, 3599.75), "x"),
        ((127, 129), (127, -1791.125), (20, 3599.75), "x"),
        ((129, 64), (1034.125, 0), (2047.75, 20), "y"),
        ((129, 64), (-1013.125, 64), (2047.75, 20), "y"),
    ],
)
def test_guarded_interval_contains_actual_stage_ink_after_bounded_cancellation(
    canvas: tuple[int, ...],
    center: tuple[float, int] | tuple[int, float],
    size: tuple[float, int] | tuple[int, float],
    axis: str,
    tmp_path: Path,
) -> None:
    from io import BytesIO

    import resvg_py
    from PIL import Image

    from beatwright.render.frames import render_draw_frames_svg
    from beatwright.targets.osu.canvas import canvas_projection, fit_native_svg

    rect = _fading_rect("edge", *size, Transform(position=center))
    _, report = _rect_set_plan(canvas, (rect,), tmp_path)
    assert report["ready"], report["issue"]
    (interval,) = report["boundary_units"][0]["boundary_pixel_intervals"]
    observed_axis, pixel, begin, end = interval
    assert observed_axis == axis

    frame = {
        "composition_profile": ENCODED_PROFILE,
        "passes": [],
        "drawables": [
            {
                "id": "edge",
                "kind": "rect",
                "width": size[0],
                "height": size[1],
                "opacity": 1,
                "map": {"a": 1, "b": 0, "c": 0, "d": 1, "tx": center[0], "ty": center[1]},
                "color": {"space": "encoded_srgb", "r": 1, "g": 0, "b": 0, "a": 1},
            }
        ],
    }
    projection = canvas_projection({"canvas": {"width": canvas[0], "height": canvas[1]}})
    svg = render_draw_frames_svg(
        *canvas, [frame], pixel_scale=projection["scale"], transparent=True
    )
    fitted = fit_native_svg(svg, projection, transparent=True)
    with Image.open(BytesIO(resvg_py.svg_to_bytes(svg_string=fitted))) as stage:
        alpha = stage.getchannel("A")
        points = (
            [(pixel, i) for i in range(stage.height)]
            if axis == "x"
            else [(i, pixel) for i in range(stage.width)]
        )
        occupied = [i for i, point in enumerate(points) if alpha.getpixel(point)]
    assert occupied
    assert begin <= min(occupied) <= max(occupied) < end
