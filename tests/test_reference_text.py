import hashlib
import io
from dataclasses import asdict
from pathlib import Path

import pytest
from PIL import Image
from pytest import MonkeyPatch, TempPathFactory

from beatwright.model.curves import Color, ColorSpace
from beatwright.project import init_project
from beatwright.project.assets import import_font
from beatwright.render import outlines as ref

FONTS = Path(__file__).parent / "fixtures/fonts"


@pytest.fixture(scope="module")
def fonts(tmp_path_factory: TempPathFactory) -> tuple[Path, str, str]:
    project = tmp_path_factory.mktemp("reference")
    init_project(project, "Reference text")
    latin = import_font(project, 0, "latin", FONTS / "dejavu/DejaVuSans.ttf")["font"]["ref"]
    jp = import_font(
        project,
        1,
        "jp",
        Path(__file__).resolve().parents[1]
        / "examples/timed-lyrics/font/NotoSansCJKjp-Regular.otf",
    )["font"]["ref"]
    return project, latin, jp


def test_exact_source_layout_features_and_coverage_golden(fonts: tuple[Path, str, str]) -> None:
    project, latin, _ = fonts
    text = "office e\u0301"
    run = ref.prepare_reference_run(project, text, latin, language="en")
    assert (run.text, run.source_sha256, run.font_sha256) == (
        text,
        hashlib.sha256(text.encode()).hexdigest(),
        latin.removeprefix("sha256:"),
    )
    assert asdict(run)["version"] == "reference-outline-v1"
    assert asdict(run)["offset_unit"] == "unicode-codepoint"
    assert all(version for _, version in run.libraries)
    assert run.upem == 2048 and run.advance == 7530
    assert [(g.glyph_id, g.start, g.end, g.pen_x) for g in run.glyphs] == [
        (82, 0, 1, 0),
        (5044, 1, 4, 1253),
        (70, 4, 5, 3233),
        (72, 5, 6, 4359),
        (3, 6, 7, 5619),
        (171, 7, 9, 6270),
    ]
    captured = ref.raster_reference_run(run, pixel_em=57)
    assert (captured.left, captured.top, captured.width, captured.height) == (3, -46, 204, 47)
    alpha = Image.open(io.BytesIO(captured.data)).getchannel("A")
    assert (
        hashlib.sha256(alpha.tobytes()).hexdigest()
        == "fa90e6b8b9635eb9b108dec3fd8f42515e87d90a747ab90d31672424f65dfff1"
    )
    for end, error in [(2, r"cluster \[1, 4\)"), (8, r"grapheme \[7, 9\)")]:
        with pytest.raises(ValueError, match=error):
            ref.paint_partitions(run, [ref.SourceSpan(run.source_sha256, 0, end, 1)])
    no_liga = ref.prepare_reference_run(project, text, latin, features=(("liga", 0),))
    assert no_liga.features == (("liga", 0),)
    assert all(g.end - g.start == 1 for g in no_liga.glyphs if g.start < 6)
    assert run.glyphs != no_liga.glyphs


def test_explicit_complete_fallback_and_japanese_script_items(fonts: tuple[Path, str, str]) -> None:
    project, latin, jp = fonts
    text = "j言葉か\u3099。"
    run = ref.prepare_reference_run(project, text, latin, fallback_fonts=[jp], language="ja")
    assert run.font_ref == jp and run.direction == "ltr"
    assert run.scripts == ((0, 1, "Latn"), (1, 3, "Hani"), (3, 6, "Hira"))
    assert [(g.start, g.end) for g in run.glyphs] == [(0, 1), (1, 2), (2, 3), (3, 5), (5, 6)]
    with pytest.raises(ValueError, match=r"grapheme \[3, 5\)"):
        ref.paint_partitions(run, [ref.SourceSpan(run.source_sha256, 0, 4, 1)])
    with pytest.raises(ValueError, match="No chosen font"):
        ref.prepare_reference_run(project, text, latin)
    with pytest.raises(FileNotFoundError):
        ref.prepare_reference_run(project, text, "sha256:" + "0" * 64, fallback_fonts=[jp])


