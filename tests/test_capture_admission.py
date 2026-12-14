"""Compare physical capture admission with the resources used in preparation."""

from __future__ import annotations

from collections import Counter
from fractions import Fraction
from pathlib import Path
from typing import Self

import pytest
from pytest import MonkeyPatch

from beatwright.author import Group, Rect
from beatwright.model import JsonObject
from beatwright.model.temporal.clock import Instant
from beatwright.render.reference_text import PreparedReferenceText, ReferenceTextRequest
from beatwright.runtime.resources import ValidatedSceneSet, validate_scene_set
from beatwright.runtime.scene import ValidatedDrawScene
from beatwright.targets.osu import bake as draw_osu_bake
from beatwright.targets.osu import clip as draw_set_clip
from beatwright.targets.osu.bake import PreparedOsuScene
from beatwright.targets.osu.commands import DrawOsuUnsupported
from beatwright.targets.osu.planning import plan_draw_set, prepare_draw_set
from test_visibility_scope import PROJECT, _legacy


def _fixture(*, same_scene: bool, unrelated_count: int) -> ValidatedSceneSet:
    related = [("base", "edge", "#ff0000", 0, 30), ("flash", "edge", "#0000ff", 10, 20)]
    unrelated = [(f"prefix{i}", "inner", "#00ff00", 0, 30) for i in range(unrelated_count)]
    documents = {}
    if unrelated and not same_scene:
        documents["prefix"] = _legacy(unrelated, "prefix").draws["prefix"].to_dict()
    rows = unrelated + related if same_scene else related
    documents["shared"] = _legacy(rows).draws["shared"].to_dict()
    return validate_scene_set(documents)


def _frame(held: ValidatedSceneSet, scene_id: str, time: Fraction) -> JsonObject:
    rows = []
    for row in held.draws[scene_id].rects:
        if row.exact_window[0] <= time < row.exact_window[1]:
            rows.append(
                {
                    "id": row.id,
                    "kind": "rect",
                    "width": row.width,
                    "height": row.height,
                    "fill": row.fill,
                    "opacity": 1,
                    "center_x": 63.5 if row.center_ref.id == "edge" else 32,
                    "center_y": 64.5 if row.center_ref.id == "edge" else 32,
                }
            )
    return {"drawables": rows}


def _captures(
    outputs: tuple[PreparedOsuScene, ...]
    | tuple[PreparedOsuScene, PreparedOsuScene, PreparedOsuScene],
) -> list[tuple[tuple[str, ...], tuple[tuple[object, ...]], list[int]]]:
    return [
        (output.lines, output.assets, output.bakes[0]["crop"])
        for output in outputs
        if output.scope_id is not None
    ]


@pytest.mark.parametrize("same_scene", [True, False], ids=["sampled-siblings", "unsampled-scene"])
def test_heavy_direct_prefix_preserves_capture_work_and_bytes(
    tmp_path: Path, same_scene: bool
) -> None:
    reference = _fixture(same_scene=False, unrelated_count=0)
    baseline, baseline_report = prepare_draw_set(
        reference,
        PROJECT,
        directory=tmp_path,
        allow_static_bake=True,
        sample=lambda scene_id, time: _frame(reference, scene_id, time),
    )
    held = _fixture(same_scene=same_scene, unrelated_count=40)
    calls = []

    def sample(scene_id: str, time: Fraction) -> JsonObject:
        frame = _frame(held, scene_id, time)
        calls.append((scene_id, time, len(frame["drawables"])))
        return frame

    outputs, report = prepare_draw_set(
        held, PROJECT, directory=tmp_path, allow_static_bake=True, sample=sample
    )
    extra_rows = 40 if same_scene else 0
    assert calls == [("shared", 0, extra_rows + 1), ("shared", 10, extra_rows + 2)]
    assert _captures(outputs) == _captures(baseline)
    assert len(outputs) == 4
    assert outputs[0].scope_id is None
    assert len({entry[1] for entry in _captures(outputs)}) == 2
    costs = report["estimated_costs"]
    assert (
        costs["raster_work_pixels_upper_bound"]
        == baseline_report["estimated_costs"]["raster_work_pixels_upper_bound"]
    )
    assert costs["native_active_rows"] == 3 + 2 * extra_rows
    assert costs["rendered_rows"] == 3
    assert costs["scope_visible_runs"] == 3
    assert costs["commands_upper_bound"] == sum(o.command_count for o in outputs)


@pytest.mark.parametrize(
    ("limit", "metric"),
    [
        ("MAX_BAKES", "static_bakes"),
        ("MAX_ASSET_PIXELS", "raster_asset_pixels_upper_bound"),
        ("MAX_BAKE_WORK", "raster_work_pixels_upper_bound"),
        ("MAX_DIRECT_COMMANDS", "commands_upper_bound"),
        ("MAX_ASSET_BYTES", "known_direct_asset_bytes"),
    ],
)
def test_mixed_slot_one_less_refuses_before_capture(
    tmp_path: Path, monkeypatch: MonkeyPatch, limit: str, metric: str
) -> None:
    held = _fixture(same_scene=True, unrelated_count=3)
    _, report = plan_draw_set(held, PROJECT, directory=tmp_path, allow_static_bake=True)
    assert report["ready"], report["issue"]
    measured = report["estimated_costs"][metric]
    assert measured > 0
    monkeypatch.setattr(draw_osu_bake, limit, measured - 1)
    with pytest.raises(DrawOsuUnsupported) as failure:
        prepare_draw_set(
            held,
            PROJECT,
            directory=tmp_path,
            allow_static_bake=True,
            sample=lambda *_: pytest.fail("sampled after one-less preflight"),
        )
    if limit == "MAX_ASSET_BYTES":
        message = str(failure.value)
        assert "output_index 0" in message
        assert "prefix0" in message


