"""Text preparation preserves source identity and captured baseline geometry."""

from __future__ import annotations

import copy
import json
from dataclasses import asdict
from pathlib import Path

import pytest
from pytest import MonkeyPatch

from beatwright.author import Canvas, Clip, Scene, Text, TextRequest, at_ms, lms, ms
from beatwright.compiler.worker import CodeContext
from beatwright.model import JsonObject
from beatwright.project import init_project, load_project
from beatwright.project.assets import import_font
from beatwright.render.text import prepare_text, reproduce_text_sources
from beatwright.render.typography import _unscoped_font_bytes, font_selection_scope
from beatwright.runtime.scene import DrawSceneError, validate_draw_scene

FONT = Path(__file__).resolve().parents[1] / "examples/timed-lyrics/font/NotoSansCJKjp-Regular.otf"


def setup(tmp_path: Path) -> tuple[Path, str, JsonObject, JsonObject]:
    directory = tmp_path / "日本語 project"
    init_project(directory, "Text")
    ref = import_font(directory, 0, "japanese", FONT)["font"]["ref"]
    project, lyrics = load_project(directory)
    return directory, ref, project, lyrics


def request(ref: str, text: str = "j夜g") -> TextRequest:
    return TextRequest(text, None, ref, 48, "ltr", "ja", ())


def test_preparation_source_exact_wording_and_logical_baseline(tmp_path: Path) -> None:
    directory, ref, _, _ = setup(tmp_path)
    with font_selection_scope():
        first = prepare_text(directory, request(ref), {})
        reproduced = prepare_text(directory, request(ref), {}, publish=False)
        assert reproduced == first
        source = json.loads(first.source_json)
        assert source["font_sha256"] == ref[7:]
        assert source["reference_bounds"]["left"] < 0
        assert source["reference_bounds"]["top"] < 0
        assert source["reference_bounds"]["top"] + source["reference_bounds"]["height"] > 0
        assert first.width == source["reference_bounds"]["width"] * 48 / 256
        assert (
            first.center[1]
            == (source["reference_bounds"]["top"] + source["reference_bounds"]["height"] / 2)
            * 48
            / 256
        )
        a = prepare_text(directory, request(ref, "がA、夜。"), {})
        b = prepare_text(directory, request(ref, "か\u3099A、夜。"), {})
        assert a.asset == b.asset
        assert a.source_json != b.source_json


def test_reusable_cue_text_metadata_roundtrip_and_inspection(tmp_path: Path) -> None:
    directory, ref, project, lyrics = setup(tmp_path)
    lyrics["phrases"] = [
        {"words": [{"id": "verse/1", "text": "j夜g", "onset_ms": 0, "release_ms": 250}]}
    ]
    context = CodeContext(project, lyrics, directory)
    clip = Clip(
        ms(100), (Text("line", (lms(0), lms(100)), cue_text_id="verse/1", font=ref, language="ja"),)
    )
    scene = Scene(
        "text",
        Canvas(960, 540),
        (clip.place(id="a", at=at_ms(0)), clip.place(id="b", at=at_ms(150))),
    )
    raw = context.lower(scene)
    assert context.layout_dependencies == {"verse/1": "j夜g"}
    assert len(context._draw_text) == 1
    assert len(raw["text_sources"]["records"]) == 2
    assert [row["source_path"] for row in raw["drawables"]] == [["a", "line"], ["b", "line"]]
    assert validate_draw_scene(raw).to_dict() == raw
    cache = reproduce_text_sources(directory, raw["text_sources"], raw["drawables"], context._words)
    assert len(cache) == 1
    from beatwright.render.frames import inspect_draw_element

    inspected = inspect_draw_element(
        raw, raw["drawables"][0]["id"], {"time_ms": 125, "drawables": []}
    )
    assert inspected["text_source"]["wording"] == "j夜g"
    assert inspected["active"] is False


