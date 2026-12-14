from __future__ import annotations

from dataclasses import FrozenInstanceError, replace

import pytest

from beatwright.model.text_runs import TextRun, admit_text_run_set, build_text_run
from beatwright.render.outlines import PaintPartition
from beatwright.runtime.scene import ImageAsset


def asset(digit: str, width: int = 3, height: int = 4) -> ImageAsset:
    digest = digit * 64
    return ImageAsset(f"sha256:{digest}", digest, width, height)


def build(
    partitions: list[PaintPartition],
    masks: list[tuple[int, int, int, ImageAsset]],
    **options: str | int | float,
) -> TextRun:
    return build_text_run(
        **{
            "geometry_sha256": "a" * 64,
            "font_size": 17.5,
            "pixel_em": 35,
            "glyph_count": partitions[-1].stop,
            **options,
        },
        partitions=partitions,
        masks=masks,
    )


def example() -> TextRun:
    # The second visual glyph is a space with its own authored paint.
    parts = [PaintPartition(i, i + 1, s) for i, s in enumerate((4, 1, 0, 4))]
    return build(parts, [(0, -2, -6, asset("b")), (2, 0, -7, asset("c")), (3, 3, -6, asset("b"))])


def test_ordered_visual_membership_and_registration() -> None:
    run = example()
    assert run.active_slots == (0, 4)
    assert [(g.glyph_index, g.mask_index, g.slot) for g in run.contributions] == [
        (0, 0, 1),
        (2, 1, 0),
        (3, 0, 1),
    ]
    assert run.capture == (-2, -7, 8, 5)
    assert (run.mask_pixels, run.draw_pixels, run.capture_pixels) == (24, 36, 40)
    assert [v * run.font_size / run.pixel_em for v in run.capture] == [-1, -3.5, 4, 2.5]
    assert TextRun.from_dict(run.to_dict()) == run
    assert run.run_sha256 == "64126a91734bb94983f3da0f03bc49e2df979512133712c93b0dc6f347245a58"
    wire = run.to_dict()
    wire["masks"].clear()
    assert len(run.masks) == 2
    with pytest.raises(FrozenInstanceError):
        run.contributions[0].slot = 0


def test_empty_ink_has_no_roots_or_fake_glyph() -> None:
    run = build([PaintPartition(0, 4, 7)], [])
    assert run.glyph_count == 4
    assert run.capture == (0, 0, 1, 1)
    assert run.active_slots == run.contributions == run.masks == ()
    assert TextRun.from_dict(run.to_dict()) == run


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("version",), True),
        (("profile",), "flat"),
        (("geometry_sha256",), "A" * 64),
        (("run_sha256",), "0" * 64),
        (("glyph_count",), 4097),
        (("pixel_em",), 35.0),
        (("active_slots",), [4, 0]),
        (("active_slots",), [0, True]),
        (("active_slots",), [0, 4, 7]),
        (("capture", 2), 8.0),
        (("capture", 0), 0),
        (("contributions", 0, "glyph_index"), False),
        (("contributions", 2, "glyph_index"), 2),
        (("contributions", 0, "mask_index"), 1),
        (("contributions", 0, "slot"), 2),
        (("contributions", 2, "left"), 1 << 54),
        (("masks", 0, "pixel_width"), 3.0),
        (("masks", 0, "source_ref"), "sha256:" + "a" * 64),
        (("contributions", 0, "other"), 0),
        (("other",), 3),
        (("font_size",), float("nan")),
        (("font_size",), float("inf")),
        (("font_size",), True),
        (("font_size",), 1 << 2048),
        (("font_size",), 5e-324),
    ],
)
def test_refuses_malformed_wire(
    path: tuple[str, int, str] | tuple[str, int] | tuple[str],
    value: bool | float | list[bool | int] | list[int] | str,
) -> None:
    raw = example().to_dict()
    target = raw
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValueError):
        TextRun.from_dict(raw)


def test_bound_collections_and_strict_immutability() -> None:
    run = example()
    with pytest.raises(ValueError, match="tuple"):
        replace(run, contributions=list(run.contributions))
    with pytest.raises(ValueError, match="unique"):
        replace(run, masks=(run.masks[0], run.masks[0]))
    raw = run.to_dict()
    raw["contributions"] = [None] * 4097
    with pytest.raises(ValueError, match="at most"):
        TextRun.from_dict(raw)
    with pytest.raises(ValueError, match="integer"):
        build([PaintPartition(1, 2, 0)], [])
    with pytest.raises(ValueError, match="full visual inventory"):
        build([PaintPartition(0, 1, 0)], [], glyph_count=2)


def test_dedup_requires_consistent_dimensions_and_repeated_work_is_charged() -> None:
    parts = [PaintPartition(0, 2, 0)]
    with pytest.raises(ValueError, match="inconsistent dimensions"):
        build(parts, [(0, 0, 0, asset("b")), (1, 0, 0, asset("b", 4))])
    big = asset("b", 2048, 2048)
    with pytest.raises(ValueError, match="aggregate glyph draw"):
        build(parts, [(0, 0, 0, big), (1, 0, 0, big)])
    with pytest.raises(ValueError, match="capture dimensions"):
        build(parts, [(0, -8192, -1, asset("b")), (1, 0, -1, asset("b"))])


