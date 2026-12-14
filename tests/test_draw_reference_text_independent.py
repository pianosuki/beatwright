"""Independent checks at the prepared text descriptor and captured-font boundary."""

from __future__ import annotations

import hashlib
import io
import json
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image
from pytest import MonkeyPatch

from beatwright.author import TextRequest, srgb
from beatwright.project import init_project
from beatwright.project.assets import import_font
from beatwright.render import reference_text as capture
from beatwright.render.outlines import SourceSpan, prepare_reference_run, raster_reference_run
from beatwright.render.reference_text import (
    PreparedReferenceText,
    ReferenceTextRequest,
    prepare_reference_text,
    reproduce_reference_text,
)


@pytest.fixture
def project(tmp_path: Path) -> tuple[Path, str]:
    init_project(tmp_path, "Independent prepared text")
    fixture = Path(__file__).parent / "fixtures/fonts/dejavu/DejaVuSans.ttf"
    return tmp_path, import_font(tmp_path, 0, "dejavu", fixture)["font"]["ref"]


def _request(
    font: str,
    text: str,
    em: int,
    spans: tuple[SourceSpan, SourceSpan, SourceSpan] | tuple[SourceSpan] = (),
    default: int = 0,
) -> ReferenceTextRequest:
    return ReferenceTextRequest(
        wording=TextRequest(text, None, font, 48.5, "auto", None, ()),
        paint_profile="reference_glyph_paint_v1",
        pixel_em=em,
        spans=spans,
        default_slot=default,
    )


def _span(text: str, start: int, end: int, slot: int) -> SourceSpan:
    return SourceSpan(hashlib.sha256(text.encode()).hexdigest(), start, end, slot)


def _compose(prepared: PreparedReferenceText, paints: list[tuple[str, float]]) -> Image.Image:
    run = prepared.run
    left, top, width, height = run.capture
    composed = Image.new("RGBA", (width, height))
    by_hash = {m.asset.capture_sha256: m.data for m in prepared.captured_masks}
    for row in run.contributions:
        mask = run.masks[row.mask_index]
        with Image.open(io.BytesIO(by_hash[mask.capture_sha256])) as captured:
            coverage = captured.getchannel("A")
        rgb, alpha = paints[run.active_slots[row.slot]]
        painted = Image.new("RGBA", coverage.size, rgb)
        painted.putalpha(coverage.point([round(i * alpha) for i in range(256)]))
        composed.alpha_composite(painted, (row.left - left, row.top - top))
    return composed


@pytest.mark.parametrize(("text", "em"), [("jOOjj", 37), ("jOOjj", 83), ("ببب", 83)])
def test_registered_ordered_paints_match_reference(
    project: tuple[Path, str], text: str, em: int
) -> None:
    directory, font = project
    spans = (_span(text, 1, 2, 1),)
    request = _request(font, text, em, spans)
    prepared = prepare_reference_text(directory, request, {})
    paints = [("#ff0000", 0.5), ("#0000ff", 0.5)]
    actual = _compose(prepared, paints)
    expected = raster_reference_run(
        prepare_reference_run(directory, text, font),
        pixel_em=em,
        spans=spans,
        palette=tuple(srgb(color, alpha=alpha) for color, alpha in paints),
    )
    assert prepared.run.capture == (expected.left, expected.top, expected.width, expected.height)
    with Image.open(io.BytesIO(expected.data)) as image:
        assert actual.tobytes() == image.tobytes()
    if text == "ببب":
        assert (85, 0, 170, 192) in {
            pixel for _, pixel in actual.getcolors(actual.width * actual.height)
        }
    elif em == 37:
        assert prepared.run.capture[0] < 0
        assert prepared.run.contributions[1].mask_index != prepared.run.contributions[2].mask_index


def test_space_membership_survives_root_remapping(project: tuple[Path, str]) -> None:
    directory, font = project
    text = "j j"
    spans = tuple(_span(text, i, i + 1, slot) for i, slot in enumerate((13, 1, 4)))
    prepared = prepare_reference_text(directory, _request(font, text, 37, spans, default=9), {})
    record = json.loads(prepared.source_json)
    assert [p["slot"] for p in record["partitions"]] == [13, 1, 4]
    assert prepared.run.active_slots == (4, 13)
    assert [(c.glyph_index, c.slot) for c in prepared.run.contributions] == [(0, 1), (2, 0)]


