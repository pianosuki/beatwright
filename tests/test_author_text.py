"""Author text uses the affine image graph with baseline-local geometry."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError, replace

import pytest

from beatwright.author import (
    Canvas,
    Clip,
    Group,
    PreparedText,
    Scene,
    Text,
    TextRequest,
    Transform,
    at_ms,
    curve,
    deg,
    lms,
    ms,
    step,
    tween,
)
from beatwright.model import JsonObject
from beatwright.runtime.scene import ImageAsset

FONT = "sha256:" + "a" * 64
IMAGE = "sha256:" + "b" * 64


def _text(id: str = "title", **kwargs: object) -> Text:
    kwargs.setdefault("text", "Hello")
    kwargs.setdefault("font", FONT)
    kwargs.setdefault("font_size", 256)
    return Text(id, (at_ms(0), at_ms(100)), **kwargs)


def _resolve(request: TextRequest) -> PreparedText:
    asset = ImageAsset(IMAGE, "c" * 64, 40, 20)
    source = {
        "version": 1,
        "request": {
            "text": request.text,
            "cue_text_id": request.cue_text_id,
            "font": request.font,
            "font_size": request.font_size,
            "direction": request.direction,
            "language": request.language,
            "fallback_fonts": list(request.fallback_fonts),
        },
        "wording": request.text or "Cue wording",
        "selected_font": FONT,
        "font_sha256": "a" * 64,
        "renderer": {"test": 1},
        "reference_bounds": {"left": -2, "top": -15, "width": 40, "height": 20, "advance": 42},
        "raster": {"raster_em": 48, "pixel_width": 40, "pixel_height": 20, "requested_height": 20},
        "asset": {
            "source_ref": asset.source_ref,
            "capture_sha256": asset.capture_sha256,
            "pixel_width": asset.pixel_width,
            "pixel_height": asset.pixel_height,
        },
        "width": 40,
        "height": 20,
        "center": [18, -5],
    }
    return PreparedText(
        asset,
        40,
        20,
        (18, -5),
        json.dumps(source, sort_keys=True, ensure_ascii=False, separators=(",", ":")),
    )


def test_text_input_is_strict_and_frozen() -> None:
    assert _text().request().text == "Hello"
    with pytest.raises(FrozenInstanceError):
        _text().font_size = 36
    for kwargs in ({"text": None}, {"cue_text_id": "cue"}):
        with pytest.raises(ValueError, match="exactly one"):
            _text(**kwargs)
    for literal in ("", "   ", "one\ntwo", "one\u2028two", "x" * 2049):
        with pytest.raises(ValueError, match="single-line"):
            Text("t", (at_ms(0), at_ms(1)), text=literal)
    with pytest.raises(ValueError, match="sha256"):
        _text(font="Arial")
    with pytest.raises(ValueError, match="sha256"):
        _text(fallback_fonts=("Arial",))
    with pytest.raises(ValueError, match="direction"):
        _text(direction="up")
    with pytest.raises(ValueError, match="positive"):
        _text(font_size=0)
    with pytest.raises(ValueError, match="BCP 47"):
        _text(language="invalid language")
    with pytest.raises(ValueError, match="unique"):
        _text(fallback_fonts=(FONT, FONT))
    request = TextRequest("Hello", None, FONT, 48, "auto", None, [FONT])
    assert request.fallback_fonts == (FONT,)
    assert hash(request)
    assert (
        Text("cue", (at_ms(0), at_ms(1)), cue_text_id="verse/1").request().cue_text_id == "verse/1"
    )


def test_baseline_center_translation_follows_author_map_and_pivot() -> None:
    text = _text(transform=Transform(position=(100, 70), pivot=(5, 0), rotation=deg(90)))
    draw = Scene("word", Canvas(320, 180), (text,)).lower(text_resolver=_resolve)
    assert draw.version == 3
    row = draw.rects[0]
    assert (row.kind, row.width, row.height, row.asset.source_ref) == ("image", 40, 20, IMAGE)
    transform = draw.program.prepare().at(50, outputs=(row.map_ref,))[row.map_ref.id]
    assert transform.matrix.apply_point(0, 0) == pytest.approx((110, 83))
    assert transform.matrix.apply_point(-20, -10) == pytest.approx((120, 63))
    source = json.loads(draw.text_sources[0])
    assert source["drawable_id"] == row.id
    assert source["center"] == [18, -5]


def test_repeated_clip_uses_one_shaping_request_and_distinct_rows() -> None:
    leaf = Text(
        "leaf",
        (lms(0), lms(100)),
        cue_text_id="cue/1",
        font=FONT,
        font_size=256,
        transform=Transform(position=curve((0, 0), (tween(lms(0), lms(100), (0, 0), (20, 0)),))),
    )
    clip = Clip(ms(100), (leaf,))
    scene = Scene(
        "repeat",
        Canvas(320, 180),
        (clip.place(id="one", at=at_ms(100)), clip.place(id="two", at=at_ms(300))),
    )
    calls = []

    def resolve(request: TextRequest) -> PreparedText:
        calls.append(request)
        return _resolve(request)

    draw = scene.lower(text_resolver=resolve)
    assert len(calls) == 1
    assert [row.exact_window for row in draw.rects] == [(100, 200), (300, 400)]
    assert [json.loads(record)["drawable_id"] for record in draw.text_sources] == [
        row.id for row in draw.rects
    ]
    for row, time in zip(draw.rects, (150, 350), strict=True):
        transform = draw.program.prepare().at(time, outputs=(row.map_ref,))[row.map_ref.id]
        assert transform.matrix.apply_point(0, 0) == pytest.approx((28, -5))


def test_text_in_group_inherits_visibility_opacity_and_conflicts() -> None:
    leaf = Text("leaf", (at_ms(0), at_ms(100)), text="Hi", font=FONT, font_size=256, opacity=0.5)
    group = Group("g", (at_ms(20), at_ms(80)), (leaf,), opacity=0.5)
    draw = Scene("group", Canvas(320, 180), (group,)).lower(text_resolver=_resolve)
    row = draw.rects[0]
    assert row.exact_window == (20, 80)
    assert (
        draw.program.prepare().at(50, outputs=(row.opacity_ref,))[row.opacity_ref.id].value == 0.25
    )
    disagree = curve(0, (tween(at_ms(0), at_ms(30), 0, 1), step(at_ms(20), 0)))
    hidden = Group(
        "g",
        (at_ms(110), at_ms(120)),
        (Text("leaf", (at_ms(0), at_ms(100)), text="Hi", opacity=disagree),),
    )
    with pytest.raises(ValueError, match=r"leaf.*opacity.*Overlapping"):
        Scene("hidden", Canvas(320, 180), (hidden,)).lower(text_resolver=_resolve)


def test_resolver_is_required_and_prepared_shape_is_checked() -> None:
    scene = Scene("word", Canvas(320, 180), (_text(),))
    with pytest.raises(ValueError, match="text resolver"):
        scene.lower()
    with pytest.raises(ValueError, match="invalid prepared text"):
        scene.lower(text_resolver=lambda _: object())
    with pytest.raises(ValueError, match="nonpositive width"):
        scene.lower(
            text_resolver=lambda request: PreparedText(_resolve(request).asset, 0, 20, (0, 0), "{}")
        )

    def altered(request: TextRequest, field: str, value: JsonObject | list[int]) -> PreparedText:
        prepared = _resolve(request)
        source = json.loads(prepared.source_json)
        source[field] = value
        return replace(
            prepared,
            source_json=json.dumps(
                source, sort_keys=True, ensure_ascii=False, separators=(",", ":")
            ),
        )

    with pytest.raises(ValueError, match="authored request"):
        scene.lower(text_resolver=lambda request: altered(request, "request", {"text": "other"}))
    with pytest.raises(ValueError, match="prepared geometry"):
        scene.lower(text_resolver=lambda request: altered(request, "center", [99, 99]))


def test_preparation_error_names_original_clip_group_instance_and_keeps_cause() -> None:
    leaf = Text("line / 夜", (lms(0), lms(100)), text="夜", font=FONT)
    group = Group("arm", (lms(0), lms(100)), (leaf,))
    clip = Clip(ms(100), (group,))
    scene = Scene(
        "nested",
        Canvas(320, 180),
        (clip.place(id="take / 1", at=at_ms(200)),),
    )

    def fail(_request: TextRequest) -> None:
        raise RuntimeError("shaper failed")

    with pytest.raises(ValueError) as raised:
        scene.lower(text_resolver=fail)
    assert "('take / 1', 'arm', 'line / 夜')" in str(raised.value)
    assert "shaper failed" in str(raised.value)
    assert type(raised.value.__cause__) is RuntimeError


def test_text_outline_is_a_bounded_fraction_of_the_font_size() -> None:
    assert _text(outline=0.05).request().outline == 0.05
    for value in (-0.01, 0.11):
        with pytest.raises(ValueError, match=r"0\.\.0\.1"):
            _text(outline=value)


def test_native_text_density_uses_the_authored_size_raster() -> None:
    captured: list[TextRequest] = []

    def resolve(request: TextRequest) -> PreparedText:
        captured.append(request)
        return _resolve(request)

    from beatwright.model.text import TextRasterTarget

    target = TextRasterTarget.canvas(960, 540)
    Scene("text", Canvas(960, 540), (_text(density="native"),)).lower(
        text_resolver=resolve, raster_target=target
    )
    assert captured[0].sampling is None
    assert _text().density == "target"
    with pytest.raises(ValueError, match=r"target.*native"):
        _text(density="screen")


def test_text_raster_scale_sets_an_explicit_em() -> None:
    assert _text(raster_scale=2.0).request().raster_em == 512
    assert _text().request().raster_em is None
    with pytest.raises(ValueError, match="nonnegative"):
        _text(raster_scale=-1.0)