def test_repaint_and_density_change_descriptor_independently_of_geometry() -> None:
    run = example()
    repainted = replace(run, active_slots=(0, 8))
    recaptured = replace(run, pixel_em=36)
    assert len({r.run_sha256 for r in (run, repainted, recaptured)}) == 3
    assert len({r.geometry_sha256 for r in (run, repainted, recaptured)}) == 1


def test_wire_refuses_rounding_an_integer_font_size_into_a_valid_hash() -> None:
    run = replace(example(), font_size=1 << 53)
    raw = run.to_dict()
    raw["font_size"] = (1 << 53) + 1
    with pytest.raises(ValueError, match="binary64"):
        TextRun.from_dict(raw)


def test_unreferenced_masks_and_overflowing_registration() -> None:
    run = example()
    with pytest.raises(ValueError, match="each contribute ink"):
        replace(run, masks=(*run.masks, asset("d")))
    with pytest.raises(ValueError, match="finite logical registration"):
        replace(run, font_size=1e308, pixel_em=1)


def test_full_inventory_and_sparse_declared_slots_at_the_limit() -> None:
    count = 4096
    parts = [PaintPartition(0, count - 1, 15), PaintPartition(count - 1, count, 0)]
    mask = asset("d", 1, 1)
    run = build(parts, [(i, 0, 0, mask) for i in range(count)])
    assert run.active_slots == (0, 15)
    assert run.mask_pixels == run.capture_pixels == 1
    assert run.draw_pixels == count
    assert TextRun.from_dict(run.to_dict()) == run


def test_scene_set_shares_masks_and_charges_each_instance() -> None:
    run = example()
    report = admit_text_run_set([(run, run), (run,), ()])
    assert report["unique_masks"] == 2
    assert report["unique_mask_pixels"] == 24
    assert report["scenes"][0] == {
        "runs": 2,
        "glyphs": 8,
        "active_slots": 4,
        "contributions": 6,
        "draw_pixels": 72,
        "assembly_pixels": 80,
        "work_pixels": 152,
        "peak_run_scratch_pixels": 40,
    }
    assert report["totals"] == {
        "runs": 3,
        "glyphs": 12,
        "active_slots": 6,
        "contributions": 9,
        "draw_pixels": 108,
        "assembly_pixels": 120,
        "work_pixels": 228,
        "peak_run_scratch_pixels": 40,
    }
    assert all(value == 0 for value in report["scenes"][2].values())


def test_scene_set_unique_masks_and_dimensions_across_scenes() -> None:
    def single(digit: str, size: int) -> TextRun:
        return build([PaintPartition(0, 1, 0)], [(0, 0, 0, asset(digit, size, size))])

    runs = [single(digit, 2048) for digit in "12345"]
    assert admit_text_run_set([runs[:4]])["unique_mask_pixels"] == 16 * 1024 * 1024
    with pytest.raises(ValueError, match="16 Mi unique mask pixels"):
        admit_text_run_set([runs[:4], runs[4:]])
    with pytest.raises(ValueError, match="inconsistent dimensions"):
        admit_text_run_set([[runs[0]], [single("1", 1)]])


def test_scene_bounds_work_even_when_mask_table_is_shared() -> None:
    mask = asset("a", 2048, 2048)
    run = build([PaintPartition(0, 1, 0)], [(0, 0, 0, mask)])
    report = admit_text_run_set([[run] * 4, [run] * 4])
    assert report["unique_masks"] == 1
    assert report["scenes"][0]["work_pixels"] == 32 * 1024 * 1024
    assert report["totals"]["work_pixels"] == 64 * 1024 * 1024
    with pytest.raises(ValueError, match="draw and assembly pixels"):
        admit_text_run_set([[run] * 5])


def test_scene_contribution_limit_is_separate_from_outer_slots_and_set_totals() -> None:
    mask = asset("b", 1, 1)
    run = build([PaintPartition(0, 4096, 0)], [(i, i, 0, mask) for i in range(4096)])
    small = build([PaintPartition(0, 1, 0)], [(0, 0, 0, mask)])
    assert admit_text_run_set([[run, run], [small]])["totals"]["contributions"] == 8193
    with pytest.raises(ValueError, match="8193 contributions"):
        admit_text_run_set([[run, run, small]])


def test_bounds_outer_rows_and_scene_count_independently_of_ink() -> None:
    run = build([PaintPartition(0, 2, 4)], [])
    report = admit_text_run_set([[run] * 64] * 4)
    assert report["totals"]["runs"] == report["totals"]["assembly_pixels"] == 256
    assert report["unique_masks"] == report["totals"]["contributions"] == 0
    for invalid in ([], [()] * 5, [[run] * 65], [[True]], iter([[run]])):
        with pytest.raises(ValueError):
            admit_text_run_set(invalid)