def test_arabic_joining_positioned_marks_visual_membership(fonts: tuple[Path, str, str]) -> None:
    project, latin, _ = fonts
    run = ref.prepare_reference_run(project, "السَّلامُ", latin, language="ar")
    assert run.direction == "rtl"
    assert [g.start for g in run.glyphs] == [7, 7, 5, 2, 2, 1, 0]
    assert any(g.x_advance == 0 and g.x_offset and g.y_offset for g in run.glyphs)
    span = ref.SourceSpan(run.source_sha256, 2, 5, 1)
    assert ref.paint_partitions(run, [span]) == (
        ref.PaintPartition(0, 3, 0),
        ref.PaintPartition(3, 5, 1),
        ref.PaintPartition(5, 7, 0),
    )
    for em in [29, 143]:
        masks = ref.raster_reference_glyphs(run, pixel_em=em)
        assert [mask.index for mask in masks] == list(range(7))
        assert any(m.top < 0 < m.top + m.height for m in masks)
        assert (
            ref.raster_reference_run(run, pixel_em=em).data
            == ref.raster_reference_run(
                run, pixel_em=em, spans=[span], palette=["#ffffff", "#ffffff"]
            ).data
        )


def test_stale_source_and_invalid_ranges(fonts: tuple[Path, str, str]) -> None:
    project, latin, _ = fonts
    run = ref.prepare_reference_run(project, "office", latin)
    edited = ref.prepare_reference_run(project, "offices", latin)
    span = ref.SourceSpan(run.source_sha256, 1, 4, 1)
    with pytest.raises(ValueError, match="hash"):
        ref.paint_partitions(edited, [ref.SourceSpan(edited.source_sha256, 0, 2, 0), span])
    for start, end in [(0, 0), (-1, 1), (1, 10), (False, 1)]:
        with pytest.raises(ValueError, match="within the run"):
            ref.paint_partitions(run, [ref.SourceSpan(run.source_sha256, start, end, 1)])
    with pytest.raises(ValueError, match="nonoverlapping"):
        ref.paint_partitions(run, [span, span])
    with pytest.raises(ValueError, match="slot"):
        ref.paint_partitions(run, [ref.SourceSpan(run.source_sha256, 0, 1, ref.MAX_SLOTS)])


@pytest.mark.parametrize(
    "text,direction",
    [("שלום 123", "auto"), ("Aب", "ltr"), ("AB", "rtl"), ("١٢٣", "auto"), ("שלום", "ltr")],
)
def test_bidirectional_itemization_refused(
    fonts: tuple[Path, str, str], text: str, direction: str
) -> None:
    project, latin, _ = fonts
    with pytest.raises(ValueError, match="bidirectional"):
        ref.prepare_reference_run(project, text, latin, direction=direction)


@pytest.mark.parametrize(
    "text", ["", "x\n", "a\u2067", "👩\u200d👦", "A\ufe0f", "\ud800", "a" * 2049]
)
def test_control_selector_or_invalid_input_refusal(fonts: tuple[Path, str, str], text: str) -> None:
    with pytest.raises(ValueError, match="Reference text"):
        ref.prepare_reference_run(fonts[0], text, fonts[1])


