"""Target classification and cost receipts for the shared-engine adapter."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import FrozenInstanceError, replace
from fractions import Fraction
from pathlib import Path
from typing import Self

import pytest
from pytest import MonkeyPatch

from beatwright.author import (
    Canvas,
    CanvasRect,
    Clip,
    Curve,
    Group,
    Isolation,
    PlacedClip,
    Rect,
    ReferenceText,
    Scene,
    Text,
    Transform,
    at_ms,
    curve,
    lms,
    ms,
    srgb,
    step,
    tween,
)
from beatwright.model import JsonObject
from beatwright.model.composition import ENCODED_PROFILE
from beatwright.model.curves import Ease, Scalar
from beatwright.model.ir.clocks import ReverseOp
from beatwright.model.temporal.clock import Instant
from beatwright.runtime.scene import DrawScene, ValidatedDrawScene, validate_draw_scene
from beatwright.targets.osu.scene_plan import OsuScenePlan, plan_osu_scene

WINDOW = (at_ms(10), at_ms(110))
CANVAS = Canvas(128, 128)


def plan(draw: DrawScene, **options: Path | Mapping[object, object] | None) -> OsuScenePlan:
    return plan_osu_scene(
        validate_draw_scene(draw.to_dict()),
        {"canvas": {"width": draw.canvas_width, "height": draw.canvas_height}},
        **options,
    )


def rect(
    name: str, *, during: tuple[Instant, Instant] = WINDOW, paint: Curve | None = None
) -> Rect:
    return Rect(
        name,
        during,
        12,
        16,
        srgb("#ff8800") if paint is None else paint,
        transform=Transform(position=(32, 32)),
    )


def isolated(*leaves: Group | Rect, opacity: Curve | float = 0.5) -> Group:
    return Group(
        "row",
        WINDOW,
        leaves,
        isolation=Isolation(CanvasRect(0, 8, 73, 51), opacity),
    )


def composition(*nodes: Group | PlacedClip | Rect) -> DrawScene:
    return Scene("composition", CANVAS, nodes, compositing_profile=ENCODED_PROFILE).lower()


def test_order_hierarchy_bounds_and_static_time_proof(tmp_path: Path) -> None:
    nested = Group(
        "nested",
        WINDOW,
        (rect("a"), rect("b")),
        isolation=Isolation(CanvasRect(8, 8, 40, 40), 0.75),
    )
    draw = composition(rect("back"), isolated(nested, rect("c")), rect("front"))
    p = plan(draw, directory=tmp_path)
    assert not list(tmp_path.iterdir())
    assert [op.source_path for op in p.operations] == [("back",), ("row",), ("front",)]
    group = p.operations[1]
    assert (group.first, group.end, group.start_ms, group.end_ms) == (1, 4, 10, 110)
    assert group.classification == "bounded_raster_bake"
    assert (group.raster_width, group.raster_height) == (960, 540)
    assert group.peak_surface_pixels >= 3 * 960 * 540
    assert group.capture_cost.svg_layer_count == 7
    assert group.pass_work_pixels > 0
    assert (
        group.raster_work_pixels
        == 4 * 960 * 540 + (group.capture_cost.svg_allocation_bytes + 3) // 4
    )
    assert not p.lines and not p.assets
    with pytest.raises(FrozenInstanceError):
        group.first = 0
    record = json.loads(json.dumps(p.to_dict()))
    assert record["snapshot_wire_sha256"] == hashlib.sha256(p.scene.raw.encode()).hexdigest()
    assert record["passes"][1]["parent_id"] == record["passes"][0]["id"]
    receipt = record["operations"][1]
    assert receipt["proof"] == "structural_time_invariance"
    assert [m["source_path"] for m in receipt["members"]] == [
        ["row", "nested", "a"],
        ["row", "nested", "b"],
        ["row", "c"],
    ]
    assert receipt["raster_preparation"]["pixel_error_measured"] is None
    record["passes"].clear()
    assert p.to_dict()["passes"]


def test_subtree_with_transient_paint_before_endpoint_fails_as_one_unit() -> None:
    flash = curve(
        srgb("#000000"),
        (step(at_ms(50), srgb("#ffffff")), step(at_ms(51), srgb("#000000"))),
    )
    p = plan(composition(isolated(rect("still"), rect("flash", paint=flash)), rect("separate")))
    bad, good = p.operations
    assert bad.classification == "unsupported" and (bad.first, bad.end) == (0, 2)
    assert "('row', 'flash')" in bad.reason and "color" in bad.reason
    assert good.classification == "bounded_raster_bake"
    assert p.to_dict()["operations"][0]["proof"] is None


def test_different_lifetimes_and_fractional_anchors_refused() -> None:
    child = rect("late", during=(at_ms(20), WINDOW[1]))
    p = plan(composition(isolated(rect("early"), child)))
    assert "different visibility windows" in p.operations[0].reason
    p = plan(composition(rect("fraction", during=(at_ms(Fraction(1, 3)), WINDOW[1]))))
    assert "integer millisecond" in p.operations[0].reason
    assert p.to_dict()["operations"][0]["start_ms"] == {"numerator": "1", "denominator": "3"}


def test_group_opacity_factors_one_top_level_pass_and_preserves_transient_steps() -> None:
    alpha = curve(0, (step(at_ms(82), 0.75), step(at_ms(83), 0)))
    nested = Group(
        "nested", WINDOW, (rect("a"),), isolation=Isolation(CanvasRect(0, 0, 32, 32), 0.5)
    )
    p = plan(composition(isolated(nested, rect("b"), opacity=alpha)))
    (op,) = p.operations
    assert op.classification == "bounded_raster_bake"
    assert (op.first, op.end) == (0, 2)
    group = p.scene.composition.passes[0]
    receipt = p.to_dict()["operations"][0]
    assert receipt["proof"] == "static_appearance_with_direct_outer_opacity"
    assert receipt["outer_opacity"] == {
        "kind": "pass",
        "id": group.id,
        "root_id": group.opacity_ref.id,
        "time_basis": "milliseconds_relative_to_operation_start",
        "default": 0,
        "segments": [
            {"start_ms": 72, "end_ms": 72, "from": 0.75, "to": 0.75},
            {"start_ms": 73, "end_ms": 73, "from": 0.0, "to": 0.0},
        ],
    }


def test_animated_alpha_on_nested_pass_or_child_of_assembly_refuses() -> None:
    alpha = curve(0, (step(at_ms(82), 0.75),))
    nested = Group(
        "inner", WINDOW, (rect("a"),), isolation=Isolation(CanvasRect(0, 0, 32, 32), alpha)
    )
    for child, reason in [
        (nested, "opacity is not static"),
        (replace(rect("a"), opacity=alpha), "no static proof for scalar"),
    ]:
        p = plan(composition(isolated(child, rect("b"), opacity=alpha), rect("good")))
        op, good = p.operations
        assert op.classification == "unsupported" and reason in op.reason
        assert good.classification == "bounded_raster_bake" and good.outer_opacity is None


def test_single_row_opacity_may_multiply_with_constant_ancestor() -> None:
    alpha = curve(0.25, (tween(at_ms(30), at_ms(80), 0, 1),))
    group = Group("parent", WINDOW, (replace(rect("a"), opacity=alpha),), opacity=0.5)
    p = plan(composition(group))
    (op,) = p.operations
    assert op.classification == "bounded_raster_bake"
    factor = op.outer_opacity
    assert (factor.kind, factor.id, factor.root_id) == (
        "drawable",
        p.scene.rects[0].id,
        p.scene.rects[0].opacity_ref.id,
    )
    assert factor.track.default == 0.125 and factor.track.segments == ((20, 70, 0, 0.5),)


@pytest.mark.parametrize(
    ("alpha", "ancestor", "reason"),
    [
        (curve(0, (tween(at_ms(30), at_ms(80), 0, 1, Ease.OUT_QUAD),)), 1, "Nonlinear"),
        (curve(0, (step(at_ms(40), 1), tween(at_ms(50), at_ms(70), 1, 0))), 1, "Mixed"),
        (curve(0, (step(at_ms(Fraction(81, 2)), 1),)), 1, "integer millisecond"),
        (
            curve(0, (tween(at_ms(30), at_ms(80), 0, 1),)),
            curve(1, (tween(at_ms(30), at_ms(80), 1, 0),)),
            "Animated opacity products",
        ),
    ],
)
def test_unproven_outer_track_refuses_with_good_sibling(
    alpha: Curve, ancestor: int | Curve, reason: str
) -> None:
    group = Group("parent", WINDOW, (replace(rect("a"), opacity=alpha),), opacity=ancestor)
    bad, good = plan(composition(group, rect("sibling"))).operations
    assert bad.classification == "unsupported" and reason in bad.reason
    assert good.classification == "bounded_raster_bake"


def test_placed_clip_alpha_is_relative_to_leaf_and_refuses_cut_tween() -> None:
    window = (lms(25), lms(75))
    alpha = curve(1, (step(lms(10), 0.75), step(lms(25), 0.5), step(lms(50), 0), step(lms(75), 1)))
    leaf = replace(rect("leaf"), during=window, opacity=alpha)

    def place(node: Rect) -> PlacedClip:
        return Clip(ms(100), (node,)).place(id="clip", at=at_ms(300))

    p = plan(composition(place(leaf)))
    (op,) = p.operations
    assert (op.start_ms, op.end_ms) == (325, 375)
    assert op.outer_opacity.track.default == 0.5
    assert op.outer_opacity.track.segments == ((25, 25, 0, 0),)
    cut = replace(leaf, opacity=curve(0, (tween(lms(0), lms(50), 0, 1),)))
    (op,) = plan(composition(place(cut))).operations
    assert op.classification == "unsupported" and "tween interior" in op.reason


def test_prepared_opacity_refuses_reversed_clock_and_low_level_out_of_range() -> None:
    alpha = curve(1, (step(at_ms(90), 0),))
    draw = composition(replace(rect("a"), opacity=alpha))
    (view,) = draw.program.views
    reversed_program = replace(draw.program, views=(replace(view, operations=(ReverseOp(),)),))
    (op,) = plan(replace(draw, program=reversed_program)).operations
    assert op.classification == "unsupported" and "forward identity" in op.reason
    (entry,) = draw.program.curves
    invalid_default = replace(entry, definition=replace(entry.definition, default=Scalar(1.5)))
    invalid_program = replace(draw.program, curves=(invalid_default,))
    (op,) = plan(replace(draw, program=invalid_program)).operations
    assert op.classification == "unsupported" and "leaves [0,1]" in op.reason


def test_direct_receipts_preserve_good_sibling_when_first_anchor_fractional() -> None:
    from test_draw_osu import _example

    base = _example().make_scene()
    right = replace(base.rects[0], id="other", exact_window=(Fraction(0), Fraction(2000)))
    # Put the fractional anchor at the *scene* extremum as well.
    left = replace(base.rects[0], exact_window=(Fraction(-1, 2), Fraction(2000)))
    draw = replace(base, version=2, start_ms=Fraction(-1, 2), rects=(left, right))
    p = plan(draw)
    bad, good = p.operations
    assert bad.classification == "unsupported" and good.classification == "direct"
    assert p.lines == good.lines and p.assets == good.assets and good.command_count > 0


def test_target_plan_reports_affine_failures_with_good_sprites_and_asset_bytes(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from test_draw_osu_affine import example, reference_session

    directory, project, draw = example(tmp_path)
    reference_session(draw, monkeypatch)
    import beatwright.targets.osu.affine as adapter

    native = adapter.open_native

    class OneShear:
        def __init__(self: Self, scene: ValidatedDrawScene) -> None:
            self.source = native(scene)

        def sample(self: Self, time: int) -> JsonObject:
            frame = self.source.sample(time)
            frame["drawables"][0]["map"]["c"] = 1
            return frame

        def close(self: Self) -> None:
            self.source.close()

    monkeypatch.setattr(adapter, "open_native", OneShear)
    target = plan_osu_scene(validate_draw_scene(draw.to_dict()), project, directory=directory)
    assert [op.classification for op in target.operations] == ["unsupported", "direct"] * 2
    assert len(target.assets) == 1
    assert all("axis-aligned" in op.reason for op in target.operations[::2])
    assert all(op.command_count == len(op.lines) - 1 for op in target.operations[1::2])


def test_reference_run_preserves_one_unit_and_costs_all_mask_contributions(tmp_path: Path) -> None:
    from beatwright.project import init_project
    from beatwright.project.assets import import_font
    from beatwright.render.reference_text import prepare_reference_text

    init_project(tmp_path, "Reference")
    font_file = Path(__file__).parent / "fixtures/fonts/dejavu/DejaVuSans.ttf"
    font = import_font(tmp_path, 0, "latin", font_file)["font"]["ref"]
    text = Text(
        "word",
        WINDOW,
        text="jj",
        font=font,
        font_size=16,
        opacity=0.5,
        reference=ReferenceText(),
    )
    draw = Scene("text", CANVAS, (text,), compositing_profile=ENCODED_PROFILE).lower(
        reference_resolver=lambda request: prepare_reference_text(tmp_path, request, {})
    )
    p = plan(draw, directory=tmp_path)
    (op,) = p.operations
    run = draw.rects[0].text_run
    assert len(run.contributions) == 2
    assert op.classification == "bounded_raster_bake"
    assert (
        op.raster_work_pixels
        == (1 + 1 + 2) * 960 * 540
        + run.draw_pixels
        + run.capture_pixels
        + (op.capture_cost.svg_allocation_bytes + 3) // 4
    )
    assert op.capture_cost.glyph_uses == 2
    assert op.capture_cost.svg_layer_count == 5
    member = p.to_dict()["operations"][0]["members"][0]
    assert member["kind"] == "text" and member["geometry_sha256"] == run.geometry_sha256


def test_static_surface_limit_refuses_before_any_renderer_or_output(tmp_path: Path) -> None:
    scene = Scene(
        "too_large",
        Canvas(2049, 2048),
        (rect("a"),),
        compositing_profile=ENCODED_PROFILE,
    ).lower()
    p = plan(scene, directory=tmp_path)
    assert p.operations[0].classification == "unsupported"
    assert "4 Mi-pixel" in p.operations[0].reason
    assert not list(tmp_path.iterdir())


def test_static_work_counts_each_full_stage_leaf() -> None:
    grouped = isolated(*(rect(f"r{i}") for i in range(64)))
    scene = Scene(
        "overdraw",
        Canvas(960, 540),
        (grouped,),
        compositing_profile=ENCODED_PROFILE,
    ).lower()
    (op,) = plan(scene).operations
    assert op.classification == "unsupported" and "32 Mi-pixel" in op.reason


def test_aspect_ratio_uses_delivery_grid_and_records_uniform_projection() -> None:
    scene = Scene(
        "ceil",
        Canvas(127, 129),
        (rect("r"),),
        compositing_profile=ENCODED_PROFILE,
    ).lower()
    (op,) = plan(scene).operations
    assert (op.raster_width, op.raster_height) == (960, 540)
    receipt = op.to_dict(plan(scene).scene)["raster_preparation"]
    assert receipt["sampling_policy"] == "target_reference_stage_pixels_v2"
    assert receipt["pixels_per_logical_unit"] == [{"numerator": "180", "denominator": "43"}] * 2


def test_missing_captured_png_refuses_source_row_without_losing_siblings(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from test_draw_osu_affine import example, reference_session

    _, project, draw = example(tmp_path)
    reference_session(draw, monkeypatch)
    target = plan_osu_scene(validate_draw_scene(draw.to_dict()), project, directory=tmp_path)
    for op, row in zip(target.operations, draw.rects, strict=True):
        if row.kind == "image":
            assert op.classification == "unsupported" and str(row.source_path) in op.reason
        else:
            assert op.classification == "direct"
