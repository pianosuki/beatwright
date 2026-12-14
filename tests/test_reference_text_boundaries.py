"""Independent reference producer comparisons on licensed fonts and untrimmed pixel grids."""

import hashlib
import io
from pathlib import Path

import pytest
import resvg_py
import uharfbuzz as hb
from PIL import Image, ImageChops
from pytest import MonkeyPatch, TempPathFactory

from beatwright.author import srgb
from beatwright.project import init_project
from beatwright.project.assets import MAX_FONT_BYTES, _verified_path, font_path, import_font
from beatwright.render.outlines import (
    SourceSpan,
    paint_partitions,
    prepare_reference_run,
    raster_reference_glyphs,
    raster_reference_run,
)


@pytest.fixture(scope="module")
def fonts(tmp_path_factory: TempPathFactory) -> list[tuple[Path, str, hb.Font]]:
    project = tmp_path_factory.mktemp("independent-text")
    init_project(project, "Independent text audit")
    root = Path(__file__).resolve().parents[1]
    paths = [
        root / "tests/fixtures/fonts/dejavu/DejaVuSans.ttf",
        root / "examples/timed-lyrics/font/NotoSansCJKjp-Regular.otf",
    ]
    result = []
    for i, path in enumerate(paths):
        ref = import_font(project, i, f"face-{i}", path)["font"]["ref"]
        result.append((project, ref, hb.Font(hb.Face(path.read_bytes()))))
    return result


@pytest.mark.parametrize(
    "face,text,direction,language,items",
    [
        (0, "joffice o\u0301", "ltr", "en", [(0, 10, "Latn")]),
        (0, "שְלָם", "rtl", "he", [(0, 5, "Hebr")]),
        (0, "بَّش", "rtl", "ar", [(0, 4, "Arab")]),
        (0, "אב سش", "rtl", "ar", [(3, 5, "Arab"), (0, 3, "Hebr")]),
        (
            1,
            "j海か\u3099、ア",
            "ltr",
            "ja",
            [(0, 1, "Latn"), (1, 2, "Hani"), (2, 5, "Hira"), (5, 6, "Kana")],
        ),
    ],
)
def test_inventory_against_font_shaper(
    fonts: list[tuple[Path, str, hb.Font]],
    face: int,
    text: str,
    direction: str,
    language: str,
    items: list[tuple[int, int, str]],
) -> None:
    project, ref, font = fonts[face]
    run = prepare_reference_run(project, text, ref, language=language)
    assert run.source_sha256 == hashlib.sha256(text.encode()).hexdigest()
    expected = []
    x = y = 0
    for start, stop, script in items:
        buffer = hb.Buffer()
        buffer.add_str(text, start, stop - start)
        buffer.direction, buffer.language, buffer.script = direction, language, script
        hb.shape(font, buffer)
        for info, position in zip(buffer.glyph_infos, buffer.glyph_positions, strict=True):
            expected.append((info.codepoint, info.cluster, x, y, *position.position))
            x += position.x_advance
            y += position.y_advance
    assert run.advance == x
    assert [
        (g.glyph_id, g.start, g.pen_x, g.pen_y, g.x_offset, g.y_offset, g.x_advance, g.y_advance)
        for g in run.glyphs
    ] == expected
    for index in range(1, len(text)):
        # Determine allowed boundaries directly from HB and Unicode grapheme examples.
        valid = (
            index in {r[1] for r in expected}
            and text[index] not in "\u0301\u3099\u05b0\u05b8\u064e\u0651"
        )
        span = SourceSpan(run.source_sha256, 0, index, 1)
        if valid:
            parts = paint_partitions(run, (span,))
            actual = [p.slot for p in parts for _ in range(p.first, p.stop)]
            assert actual == [int(r[1] < index) for r in expected]
        else:
            with pytest.raises(ValueError, match="splits"):
                paint_partitions(run, (span,))


@pytest.mark.parametrize(
    "face,text", [(0, "jOOjj"), (0, "بَّش"), (0, "o\u0323\u0310"), (1, "j海か\u3099、ア")]
)
@pytest.mark.parametrize("em", [37, 83])
def test_positioned_masks_against_uncropped_raster(
    fonts: list[tuple[Path, str, hb.Font]], face: int, text: str, em: int
) -> None:
    project, ref, _ = fonts[face]
    run = prepare_reference_run(project, text, ref)
    by_index = {m.index: m for m in raster_reference_glyphs(run, pixel_em=em)}
    scale = em / run.upem
    origin_x, baseline = 12, em * 2
    width, height = em * 6, em * 3
    for i, g in enumerate(run.glyphs):
        path = run.outlines[g.outline_index].path
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">'
            f'<path transform="matrix({scale} 0 0 {-scale} '
            f"{origin_x + (g.pen_x + g.x_offset) * scale} "
            f'{baseline - (g.pen_y + g.y_offset) * scale})" d="{path}"/></svg>'
        )
        full = Image.open(io.BytesIO(resvg_py.svg_to_bytes(svg_string=svg))).getchannel("A")
        rebuilt = Image.new("L", full.size)
        if i in by_index:
            mask = by_index[i]
            alpha = Image.open(io.BytesIO(mask.data)).getchannel("A")
            rebuilt.paste(alpha, (mask.left + origin_x, mask.top + baseline))
        assert full.getbbox() == rebuilt.getbbox()
        diff = ImageChops.difference(full, rebuilt)
        assert diff.getextrema()[1] <= 1, (i, diff.getextrema())


