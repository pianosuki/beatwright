"""Source identity and geometry at the shaped-text to captured-image boundary."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import ImageFont

from beatwright.author import Canvas, PreparedText, Scene, Text, TextRequest, Transform, at_ms
from beatwright.model import JsonObject
from beatwright.render.text import prepare_text, reproduce_text_sources
from beatwright.runtime.scene import validate_draw_scene

FONT = Path(__file__).resolve().parents[1] / "examples/timed-lyrics/font/NotoSansCJKjp-Regular.otf"


@pytest.fixture
def imported_japanese(tmp_path: Path) -> str:
    data = FONT.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    imported = tmp_path / "assets" / "imported"
    imported.mkdir(parents=True)
    (imported / f"{digest}.otf").write_bytes(data)
    return f"sha256:{digest}"


def test_full_run_fallback_places_negative_bearing_and_descender(
    tmp_path: Path, imported_japanese: str
) -> None:
    wording = "j夜g"
    authored = Text(
        "lyric",
        (at_ms(0), at_ms(100)),
        text=wording,
        fallback_fonts=(imported_japanese,),
        font_size=128,
        direction="ltr",
        language="ja",
        transform=Transform(position=(25, 200), shear=(1, 0.5), scale=(2, 1)),
    )
    draw = Scene("baseline", Canvas(750, 750), (authored,)).lower(
        text_resolver=lambda request: prepare_text(tmp_path, request, {})
    )
    font = ImageFont.truetype(str(FONT), 256, layout_engine=ImageFont.Layout.RAQM)
    left, top, right, bottom = font.getbbox(wording, anchor="ls", direction="ltr", language="ja")
    assert left < 0 < bottom
    row = draw.rects[0]
    assert (row.width, row.height) == ((right - left) / 2, (bottom - top) / 2)
    matrix = draw.program.prepare().at(20, outputs=(row.map_ref,))[row.map_ref.id].matrix
    for x, y in ((left, top), (right, bottom), (0, 0)):
        local_x = x / 2 - (left + right) / 4
        local_y = y / 2 - (top + bottom) / 4
        assert matrix.apply_point(local_x, local_y) == pytest.approx(
            (25 + x + y / 2, 200 + x / 2 + 0.75 * y)
        )
    wire = json.loads(draw.dumps())
    source = wire["text_sources"]["records"][0]
    assert source["selected_font"] == imported_japanese
    assert source["font_sha256"] == imported_japanese[7:]
    assert source["drawable_id"] == row.id
    assert source["asset"] == wire["drawables"][0]["asset"]
    assert "text_sources" not in json.loads(wire["manifest"])
    reproduce_text_sources(tmp_path, wire["text_sources"], wire["drawables"], {})


def test_same_glyphs_do_not_erase_canonical_cue_wording(
    tmp_path: Path, imported_japanese: str
) -> None:
    text = Text("lyric", (at_ms(0), at_ms(2)), cue_text_id="line", font=imported_japanese)
    scene = Scene("same", Canvas(360, 180), (text,))

    def lower(wording: str) -> JsonObject:
        return scene.lower(
            text_resolver=lambda request: prepare_text(tmp_path, request, {"line": wording})
        ).to_dict()

    first, second = lower("か\u3099"), lower("が")
    assert first["drawables"] == second["drawables"]
    assert first["digest"] == second["digest"]
    assert first["text_sources"] != second["text_sources"]
    with pytest.raises(ValueError):
        reproduce_text_sources(tmp_path, first["text_sources"], first["drawables"], {"line": "が"})


def test_resolver_cannot_substitute_equivalent_spelling(
    tmp_path: Path, imported_japanese: str
) -> None:
    authored = Text("lyric", (at_ms(0), at_ms(2)), text="が", font=imported_japanese)
    scene = Scene("spelling", Canvas(360, 180), (authored,))
    with pytest.raises(ValueError):
        scene.lower(
            text_resolver=lambda request: prepare_text(
                tmp_path, replace(request, text="か\u3099"), {}
            )
        )


def test_resolver_cannot_move_baseline_away_from_prepared_crop(tmp_path: Path) -> None:
    authored = Text("lyric", (at_ms(0), at_ms(2)), text="jAg")

    def move_crop(request: TextRequest) -> PreparedText:
        expected = prepare_text(tmp_path, request, {})
        return replace(expected, center=(expected.center[0] + 5, expected.center[1] + 5))

    with pytest.raises(ValueError):
        Scene("moved", Canvas(360, 180), (authored,)).lower(text_resolver=move_crop)


def test_admission_rejects_self_inconsistent_source_geometry(tmp_path: Path) -> None:
    authored = Text("lyric", (at_ms(0), at_ms(2)), text="jAg")
    scene = Scene("source", Canvas(360, 180), (authored,)).lower(
        text_resolver=lambda request: prepare_text(tmp_path, request, {})
    )
    snapshot = scene.to_dict()
    snapshot["text_sources"]["records"][0]["center"][1] += 42
    with pytest.raises(ValueError):
        validate_draw_scene(snapshot)