def test_outline_free_glyph_retains_advance_without_masks(project: tuple[Path, str]) -> None:
    directory, font = project
    prepared = prepare_reference_text(directory, _request(font, " \ufffc", 37), {})
    geometry = json.loads(prepared.source_json)["geometry"]
    assert geometry["advance"] > 0 and prepared.run.glyph_count == 2
    assert prepared.run.contributions == prepared.run.active_slots == prepared.captured_masks == ()
    assert prepared.run.capture == (0, 0, 1, 1)
    assert reproduce_reference_text(directory, prepared.source_json, {}) == prepared


def test_valid_hash_cannot_substitute_a_different_position(project: tuple[Path, str]) -> None:
    directory, font = project
    prepared = prepare_reference_text(directory, _request(font, "jOOjj", 37), {})
    storage = directory / ".cache" / "assets"
    storage.mkdir(parents=True, exist_ok=True)
    for mask in prepared.captured_masks:
        (storage / f"{mask.asset.capture_sha256}.png").write_bytes(mask.data)
    assert reproduce_reference_text(directory, prepared.source_json, {}) == prepared
    run = prepared.run
    original = run.contributions
    changed = replace(
        run,
        contributions=(original[0], replace(original[1], left=original[1].left + 1), *original[2:]),
    )
    altered = json.loads(prepared.source_json)
    altered["run"] = changed.to_dict()
    with pytest.raises(ValueError, match="differs"):
        reproduce_reference_text(directory, json.dumps(altered), {})


def test_stale_cue_reports_hash_before_shaping(
    project: tuple[Path, str], monkeypatch: MonkeyPatch
) -> None:
    directory, font = project
    request = _request(font, "office", 37, (_span("office", 1, 4, 1),))
    request = replace(request, wording=replace(request.wording, text=None, cue_text_id="line"))
    monkeypatch.setattr(capture, "prepare_reference_run", lambda *a, **kw: pytest.fail("shaped"))
    with pytest.raises(ValueError, match="hash"):
        prepare_reference_text(directory, request, {"line": "officक"})


@pytest.mark.parametrize(("field", "value"), [("pixel_em", 4096), ("font_size", 7.0)])
def test_inconsistent_request_refuses_before_shaping(
    project: tuple[Path, str], monkeypatch: MonkeyPatch, field: str, value: float
) -> None:
    directory, font = project
    prepared = prepare_reference_text(directory, _request(font, "jO", 37), {})
    source = json.loads(prepared.source_json)
    target = source["request"]["wording"] if field == "font_size" else source["request"]
    target[field] = value
    monkeypatch.setattr(capture, "prepare_reference_run", lambda *a, **kw: pytest.fail("shaped"))
    with pytest.raises(ValueError):
        reproduce_reference_text(directory, json.dumps(source), {})


def test_excess_descriptor_work_refuses_before_hashing(
    project: tuple[Path, str], monkeypatch: MonkeyPatch
) -> None:
    directory, font = project
    prepared = prepare_reference_text(directory, _request(font, "O" * 129, 8), {})
    assert len(prepared.run.contributions) == 129
    monkeypatch.setattr(capture, "_sha", lambda *a: pytest.fail("hashed"))
    with pytest.raises(ValueError, match="8192"):
        capture.admit_reference_text_set([[prepared] * 64])


def test_digest_reuse_does_not_trust_distinct_mask_bytes(project: tuple[Path, str]) -> None:
    directory, font = project
    prepared = prepare_reference_text(directory, _request(font, "O", 37), {})
    (mask,) = prepared.captured_masks
    altered = mask.data[:-1] + bytes([mask.data[-1] ^ 1])
    forged = replace(prepared, captured_masks=(replace(mask, data=altered),))
    with pytest.raises(ValueError, match="bytes"):
        capture.admit_reference_text_set([[prepared, prepared], [forged]])
