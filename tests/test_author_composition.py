"""Composition authoring keeps paint, inherited opacity and pass opacity distinct."""

from __future__ import annotations

import copy
import hashlib
import json

import pytest

from beatwright.author import (
    Canvas,
    CanvasRect,
    Clip,
    Group,
    Isolation,
    Rect,
    Scene,
    Transform,
    _signature,
    at_ms,
    curve,
    lms,
    ms,
    srgb,
    step,
    tween,
)
from beatwright.model.composition import (
    ENCODED_PROFILE,
    composition_roots,
    pass_identity,
    surface_admission,
)
from beatwright.model.ir.signals import Ref
from beatwright.runtime.scene import validate_draw_scene


def scene(*, isolated: bool = True, inherited: float = 1) -> Scene:
    leaf = Rect(
        "box",
        (lms(0), lms(100)),
        20,
        20,
        curve(srgb("#ff0000"), (step(lms(50), srgb("#0000ff")),)),
        transform=Transform(position=(30, 30)),
        tint=srgb("#80ffff"),
    )
    group = Group(
        "rig",
        (lms(0), lms(100)),
        (leaf,),
        opacity=inherited,
        tint=srgb("#80ffff"),
        isolation=Isolation(CanvasRect(0, 0, 80, 80), 0.5) if isolated else None,
    )
    clip = Clip(ms(100), (group,))
    return Scene(
        "callout",
        Canvas(100, 100),
        (clip.place(id="a", at=at_ms(10)), clip.place(id="b", at=at_ms(200))),
        compositing_profile=ENCODED_PROFILE,
    )


def test_profile_is_explicit_and_tint_is_rgb_only() -> None:
    item = Rect("a", (at_ms(0), at_ms(100)), 1, 1, srgb("#ff0000"))
    with pytest.raises(ValueError, match="explicit Scene"):
        Scene("missing", Canvas(100, 100), (item,))
    with pytest.raises(ValueError, match="linear-light"):
        Scene("linear", Canvas(100, 100), (item,), compositing_profile="linear_srgb_source_over_v1")
    with pytest.raises(ValueError, match="RGB only"):
        Rect("bad", (at_ms(0), at_ms(100)), 1, 1, "#ffffff", tint=srgb("#ffffff", alpha=0.5))
    with pytest.raises(TypeError, match="same time scope"):
        Group(
            "bad",
            (at_ms(0), at_ms(100)),
            (),
            isolation=Isolation(
                CanvasRect(0, 0, 50, 50), curve(1, (tween(lms(0), lms(100), 1, 0),))
            ),
        )


def test_repeat_paint_roots_and_pass_opacity_do_not_fade_children() -> None:
    d = scene(inherited=0.75).lower()
    wire = d.to_dict()
    assert wire["version"] == 4
    assert validate_draw_scene(wire).to_dict() == wire
    assert [(p.first, p.end) for p in d.composition.passes] == [(0, 1), (1, 2)]
    assert wire["outputs"] == list(composition_roots(d.rects, d.composition.passes))
    for i, t in ((0, 25), (1, 215)):
        r, p = d.rects[i], d.composition.passes[i]
        refs = tuple(Ref(x) for x in composition_roots(d.rects, d.composition.passes, [i]))
        values = d.program.prepare().at(t, outputs=refs)
        assert values[r.opacity_ref.id].value == 0.75
        assert values[p.opacity_ref.id].value == 0.5
        color = values[r.color_ref.id]
        assert color.r == (128 / 255) * (128 / 255)
        assert (color.g, color.b, color.a) == (0, 0, 1)
    assert (
        d.program.prepare().at(60, outputs=(d.rects[0].color_ref,))[d.rects[0].color_ref.id].b == 1
    )


def test_legacy_definition_hashes_omit_new_empty_fields() -> None:
    item = Rect("a", (lms(0), lms(100)), 5, 5, "#ffffff")
    group = Group("g", (lms(0), lms(100)), (item,))
    fields = _signature(group)["fields"]
    assert set(fields) == {"id", "during", "nodes", "transform", "opacity", "order"}
    assert set(fields["nodes"][0]["fields"]) == {
        "id",
        "during",
        "width",
        "height",
        "fill",
        "transform",
        "opacity",
        "order",
    }
    clip = Clip(ms(100), (group,))
    legacy = Scene("old", Canvas(100, 100), (clip.place(id="p", at=at_ms(0)),)).lower().to_dict()
    assert legacy["version"] == 3
    assert "composition" not in legacy
    assert all("color_ref" not in r for r in legacy["drawables"])


def test_manifest_binds_pass_topology_and_refuses_forged_ranges() -> None:
    raw = scene().lower().to_dict()
    changed = copy.deepcopy(raw)
    changed["composition"]["passes"][0]["end"] = 2
    semantic = {k: v for k, v in changed.items() if k not in {"plan", "manifest", "digest"}}
    changed["manifest"] = json.dumps(
        semantic, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    changed["digest"] = hashlib.sha256(changed["manifest"].encode()).hexdigest()
    with pytest.raises(ValueError, match="descendants"):
        validate_draw_scene(changed)
    assert pass_identity(("a_1_61_1_62",)) != pass_identity(("a", "b"))


def test_admission_counts_overlapping_stack_and_clips_empty_passes() -> None:
    passes = [
        {"first": 0, "end": 2, "bounds": {"x": 0, "y": 0, "width": 100, "height": 100}},
        {"first": 0, "end": 1, "bounds": {"x": 10, "y": 10, "width": 50, "height": 50}},
    ]
    assert surface_admission(100, 100, passes) == {"peak_pixels": 22500, "work_pixels": 12500}
    passes[0]["bounds"]["x"] = 1000
    assert surface_admission(100, 100, passes) == {"peak_pixels": 10000, "work_pixels": 0}
    with pytest.raises(ValueError, match="live surfaces"):
        surface_admission(
            4096,
            4096,
            [{"first": 0, "end": 1, "bounds": {"x": 0, "y": 0, "width": 4096, "height": 4096}}],
        )