def test_same_and_distinct_translucent_paints_at_real_join(
    fonts: list[tuple[Path, str, hb.Font]],
) -> None:
    project, ref, _ = fonts[0]
    run = prepare_reference_run(project, "ببب", ref)
    masks = raster_reference_glyphs(run, pixel_em=83)
    first, second, _third = masks
    # Find a baseline pixel where adjoining letters both have full coverage.
    points = []
    for mask in (first, second):
        alpha = Image.open(io.BytesIO(mask.data)).getchannel("A")
        points.append(
            {
                (mask.left + x, mask.top + y)
                for y in range(alpha.height)
                for x in range(alpha.width)
                if alpha.getpixel((x, y)) == 255
            }
        )
    x, y = min(points[0] & points[1])
    span = SourceSpan(run.source_sha256, 1, 2, 1)
    red = srgb("#ff0000", alpha=0.5)
    blue = srgb("#0000ff", alpha=0.5)
    plain = raster_reference_run(run, pixel_em=83, palette=(red,))
    same = raster_reference_run(run, pixel_em=83, spans=(span,), palette=(red, red))
    assert plain == same
    changed = raster_reference_run(run, pixel_em=83, spans=(span,), palette=(red, blue))
    assert (plain.left, plain.top, plain.width, plain.height) == (
        changed.left,
        changed.top,
        changed.width,
        changed.height,
    )
    for raster, pixel in ((plain, (255, 0, 0, 192)), (changed, (85, 0, 170, 192))):
        assert (
            Image.open(io.BytesIO(raster.data)).getpixel((x - raster.left, y - raster.top)) == pixel
        )


def test_verified_file_avoids_whole_file_allocation(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    asset = tmp_path / "fixture"
    asset.write_bytes(b"first content")
    digest = hashlib.sha256(b"first content").hexdigest()

    def unexpected_whole_read(self: Path) -> None:
        pytest.fail("verification allocated the entire asset in a single read")

    monkeypatch.setattr(Path, "read_bytes", unexpected_whole_read)
    assert _verified_path(asset, digest) == asset
    asset.write_bytes(b"other content")
    with pytest.raises(FileNotFoundError):
        _verified_path(asset, digest)


def test_occurrence_phase_and_hole(fonts: list[tuple[Path, str, hb.Font]]) -> None:
    project, ref, _ = fonts[0]
    run = prepare_reference_run(project, "jOOjj", ref)
    masks = raster_reference_glyphs(run, pixel_em=37)
    assert masks[0].left < 0
    assert run.glyphs[1].glyph_id == run.glyphs[2].glyph_id
    assert masks[1].data != masks[2].data
    alpha = Image.open(io.BytesIO(masks[1].data)).getchannel("A")
    middle = [alpha.getpixel((x, alpha.height // 2)) for x in range(alpha.width)]
    i = len(middle) // 2
    assert middle[i] == 0 and max(middle[:i]) == max(middle[i:]) == 255


def test_same_length_and_canonically_equivalent_edits_invalidate(
    fonts: list[tuple[Path, str, hb.Font]],
) -> None:
    project, ref, _ = fonts[0]
    original = prepare_reference_run(project, "café", ref)
    span = SourceSpan(original.source_sha256, 0, 3, 1)
    for wording in ("cafe", "cafe\u0301"):
        edited = prepare_reference_run(project, wording, ref)
        assert original.source_sha256 != edited.source_sha256
        with pytest.raises(ValueError, match="hash"):
            paint_partitions(edited, (span,))


def test_font_size_checked_on_open_file_before_hashing(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    digest = "0" * 64
    path = tmp_path / "assets" / "imported" / f"{digest}.ttf"
    path.parent.mkdir(parents=True)
    with path.open("wb") as handle:
        handle.truncate(MAX_FONT_BYTES + 1)
    with monkeypatch.context() as scoped:
        scoped.setattr(hashlib, "sha256", lambda: pytest.fail("hashed oversized font"))
        with pytest.raises(ValueError, match="byte limit"):
            font_path(tmp_path, digest)
