"""Exercise the captured reference text boundary independently of the frontend."""

from dataclasses import replace
from pathlib import Path

import pytest

from beatwright.author import Canvas, Rect, Scene, at_ms
from beatwright.compiler.config import configure_scenes
from beatwright.compiler.registry import CodeRegistry, _preflight_draw_scenes
from beatwright.project import init_project
from beatwright.project.assets import import_font
from beatwright.render.images import read_image
from beatwright.render.text_density import TextRasterTarget

FONT = Path(__file__).parent / "fixtures/fonts/dejavu/DejaVuSans.ttf"
SCENE = """from beatwright.author import Canvas, ReferenceText, Scene, Text, at_ms
from beatwright.model.composition import ENCODED_PROFILE
from beatwright.render.text_density import TextRasterTarget

def build(ctx):
    window = at_ms(0), at_ms(250)
    scene = Scene("title", Canvas(960, 540), (
        Text("title", window, text="Ink", font=ctx.font("latin"), reference=ReferenceText()),
    ), compositing_profile=ENCODED_PROFILE)
"""


@pytest.mark.parametrize("version", [1, 2])
def test_preflight_preserves_legacy_rectangle_scenes(version: int) -> None:
    rects = [Rect("a", (at_ms(0), at_ms(100)), 20, 10, "#112233")]
    if version == 2:
        rects.append(Rect("b", (at_ms(10), at_ms(100)), 20, 10, "#112233"))
    draw = Scene("shapes", Canvas(960, 540), tuple(rects)).lower()
    if version == 1:
        draw = replace(draw, version=1, rects=(replace(draw.rects[0], exact_window=None),))
    snapshot = draw.to_dict()
    assert snapshot["version"] == version
    assert _preflight_draw_scenes({"main": snapshot}) == {"main": snapshot}


def test_refused_generation_preserves_leased_masks(tmp_path: Path) -> None:
    init_project(tmp_path, "Boundary")
    import_font(tmp_path, 0, "latin", FONT)
    path = tmp_path / "scenes/main.py"
    path.write_text(SCENE + "    return scene\n")
    configure_scenes(tmp_path, 1, ("scenes.main",), ("scenes",))
    registry = CodeRegistry(
        tmp_path, raster_target=lambda _: TextRasterTarget.video(960, 540, 1920, 1080)
    )
    registry.refresh()
    assert not registry.errors
    held = registry.acquire()
    snapshot = held.scenes()["scenes/main.py"]
    mask = snapshot["drawables"][0]["text_run"]["masks"][0]
    before = read_image(held.root, mask)
    assert before.startswith(b"\x89PNG")
    assert "reference_sources" not in held.preview_scenes()[0]
    path.write_text(
        SCENE + "    return scene.lower(reference_resolver=ctx.resolve_reference_text)\n"
    )
    registry.refresh()
    assert "must return beatwright.author.Scene" in registry.errors["scenes.main"]["message"]
    assert registry.acquire() is held
    assert read_image(held.root, mask) == before


def test_identical_cues_bind_distinct_sources_and_replay_against_held_words(tmp_path: Path) -> None:
    from beatwright.author import ReferenceText, Text
    from beatwright.compiler.worker import CodeContext, stage_reference_scene_set
    from beatwright.model.composition import ENCODED_PROFILE
    from beatwright.project import load_project
    from beatwright.render.reference_sources import (
        reproduce_reference_sources,
        validate_reference_sources,
    )

    init_project(tmp_path, "Source bindings")
    font = import_font(tmp_path, 0, "latin", FONT)["font"]["ref"]
    project, lyrics = load_project(tmp_path)
    words = {"first": "Ink", "second": "Ink"}
    lyrics["phrases"] = [
        {
            "words": [
                {"id": key, "text": text, "onset_ms": 0, "release_ms": 250}
                for key, text in words.items()
            ]
        }
    ]
    ctx = CodeContext(project, lyrics, tmp_path)
    scene = Scene(
        "title",
        Canvas(960, 540),
        tuple(
            Text(key, (at_ms(0), at_ms(250)), cue_text_id=key, font=font, reference=ReferenceText())
            for key in words
        ),
        compositing_profile=ENCODED_PROFILE,
    )
    raw = ctx.lower(scene)
    sidecar, rows = raw["reference_sources"], raw["drawables"]
    assert len(sidecar["sources"]) == 2
    assert rows[0]["text_run"] == rows[1]["text_run"]
    assert raw["layout_dependencies"] == words
    assert len(list((tmp_path / ".cache/assets").glob("*.png"))) == 0
    held = tuple(ctx.reference_pool.records.values())
    assert all(a is b for a, b in zip(held[0].captured_masks, held[1].captured_masks, strict=True))
    assert ctx.reference_pool.png_bytes == sum(len(m.data) for m in held[0].captured_masks)
    stage_reference_scene_set(tmp_path, (raw,), held)
    with pytest.raises(ValueError, match="missing bindings"):
        validate_reference_sources(dict(sidecar, bindings=sidecar["bindings"][:1]), rows)
    with pytest.raises(ValueError, match="wording"):
        reproduce_reference_sources(tmp_path, sidecar, rows, {**words, "second": "Inc"})
    records = reproduce_reference_sources(tmp_path, sidecar, rows, words)
    assert records[0].source_sha256 != records[1].source_sha256
    assert all(
        a is b for a, b in zip(records[0].captured_masks, records[1].captured_masks, strict=True)
    )