def test_spaces_hole_negative_bearing_and_deduplication(fonts: tuple[Path, str, str]) -> None:
    project, latin, _ = fonts
    blank = ref.prepare_reference_run(project, "   ", latin)
    assert blank.advance > 0 and blank.ink_bounds is None
    assert ref.raster_reference_glyphs(blank, pixel_em=64) == ()
    assert (
        Image.open(io.BytesIO(ref.raster_reference_run(blank, pixel_em=64).data)).getbbox() is None
    )
    run = ref.prepare_reference_run(project, "j OO", latin)
    assert len(run.outlines) == 3
    masks = ref.raster_reference_glyphs(run, pixel_em=57)
    assert [m.index for m in masks] == [0, 2, 3]
    assert run.ink_bounds[0] < 0 and masks[0].left < 0 and masks[0].top < 0
    alpha = Image.open(io.BytesIO(masks[1].data)).getchannel("A")
    assert alpha.getpixel((alpha.width // 2, alpha.height // 2)) == 0 and alpha.getextrema() == (
        0,
        255,
    )


def test_translucent_glyph_overlap_uses_each_contribution_once(
    fonts: tuple[Path, str, str],
) -> None:
    # f followed by a Cyrillic i with diaeresis overlaps in this explicit font.
    project, latin, _ = fonts
    run = ref.prepare_reference_run(project, "fїf", latin)
    span = ref.SourceSpan(run.source_sha256, 1, 2, 1)
    red = Color(1, 0, 0, 0.5, ColorSpace.ENCODED_SRGB)
    blue = Color(0, 0, 1, 0.5, ColorSpace.ENCODED_SRGB)
    em = 91
    plain = ref.raster_reference_run(run, pixel_em=em, palette=[red])
    same = ref.raster_reference_run(run, pixel_em=em, spans=[span], palette=[red, red])
    assert plain == same
    mixed = ref.raster_reference_run(run, pixel_em=em, spans=[span], palette=[red, blue])
    im = Image.open(io.BytesIO(mixed.data))
    assert (
        im.getchannel("A").tobytes() == Image.open(io.BytesIO(plain.data)).getchannel("A").tobytes()
    )
    assert any(r and b and a > 128 for r, _, b, a in im.get_flattened_data())
    with pytest.raises(ValueError, match="encoded_srgb"):
        ref.raster_reference_run(
            run, pixel_em=em, palette=[Color(1, 0, 0, 1, ColorSpace.LINEAR_SRGB)]
        )


def test_reference_raster_budgets_are_checked_before_render(
    fonts: tuple[Path, str, str], monkeypatch: MonkeyPatch
) -> None:
    project, latin, _ = fonts
    run = ref.prepare_reference_run(project, "A" * 700, latin)
    monkeypatch.setattr(
        ref.resvg_py, "svg_to_bytes", lambda **kw: pytest.fail("unexpected raster allocation")
    )
    for em in (80, 400):
        with pytest.raises(ValueError, match="budget"):
            ref.raster_reference_run(run, pixel_em=em)
    with pytest.raises(ValueError, match="pixel_em"):
        ref.raster_reference_glyphs(run, pixel_em=True)


def test_unsupported_font_features_and_script(fonts: tuple[Path, str, str]) -> None:
    project, latin, _ = fonts
    for features in [(("bad", 0),), (("liga", True),), (("liga", 0), ("liga", 1))]:
        with pytest.raises(ValueError, match="feature"):
            ref.prepare_reference_run(project, "text", latin, features=features)
    with pytest.raises(ValueError, match="script"):
        ref.prepare_reference_run(project, "क", latin)


def test_astral_codepoints_and_extended_graphemes(fonts: tuple[Path, str, str]) -> None:
    project, _, jp = fonts
    run = ref.prepare_reference_run(project, "𠮷か\u3099。", jp, language="ja")
    assert run.grapheme_boundaries == (0, 1, 3, 4)
    assert [(g.start, g.end) for g in run.glyphs] == [(0, 1), (1, 3), (3, 4)]
    with pytest.raises(ValueError, match=r"grapheme \[1, 3\)"):
        ref.paint_partitions(run, [ref.SourceSpan(run.source_sha256, 0, 2, 1)])


def test_repeated_outline_work_refused_before_sampling(
    fonts: tuple[Path, str, str], monkeypatch: MonkeyPatch
) -> None:
    project, latin, _ = fonts
    run = ref.prepare_reference_run(project, "ooo", latin)
    assert len(run.outlines) == 1
    monkeypatch.setattr(ref, "MAX_CAPTURE_PATH_BYTES", len(run.outlines[0].path) * 2)
    monkeypatch.setattr(
        ref.resvg_py, "svg_to_bytes", lambda **kw: pytest.fail("unexpected raster allocation")
    )
    with pytest.raises(ValueError, match="aggregate outline"):
        ref.raster_reference_glyphs(run, pixel_em=8)


def test_malformed_and_variable_font_policy(
    fonts: tuple[Path, str, str], monkeypatch: MonkeyPatch
) -> None:
    project, latin, _ = fonts
    monkeypatch.setattr(ref, "_load_font_bytes", lambda *_: b"invalid font")
    with pytest.raises(ValueError, match="static monochrome outline"):
        ref.prepare_reference_run(project, "text", latin)

    class VariableFace:
        count = 1
        table_tags = ("glyf", "fvar")
        has_var_data = True

    monkeypatch.setattr(ref.hb, "Face", lambda _: VariableFace())
    with pytest.raises(ValueError, match="static monochrome outline"):
        ref.prepare_reference_run(project, "text", latin)


@pytest.mark.parametrize("bad_ref", [[], 42, "", "sha256:bad"])
def test_primary_font_reference_validation(
    fonts: tuple[Path, str, str], bad_ref: int | list[object] | str
) -> None:
    with pytest.raises(ValueError, match=r"^Invalid font reference$"):
        ref.prepare_reference_run(fonts[0], "text", bad_ref)
