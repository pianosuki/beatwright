"""V5 text bindings retain one outer row and dense ordered paint roots."""

from dataclasses import replace

import pytest

from beatwright.model.composition import composition_roots
from beatwright.model.ir.signals import Ref
from beatwright.model.text_runs import GlyphContribution, TextRun
from beatwright.runtime.scene import (
    AffineDrawable,
    DrawSceneError,
    ImageAsset,
    drawable_assets,
    drawable_bindings,
    validate_draw_scene,
)
from test_author_composition import scene


def test_text_row_bindings_and_strict_descriptor() -> None:
    old = scene().lower()
    base = old.rects[0]
    asset = ImageAsset("sha256:" + "a" * 64, "a" * 64, 2, 3)
    run = TextRun("b" * 64, 20, 32, 1, (3,), (asset,), (GlyphContribution(0, 0, -1, 2, 0),))
    row = AffineDrawable(
        base.id,
        "text",
        base.map_ref,
        base.opacity_ref,
        base.local_space,
        base.width,
        base.height,
        base.exact_window,
        base.source_path,
        text_run=run,
        paint_refs=(base.color_ref,),
    )
    assert list(drawable_assets(row)) == [asset]
    assert list(drawable_bindings(row)) == [
        (row.map_ref, "map"),
        (row.opacity_ref, "scalar"),
        (row.paint_refs[0], "color"),
    ]
    assert composition_roots((row,), old.composition.passes[:1]) == (
        old.composition.passes[0].opacity_ref.id,
        row.map_ref.id,
        row.opacity_ref.id,
        row.paint_refs[0].id,
    )
    assert TextRun.from_dict(run.to_dict()) == run
    bad = run.to_dict()
    bad["contributions"][0]["extra"] = 1
    with pytest.raises(ValueError):
        TextRun.from_dict(bad)
    with pytest.raises(DrawSceneError, match="dense"):
        replace(row, paint_refs=())
    with pytest.raises(DrawSceneError):
        replace(row, paint_refs=(Ref("paint"), Ref("other")))


def test_version_requires_text_and_sidecar_is_v5_only() -> None:
    legacy = scene().lower()
    with pytest.raises(DrawSceneError, match="v5 requires a text run"):
        replace(legacy, version=5)
    with pytest.raises(DrawSceneError, match="Reference sources require"):
        replace(legacy, reference_sources={})
    wire = legacy.to_dict()
    wire["reference_sources"] = {"version": 1, "sources": {}, "bindings": []}
    with pytest.raises(DrawSceneError, match="Reference sources require"):
        validate_draw_scene(wire)