def test_second_sample_exception_releases_owned_sessions_and_retry_recaptures(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    docs = {}
    for name in ("back", "front"):
        docs[name] = _legacy([("border", "edge", "#ff0000", 0, 30)], name).draws[name].to_dict()
    held = validate_scene_set(docs)
    opens, closes, calls = [], [], Counter()

    class Session:
        def __init__(self: Self, scene: ValidatedDrawScene) -> None:
            self.name = scene.id
            opens.append(self.name)

        def sample(self: Self, time: Fraction) -> JsonObject:
            calls[self.name] += 1
            if self.name == "front" and calls[self.name] == 1:
                raise RuntimeError("injected cancellation")
            return _frame(held, self.name, time)

        def close(self: Self) -> None:
            closes.append(self.name)

    monkeypatch.setattr(draw_set_clip, "open_native", Session)
    with pytest.raises(RuntimeError, match="injected cancellation"):
        prepare_draw_set(held, PROJECT, directory=tmp_path, allow_static_bake=True)
    assert opens == ["back", "front"]
    assert closes == ["front", "back"]
    outputs, report = prepare_draw_set(held, PROJECT, directory=tmp_path, allow_static_bake=True)
    assert closes == ["front", "back"] * 2
    assert calls == {"back": 2, "front": 2}
    assert len(outputs) == report["estimated_costs"]["static_bakes"] == 1


def test_independent_captures_read_same_glyph_asset_once_each_and_charge_each_use(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from dataclasses import asdict, replace
    from pathlib import Path

    from beatwright.author import (
        Canvas,
        CanvasRect,
        Group,
        Image,
        Isolation,
        ReferenceText,
        Scene,
        Text,
        Transform,
        at_ms,
    )
    from beatwright.model.composition import ENCODED_PROFILE
    from beatwright.project import init_project
    from beatwright.project.assets import import_font
    from beatwright.render import composition_svg as draw_compositor_svg
    from beatwright.render.reference_text import prepare_reference_text

    init_project(tmp_path, "Repeated masks")
    font_path = Path(__file__).parent / "fixtures/fonts/dejavu/DejaVuSans.ttf"
    font = import_font(tmp_path, 0, "latin", font_path)["font"]["ref"]
    canvas = Canvas(960, 540)
    window = (at_ms(0), at_ms(30))
    word = Text(
        "word",
        window,
        text="jj",
        font=font,
        font_size=16,
        reference=ReferenceText(),
        transform=Transform(position=(40, 40)),
    )
    captured = tmp_path / ".cache" / "assets"
    captured.mkdir(parents=True, exist_ok=True)

    def resolve(request: ReferenceTextRequest) -> PreparedReferenceText:
        prepared = prepare_reference_text(tmp_path, request, {})
        for entry in prepared.captured_masks:
            (captured / f"{entry.asset.capture_sha256}.png").write_bytes(entry.data)
        return prepared

    proto = Scene("text", canvas, (word,), compositing_profile=ENCODED_PROFILE)
    run = proto.lower(reference_resolver=resolve).rects[0].text_run
    mask = run.masks[0]
    image = Image(
        "separate", window, 12, 12, mask.source_ref, transform=Transform(position=(40, 40))
    )

    def group(group_id: str, suffix: str) -> Group:
        return Group(
            group_id,
            window,
            (replace(word, id="word" + suffix), replace(image, id="image" + suffix)),
            isolation=Isolation(CanvasRect(0, 0, 960, 540), 0.5),
        )

    scene = Scene(
        "scene", canvas, (group("a", "a"), group("b", "b")), compositing_profile=ENCODED_PROFILE
    )
    draw = scene.lower(reference_resolver=resolve, asset_resolver=lambda _: mask)
    held = validate_scene_set({"scene": draw.to_dict()})
    project = {"canvas": {"width": 960, "height": 540}}
    sampled = []
    white = {"space": "encoded_srgb", "r": 1, "g": 1, "b": 1, "a": 1}

    def sample(scene_id: str, time: Fraction) -> JsonObject:
        sampled.append((scene_id, time))
        layers = []
        for row in draw.rects:
            layer = {
                "id": row.id,
                "kind": row.kind,
                "width": row.width,
                "height": row.height,
                "opacity": 1,
                "map": {"a": 1, "b": 0, "c": 0, "d": 1, "tx": 40, "ty": 40},
            }
            if row.text_run:
                layer.update(text_run=row.text_run.to_dict(), paints=[white])
            else:
                layer.update(asset=asdict(mask), color=white)
            layers.append(layer)
        return {
            "drawables": layers,
            "composition_profile": ENCODED_PROFILE,
            "passes": [{**p.to_dict(), "opacity": 0.5} for p in draw.composition.passes],
        }

    reads = []
    read_image = draw_compositor_svg.read_image

    def counted(directory: Path, descriptor: JsonObject) -> bytes:
        reads.append(descriptor["capture_sha256"])
        return read_image(directory, descriptor)

    monkeypatch.setattr(draw_compositor_svg, "read_image", counted)
    outputs, report = prepare_draw_set(
        held, project, directory=tmp_path, sample=sample, allow_static_bake=True
    )
    assert sampled == [("scene", 0)] * 2
    assert Counter(reads) == {asset.capture_sha256: 2 for asset in run.masks}
    costs = report["estimated_costs"]
    assert (costs["native_active_rows"], costs["rendered_rows"]) == (8, 4)
    assert (costs["native_active_passes"], costs["rendered_passes"]) == (4, 2)
    assert (costs["glyph_uses"], costs["image_uses"], costs["embedded_assets"]) == (
        4,
        2,
        2 * len(run.masks),
    )
    area = mask.pixel_width * mask.pixel_height
    assert costs["embedded_asset_pixels"] == 2 * run.mask_pixels
    assert costs["backend_decode_pixels_upper_bound"] == 2 * (area + run.draw_pixels)
    assert costs["static_bakes"] == sum(len(o.bakes) for o in outputs) == 2
    assert report["prepared_costs"]["asset_count"] == 1


def test_sample_cost_uses_first_run_start_for_half_open_sibling_activity(tmp_path: Path) -> None:
    held = _legacy(
        [
            ("before", "inner", "#00ff00", 0, 5),
            ("at_second_sample", "inner", "#00ff00", 10, 11),
            ("at_reused_run", "inner", "#00ff00", 20, 30),
            ("base", "edge", "#ff0000", 5, 30),
            ("flash", "edge", "#0000ff", 10, 20),
        ]
    )
    observed = []

    def sample(scene_id: str, time: Fraction) -> JsonObject:
        frame = _frame(held, scene_id, time)
        observed.append((time, [row["id"] for row in frame["drawables"]]))
        return frame

    _, report = prepare_draw_set(
        held, PROJECT, directory=tmp_path, allow_static_bake=True, sample=sample
    )
    assert observed == [(5, ["base"]), (10, ["at_second_sample", "base", "flash"])]
    costs = report["estimated_costs"]
    assert (costs["scope_scene_samples"], costs["scope_visible_runs"]) == (2, 3)
    assert (costs["native_active_rows"], costs["rendered_rows"]) == (4, 3)


def test_effective_pass_work_includes_collapsed_ancestry_and_excludes_visible_sibling_pass() -> (
    None
):
    from fractions import Fraction

    from beatwright.author import Canvas, CanvasRect, Group, Isolation, Rect, Scene, at_ms, srgb
    from beatwright.model.composition import ENCODED_PROFILE
    from beatwright.targets.osu.canvas import canvas_projection
    from beatwright.targets.osu.scene_plan import OsuScenePlan

    full = (at_ms(0), at_ms(30))
    bounds = Isolation(CanvasRect(0, 0, 127, 129), 0.5)

    def rect(name: str, window: tuple[Instant, Instant] = full) -> Rect:
        return Rect(name, window, 12, 12, srgb("#ff00ff"))

    inner = Group("inner", full, (rect("persistent"),), isolation=bounds)
    late = rect("late", (at_ms(10), at_ms(20)))
    outer = Group("outer", full, (late, inner), isolation=bounds)
    sibling = Group("sibling", full, (rect("unselected"),), isolation=bounds)
    doc = Scene("scene", Canvas(127, 129), (outer, sibling), compositing_profile=ENCODED_PROFILE)
    scene = validate_scene_set({"scene": doc.lower().to_dict()}).draws["scene"]
    plan = OsuScenePlan(scene, tuple(canvas_projection(PROJECT).items()), ())
    stage = 960 * 540
    for witness, end, selection, native_rows in ((0, 10, (1,), 2), (10, 20, (0, 1), 3)):
        scope = draw_set_clip.plan_canvas_scope(
            (plan,),
            allow_static_bake=True,
            selection=tuple((0, i) for i in selection),
            window=(Fraction(witness), Fraction(end)),
        )
        assert [p.source_path for p in scope.passes] == [("outer",), ("outer", "inner")]
        cost = scope.capture_cost
        assert (cost.native_active_rows, cost.rendered_rows) == (native_rows, len(selection))
        assert (cost.native_active_passes, cost.rendered_passes) == (3, 2)
        # Count two effective pass clips, the document clip and the fitted viewport.
        # The unrelated sibling never reaches the raster tree.
        assert cost.svg_layer_count == len(selection) + 4
        assert cost.pass_work_pixels > 0
        assert cost.svg_allocation_bytes >= 2 * stage * 4
        assert cost.peak_surface_pixels >= 3 * stage
