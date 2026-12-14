"""Reference authoring retains baseline-local layout, typed paint roots and old clip IDs."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest
from pytest import MonkeyPatch, TempPathFactory

from beatwright.author import (
    Canvas,
    CanvasRect,
    Clip,
    Curve,
    Group,
    Isolation,
    ReferenceText,
    Scene,
    Text,
    TextSpan,
    Transform,
    at_ms,
    curve,
    lms,
    ms,
    srgb,
    step,
)
from beatwright.model.composition import ENCODED_PROFILE
from beatwright.model.curves.values import Color
from beatwright.project import init_project
from beatwright.project.assets import import_font
from beatwright.render.outlines import ReferenceCaptureCost
from beatwright.render.reference_text import (
    PreparedReferenceText,
    ReferenceTextRequest,
    prepare_reference_text,
)
from beatwright.render.text_density import TextRasterTarget
from beatwright.runtime.scene import DrawScene
from test_author_text import FONT, _resolve


@pytest.fixture(scope="module")
def project(tmp_path_factory: TempPathFactory) -> tuple[Path, str]:
    directory = tmp_path_factory.mktemp("reference-author")
    init_project(directory, "Reference author")
    font = Path(__file__).parent / "fixtures/fonts/dejavu/DejaVuSans.ttf"
    return directory, import_font(directory, 0, "latin", font)["font"]["ref"]


def span(text: str, start: int, end: int, paint: Color | Curve) -> TextSpan:
    return TextSpan(hashlib.sha256(text.encode()).hexdigest(), start, end, paint)


def test_repeat_baseline_density_dense_paints(project: tuple[Path, str]) -> None:
    directory, font = project
    wording = "j j"
    color = curve(srgb("#ff0000", alpha=0.5), (step(lms(50), srgb("#00ffff")),))
    white_space = curve(srgb("#000000"), (step(lms(1), srgb("#ffffff")),))
    ref = ReferenceText(
        spans=tuple(
            span(wording, i, i + 1, v) for i, v in enumerate((color, white_space, replace(color)))
        )
    )
    text = Text(
        "leaf",
        (lms(0), lms(100)),
        text=wording,
        font=font,
        font_size=48,
        reference=ref,
        transform=Transform(position=(20, 30)),
        tint=srgb("#ff80ff"),
    )
    group = Group("parent", (lms(0), lms(100)), (text,), transform=Transform(scale=(3, 2)))
    clip = Clip(ms(100), (group,))
    scene = Scene(
        "demo",
        Canvas(128, 128),
        (clip.place(id="a", at=at_ms(10)), clip.place(id="b", at=at_ms(200))),
        compositing_profile=ENCODED_PROFILE,
    )
    prepared = []

    def resolve(request: ReferenceTextRequest) -> PreparedReferenceText:
        prepared.append(prepare_reference_text(directory, request, {}))
        return prepared[-1]

    draw = scene.lower(reference_resolver=resolve)
    (canvas,) = prepared
    target = TextRasterTarget.video(128, 128, 512, 512)
    video = scene.lower(reference_resolver=resolve, raster_target=target)
    assert len(prepared) == 2
    assert canvas.layout == prepared[1].layout and canvas.layout.left < 0
    assert (canvas.run.pixel_em, prepared[1].run.pixel_em) == (256, 1024)
    sampling = json.loads(prepared[1].source_json)["request"]["sampling"]
    assert (sampling["stretch"]["value"], sampling["requested_em"], sampling["achieved_em"]) == (
        3,
        576,
        1024,
    )
    assert sampling["target"] == target.to_dict()
    assert len(video.reference_sources["sources"]) == 1
    assert len(video.reference_sources["bindings"]) == 2
    for row, other, time in zip(draw.rects, video.rects, (20, 260), strict=True):
        assert (
            (row.width, row.height)
            == (other.width, other.height)
            == (canvas.layout.width, canvas.layout.height)
        )
        assert row.kind == "text" and row.text_run.active_slots == (1,)
        (paint,) = row.paint_refs
        frame = draw.program.prepare().at(time, outputs=(row.map_ref, paint))
        assert frame[row.map_ref.id].matrix.apply_point(0, 0) == (60, 60)
        c = frame[paint.id]
        assert (c.r, c.g, c.b, c.a) == ((1, 0, 0, 0.5) if time == 20 else (0, 128 / 255, 1, 1))


def test_empty_run_has_baseline_opacity_and_advance(project: tuple[Path, str]) -> None:
    directory, font = project
    leaf = Text(
        "empty",
        (at_ms(0), at_ms(1)),
        text=" \ufffc",
        font=font,
        opacity=0.25,
        transform=Transform(position=(3, 4)),
        reference=ReferenceText(),
    )
    scene = Scene("empty", Canvas(64, 64), (leaf,), compositing_profile=ENCODED_PROFILE)
    draw = scene.lower(reference_resolver=lambda r: prepare_reference_text(directory, r, {}))
    (row,) = draw.rects
    values = draw.program.prepare().at(0, outputs=(row.map_ref, row.opacity_ref))
    assert values[row.map_ref.id].matrix.apply_point(0, 0) == (3, 4)
    assert values[row.opacity_ref.id].value == 0.25
    assert row.text_run.capture == (0, 0, 1, 1) and row.paint_refs == ()
    assert row.width > 1 and row.height == 1
    assert row.id == "empty"


def test_wrong_scope_for_a_space_is_checked_without_resolving(project: tuple[Path, str]) -> None:
    _, font = project
    leaf = Text("leaf", (at_ms(0), at_ms(1)), text="A A", font=font, reference=ReferenceText())
    with pytest.raises(ValueError, match="explicit Scene"):
        Scene("no-profile", Canvas(64, 64), (leaf,))
    paint = curve(srgb("#ff0000"), (step(lms(0), srgb("#000000")),))
    with pytest.raises(TypeError, match=r"span paint.*same time scope"):
        replace(leaf, reference=ReferenceText(spans=(span("A A", 1, 2, paint),)))


def test_over_budget_demand_and_padded_capture_refuse_before_raster(
    project: tuple[Path, str], monkeypatch: MonkeyPatch
) -> None:
    from beatwright.render import outlines as reference_text

    directory, font = project
    monkeypatch.setattr(
        reference_text.resvg_py, "svg_to_bytes", lambda **kw: pytest.fail("rasterized")
    )

    def lower(wording: str, size: int) -> DrawScene:
        leaf = Text(
            "lyric",
            (at_ms(0), at_ms(1)),
            text=wording,
            font=font,
            font_size=size,
            reference=ReferenceText(),
        )
        return Scene("scene", Canvas(64, 64), (leaf,), compositing_profile=ENCODED_PROFILE).lower(
            reference_resolver=lambda request: prepare_reference_text(directory, request, {})
        )

    with pytest.raises(ValueError, match=r"lyric.*demand 2049 exceeds 2048"):
        lower("O", 2049)
    with pytest.raises(ValueError, match=r"lyric.*aggregate pixel budget \(\d+ > \d+\)"):
        lower("O" * 100, 512)


@pytest.mark.parametrize("profile", [None, ENCODED_PROFILE])
def test_clipped_text_placements_round_trip_with_stable_ids(profile: str | None) -> None:
    from beatwright.runtime.scene import validate_draw_scene

    leaf = Text("leaf", (lms(0), lms(100)), text="Hi", font_size=256, font=FONT)
    group = Group(
        "parent",
        (lms(0), lms(100)),
        (leaf,),
        tint=srgb("#ddffff") if profile else None,
        isolation=Isolation(CanvasRect(0, 0, 64, 64), 0.5) if profile else None,
    )
    clip = Clip(ms(100), (group,))
    scene = Scene(
        "legacy",
        Canvas(64, 64),
        (clip.place(id="a", at=at_ms(0)), clip.place(id="b", at=at_ms(150))),
        compositing_profile=profile,
    )
    lowered = scene.lower(text_resolver=_resolve)
    validated = validate_draw_scene(lowered.to_dict())
    assert validated.to_dict() == lowered.to_dict()
    assert [row.source_path for row in validated.rects] == [
        ("a", "parent", "leaf"),
        ("b", "parent", "leaf"),
    ]


def test_repeated_equal_paints_do_not_consume_slots_and_cost_precedes_pixels(
    project: tuple[Path, str], monkeypatch: MonkeyPatch
) -> None:
    from beatwright.render import outlines as reference_text

    directory, font = project
    wording = "j" * 18
    red = srgb("#dd0000")
    spans = tuple(span(wording, i, i + 1, replace(red)) for i in range(len(wording)))
    text = Text(
        "leaf", (at_ms(0), at_ms(1)), text=wording, font=font, reference=ReferenceText(spans=spans)
    )
    scene = Scene("budget", Canvas(64, 64), (text,), compositing_profile=ENCODED_PROFILE)
    monkeypatch.setattr(
        reference_text.resvg_py, "svg_to_bytes", lambda **kw: pytest.fail("rasterized")
    )

    def refuse(cost: ReferenceCaptureCost) -> None:
        assert cost.contributions == len(wording)
        assert cost.draw_pixels > 0 and cost.assembly_pixels > 0 and cost.outline_bytes > 0
        raise ValueError("work budget")

    with pytest.raises(ValueError, match=r"leaf.*work budget"):
        scene.lower(
            reference_resolver=lambda r: prepare_reference_text(directory, r, {}, admit_plan=refuse)
        )
    many = tuple(span(wording, i, i + 1, srgb(f"#{i:06x}")) for i in range(16))
    with pytest.raises(ValueError, match=r"leaf.*16 distinct paint"):
        replace(scene, items=(replace(text, reference=ReferenceText(spans=many)),)).lower(
            reference_resolver=lambda _: pytest.fail("resolved")
        )
