"""Target preparation changes sampling while preserving authored layout and clocks."""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest
from pytest import MonkeyPatch

from beatwright.author import Canvas, Group, Scene, Text, Transform, at_ms, curve, deg, tween
from beatwright.render.text import prepare_text, reproduce_text_sources
from beatwright.render.text_density import TextRasterTarget
from beatwright.render.typography import TextRaster, font_selection_scope
from beatwright.runtime.scene import validate_draw_scene
from test_draw_text import request, setup


def _scene(ref: str) -> Scene:
    return Scene(
        "density",
        Canvas(960, 540),
        (
            Group(
                "rig",
                (at_ms(0), at_ms(100)),
                (
                    Text(
                        "lyric",
                        (at_ms(0), at_ms(100)),
                        text="jg",
                        font=ref,
                        font_size=128,
                        transform=Transform(rotation=deg(25)),
                    ),
                ),
                transform=Transform(
                    scale=curve((1, 1), (tween(at_ms(0), at_ms(100), (1, 1), (2, 0.5)),))
                ),
            ),
        ),
    )


def test_target_changes_density_but_not_baseline_layout_or_timing(tmp_path: Path) -> None:
    directory, ref, _, _ = setup(tmp_path)
    scene = _scene(ref)
    targets = [TextRasterTarget.canvas(960, 540), TextRasterTarget.video(960, 540, 3840, 2160)]
    with font_selection_scope():
        prepared = [
            scene.lower(raster_target=t, text_resolver=lambda r: prepare_text(directory, r, {}))
            for t in targets
        ]
        draws = [d.to_dict() for d in prepared]
        low, high = [d["text_sources"]["records"][0] for d in draws]
        assert [r["raster"]["raster_em"] for r in (low, high)] == [256, 1024]
        assert low["asset"] != high["asset"]
        for key in ("reference_bounds", "request"):
            assert low[key] == high[key]
        anchors = []
        for d, source in zip(prepared, (low, high), strict=True):
            matrix = (
                d.program.prepare()
                .at(50, outputs=(d.rects[0].map_ref,))[d.rects[0].map_ref.id]
                .matrix
            )
            cx, cy = source["center"]
            bounds = source["reference_bounds"]
            points = [(0, 0)] + [
                (x * 0.5, y * 0.5)
                for x in (bounds["left"], bounds["left"] + bounds["width"])
                for y in (bounds["top"], bounds["top"] + bounds["height"])
            ]
            anchors.append([matrix.apply_point(x - cx, y - cy) for x, y in points])
        for a, b in zip(*anchors, strict=True):
            assert a == pytest.approx(b, abs=1e-12)
        assert draws[0]["digest"] != draws[1]["digest"]
        for d, target in zip(draws, targets, strict=True):
            assert validate_draw_scene(d).to_dict() == d
            reproduce_text_sources(directory, d["text_sources"], d["drawables"], {}, target=target)
        with pytest.raises(ValueError, match="target differs"):
            reproduce_text_sources(
                directory, draws[1]["text_sources"], draws[1]["drawables"], {}, target=targets[0]
            )


def test_same_bucket_different_size_and_cue_share_one_raster(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from beatwright.render import typography
    from beatwright.render.text_density import StretchBound, TextSampling

    directory, ref, _, _ = setup(tmp_path)
    count = []
    original = typography.text_raster_registered

    def capture(*args: object, **kwargs: object) -> TextRaster:
        count.append(kwargs["raster_em"])
        return original(*args, **kwargs)

    monkeypatch.setattr(typography, "text_raster_registered", capture)
    sampling = TextSampling(TextRasterTarget.canvas(960, 540), StretchBound())
    first = replace(request(ref, "jg"), sampling=sampling)
    second = replace(first, font_size=96, text=None, cue_text_id="cue/2")
    cache = {}
    with font_selection_scope():
        a = prepare_text(directory, first, {}, glyph_cache=cache)
        b = prepare_text(directory, second, {"cue/2": "jg"}, glyph_cache=cache)
    assert count == [256]
    assert a.asset == b.asset
    assert a.width * 2 == b.width
    assert a.source_json != b.source_json


def test_density_metadata_forgery_refuses_and_parent_never_repairs(tmp_path: Path) -> None:
    directory, ref, _, _ = setup(tmp_path)
    target = TextRasterTarget.video(960, 540, 3840, 2160)
    draw = (
        _scene(ref)
        .lower(raster_target=target, text_resolver=lambda r: prepare_text(directory, r, {}))
        .to_dict()
    )
    for field, value in [
        ("demand", {}),
        ("registration", "tight_crop"),
        ("stretch", {"value": 1, "saturated": True}),
    ]:
        forged = copy.deepcopy(draw)
        forged["text_sources"]["records"][0]["density"][field] = value
        with pytest.raises(ValueError):
            validate_draw_scene(forged)
    record = draw["text_sources"]["records"][0]
    path = directory / ".cache/assets" / f"{record['asset']['capture_sha256']}.png"
    path.write_bytes(b"damaged")
    with pytest.raises(FileNotFoundError, match="modified"):
        reproduce_text_sources(
            directory, draw["text_sources"], draw["drawables"], {}, target=target
        )
    assert path.read_bytes() == b"damaged"


def test_hidden_and_repeated_paths_keep_effective_parent_bound(tmp_path: Path) -> None:
    from beatwright.author import Clip, lms, ms

    directory, ref, _, _ = setup(tmp_path)
    clip = Clip(ms(100), (Text("line", (lms(0), lms(100)), text="jg", font=ref, font_size=96),))
    scene = Scene(
        "nested",
        Canvas(960, 540),
        (
            Group(
                "large",
                (at_ms(0), at_ms(300)),
                (clip.place(id="first", at=at_ms(0)), clip.place(id="second", at=at_ms(150))),
                transform=Transform(scale=(-4, 0.5), shear=(1, -0.25)),
            ),
        ),
    )
    draw = scene.lower(
        raster_target=TextRasterTarget.canvas(960, 540),
        text_resolver=lambda r: prepare_text(directory, r, {}),
    )
    sources = [json.loads(s) for s in draw.text_sources]
    assert len(sources) == 2
    assert sources[0]["density"] == sources[1]["density"]
    assert sources[0]["density"]["stretch"]["value"] > 4
    assert sources[0]["asset"] == sources[1]["asset"]