def test_parent_reproduction_refuses_forged_source_and_never_repairs_png(tmp_path: Path) -> None:
    directory, ref, _, _ = setup(tmp_path)
    prep = prepare_text(directory, request(ref), {})
    draw = (
        Scene(
            "text",
            Canvas(960, 540),
            (
                Text(
                    "t",
                    (at_ms(0), at_ms(100)),
                    text="j夜g",
                    font=ref,
                    direction="ltr",
                    language="ja",
                ),
            ),
        )
        .lower(text_resolver=lambda _: prep)
        .to_dict()
    )
    forged = copy.deepcopy(draw["text_sources"])
    forged["records"][0]["wording"] = "別の言葉"
    with pytest.raises(ValueError, match="differs"):
        reproduce_text_sources(directory, forged, draw["drawables"], {})
    path = directory / ".cache/assets" / f"{prep.asset.capture_sha256}.png"
    path.write_bytes(b"damaged")
    with pytest.raises(FileNotFoundError, match="modified"):
        reproduce_text_sources(directory, draw["text_sources"], draw["drawables"], {})
    assert path.read_bytes() == b"damaged"
    broken = copy.deepcopy(draw)
    broken["text_sources"]["records"][0]["asset"]["pixel_width"] += 1
    with pytest.raises(DrawSceneError, match="geometry"):
        validate_draw_scene(broken)


def test_scoped_font_preparation_does_not_fill_process_path_cache(tmp_path: Path) -> None:
    directory, ref, _, _ = setup(tmp_path)
    before = _unscoped_font_bytes.cache_info()
    with font_selection_scope():
        prepare_text(directory, request(ref), {})
    after = _unscoped_font_bytes.cache_info()
    # renderer_signature may load the built-in default here. Keep captured
    # fonts out of the process-wide fallback cache.
    assert after.currsize == before.currsize


def test_resolver_metadata_cannot_change_author_request_or_baseline(tmp_path: Path) -> None:
    from dataclasses import replace

    directory, ref, _, _ = setup(tmp_path)
    prep = prepare_text(directory, request(ref), {})
    text = Text("t", (at_ms(0), at_ms(100)), text="j夜g", font=ref, language="ja", direction="ltr")
    for invalid in (
        replace(prep, center=(0, 0)),
        prepare_text(directory, request(ref, "夜空"), {}),
    ):
        with pytest.raises(ValueError, match="differs"):
            Scene("text", Canvas(960, 540), (text,)).lower(
                text_resolver=lambda _, value=invalid: value
            )
    assert asdict(prep.asset)["pixel_width"] > 0


def test_unsupported_font_diagnostic_reports_missing_codepoints(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from beatwright.render import text as draw_text

    fallback = "sha256:" + "b" * 64
    monkeypatch.setattr(
        draw_text,
        "select_text_font",
        lambda *_args, **_kwargs: {
            "supported": False,
            "fonts": [
                {"font_ref": "sha256:" + "a" * 64, "missing": ["U+591C", "U+3042"]},
                {"font_ref": fallback, "missing": ["U+3042"]},
            ],
        },
    )
    request = TextRequest("夜あ", None, "sha256:" + "a" * 64, 48, "auto", None, (fallback,))
    with pytest.raises(ValueError, match="No chosen font covers") as raised:
        prepare_text(tmp_path, request, {})
    assert "U+591C" in str(raised.value)
    assert "U+3042" in str(raised.value)
    assert fallback in str(raised.value)


def test_outline_text_rasterizes_the_stroke_ring(tmp_path: Path) -> None:
    from dataclasses import replace

    from PIL import Image

    directory, ref, _, _ = setup(tmp_path)
    filled = prepare_text(directory, request(ref, "O"), {})
    ring = prepare_text(directory, replace(request(ref, "O"), outline=0.06), {})
    assert ring.asset != filled.asset
    assert json.loads(ring.source_json)["request"]["outline"] == 0.06
    with Image.open(directory / ".cache" / "assets" / f"{ring.asset.capture_sha256}.png") as opened:
        mask = opened.convert("RGBA").getchannel("A")
    assert mask.getbbox() is not None
    assert mask.getpixel((mask.width // 2, mask.height // 2)) == 0
    assert mask.getextrema()[1] == 255


def test_explicit_raster_em_keeps_logical_size_and_lowers_pixels(tmp_path: Path) -> None:
    directory, ref, _, _ = setup(tmp_path)
    default = prepare_text(directory, request(ref, "O"), {})
    small = prepare_text(
        directory, TextRequest("O", None, ref, 48, "ltr", "ja", (), raster_em=64), {}
    )
    assert small.width == default.width
    assert small.height == default.height
    assert small.asset.pixel_width < default.asset.pixel_width
    assert small.asset.pixel_height < default.asset.pixel_height
