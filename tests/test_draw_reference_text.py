"""Prepared reference masks are source-bound, canonical and side-effect free."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest
from pytest import MonkeyPatch, TempPathFactory

from beatwright.author import TextRequest
from beatwright.project import init_project
from beatwright.project.assets import import_font
from beatwright.render.images import _png
from beatwright.render.outlines import SourceSpan
from beatwright.render.reference_text import (
    PAINT_PROFILE,
    PreparedReferenceText,
    ReferenceTextRequest,
    admit_reference_text_set,
    prepare_reference_text,
    reproduce_reference_text,
)

FONTS = Path(__file__).parent / "fixtures/fonts"


@pytest.fixture(scope="module")
def project(tmp_path_factory: TempPathFactory) -> tuple[Path, str, str]:
    directory = tmp_path_factory.mktemp("captured-reference")
    init_project(directory, "Reference capture")
    latin = import_font(directory, 0, "latin", FONTS / "dejavu/DejaVuSans.ttf")["font"]["ref"]
    jp = import_font(
        directory,
        1,
        "jp",
        Path(__file__).resolve().parents[1]
        / "examples/timed-lyrics/font/NotoSansCJKjp-Regular.otf",
    )["font"]["ref"]
    return directory, latin, jp


def request(font: str, text: str = "言葉の海", **kwargs: object) -> ReferenceTextRequest:
    return ReferenceTextRequest(
        wording=TextRequest(text, None, font, 48, "auto", None, ()),
        paint_profile=PAINT_PROFILE,
        pixel_em=83,
        **kwargs,
    )


def stage(directory: Path, prepared: PreparedReferenceText) -> None:
    destination = directory / ".cache/assets"
    destination.mkdir(parents=True, exist_ok=True)
    for mask in prepared.captured_masks:
        (destination / f"{mask.asset.capture_sha256}.png").write_bytes(mask.data)


def test_canonical_capture_is_pure_and_reproducible(project: tuple[Path, str, str]) -> None:
    directory, _, jp = project
    before = {path.relative_to(directory) for path in directory.rglob("*")}
    prepared = prepare_reference_text(directory, request(jp), {})
    assert {path.relative_to(directory) for path in directory.rglob("*")} == before
    assert prepared.captured_masks
    for mask in prepared.captured_masks:
        assert _png(mask.data) == (mask.data, mask.asset.pixel_width, mask.asset.pixel_height)
        assert hashlib.sha256(mask.data).hexdigest() == mask.asset.capture_sha256
    source = json.loads(prepared.source_json)
    assert source["geometry"]["text"] == "言葉の海"
    assert all("path" not in outline for outline in source["geometry"]["outlines"])
    stage(directory, prepared)
    assert reproduce_reference_text(directory, prepared.source_json, {}) == prepared


def test_paint_and_density_do_not_relayout_or_change_geometry_identity(
    project: tuple[Path, str, str],
) -> None:
    directory, _, jp = project
    base = request(jp)
    span = SourceSpan(hashlib.sha256("言葉の海".encode()).hexdigest(), 0, 2, 1)
    a = prepare_reference_text(directory, base, {})
    b = prepare_reference_text(directory, replace(base, spans=(span,)), {})
    c = prepare_reference_text(directory, replace(base, pixel_em=37), {})
    assert a.run.geometry_sha256 == b.run.geometry_sha256 == c.run.geometry_sha256
    assert a.captured_masks == b.captured_masks
    assert a.run.run_sha256 != b.run.run_sha256 != c.run.run_sha256
    assert a.run.active_slots == (0,)
    assert b.run.active_slots == (0, 1)
    assert json.loads(a.source_json)["geometry"] == json.loads(c.source_json)["geometry"]


def test_cue_edits_invalidate_bound_spans_without_cache_writes(
    project: tuple[Path, str, str],
) -> None:
    directory, latin, _ = project
    text = "office"
    intent = ReferenceTextRequest(
        wording=TextRequest(None, "line", latin, 48, "auto", "en", ()),
        paint_profile=PAINT_PROFILE,
        pixel_em=57,
        spans=(SourceSpan(hashlib.sha256(text.encode()).hexdigest(), 1, 4, 1),),
    )
    prepared = prepare_reference_text(directory, intent, {"line": text})
    stage(directory, prepared)
    with pytest.raises(ValueError, match="hash"):
        reproduce_reference_text(directory, prepared.source_json, {"line": "offica"})
    with pytest.raises(ValueError, match="Unknown cue"):
        prepare_reference_text(directory, intent, {})


@pytest.mark.parametrize("field", ["geometry", "partitions", "profile"])
def test_source_assertions_must_reproduce(project: tuple[Path, str, str], field: str) -> None:
    directory, latin, _ = project
    prepared = prepare_reference_text(directory, request(latin, "jOOjj"), {})
    source = json.loads(prepared.source_json)
    if field == "geometry":
        source[field]["glyphs"][0]["pen_x"] = True
    elif field == "partitions":
        source[field][0]["slot"] = True
    else:
        source[field] = "legacy"
    with pytest.raises(ValueError, match=r"differs|profile"):
        reproduce_reference_text(directory, json.dumps(source), {})


def test_modified_captured_png_is_not_repaired(project: tuple[Path, str, str]) -> None:
    directory, latin, _ = project
    prepared = prepare_reference_text(directory, request(latin, "xyz"), {})
    stage(directory, prepared)
    path = directory / ".cache/assets" / f"{prepared.captured_masks[0].asset.capture_sha256}.png"
    path.write_bytes(b"corrupted")
    with pytest.raises(FileNotFoundError, match="modified"):
        reproduce_reference_text(directory, prepared.source_json, {})
    assert path.read_bytes() == b"corrupted"


def test_profile_and_density_are_deliberate(project: tuple[Path, str, str]) -> None:
    _, latin, _ = project
    intent = request(latin, "abc")
    for kwargs in ({"paint_profile": "legacy"}, {"pixel_em": True}, {"pixel_em": 0}):
        with pytest.raises(ValueError):
            replace(intent, **kwargs)
    with pytest.raises(TypeError, match="paint_profile"):
        ReferenceTextRequest(wording=intent.wording, pixel_em=64)
    raw = json.loads(json.dumps(intent.to_dict()))
    assert ReferenceTextRequest.from_dict(raw) == intent
    raw["pixel_em"] = 83.0
    with pytest.raises(ValueError, match="integer"):
        ReferenceTextRequest.from_dict(raw)


def test_set_admission_deduplicates_storage_but_charges_every_instance(
    project: tuple[Path, str, str],
) -> None:
    directory, latin, _ = project
    prepared = prepare_reference_text(directory, request(latin, "jOOjj"), {})
    one = admit_reference_text_set(((prepared,),))
    many = admit_reference_text_set(((prepared, prepared), (prepared,)))
    assert many["unique_png_bytes"] == one["unique_png_bytes"]
    assert many["unique_source_bytes"] == one["unique_source_bytes"]
    assert many["unique_mask_pixels"] == one["unique_mask_pixels"]
    assert many["totals"]["contributions"] == one["totals"]["contributions"] * 3
    assert many["totals"]["work_pixels"] == one["totals"]["work_pixels"] * 3
    assert many["scenes"][0]["work_pixels"] == one["scenes"][0]["work_pixels"] * 2


def test_set_admission_refuses_bad_inventory_and_encoded_byte_budget(
    project: tuple[Path, str, str], monkeypatch: MonkeyPatch
) -> None:
    from beatwright.render import reference_text as capture

    directory, latin, _ = project
    prepared = prepare_reference_text(directory, request(latin, "jOOjj"), {})
    with pytest.raises(ValueError, match="inventory"):
        admit_reference_text_set(((replace(prepared, captured_masks=()),),))
    bad = replace(prepared.captured_masks[0], data=b"bad")
    with pytest.raises(ValueError, match="bytes"):
        admit_reference_text_set(
            ((replace(prepared, captured_masks=(bad, *prepared.captured_masks[1:])),),)
        )
    monkeypatch.setattr(capture, "MAX_SET_PNG_BYTES", 1)
    with pytest.raises(ValueError, match="PNGs"):
        admit_reference_text_set(((prepared,),))


def test_stale_hash_precedes_unsupported_shaping_and_blank_cues_refuse(
    project: tuple[Path, str, str],
) -> None:
    directory, latin, _ = project
    intent = request(latin, "office")
    bound = replace(
        intent,
        wording=TextRequest(None, "line", latin, 48, "auto", None, ()),
        spans=(SourceSpan(hashlib.sha256(b"office").hexdigest(), 0, 1, 1),),
    )
    with pytest.raises(ValueError, match="source hash"):
        prepare_reference_text(directory, bound, {"line": "officक"})
    with pytest.raises(ValueError, match="nonempty"):
        prepare_reference_text(directory, replace(bound, spans=()), {"line": " "})
