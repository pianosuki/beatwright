"""Readback admits all retained sources before decoding any texture."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngImageFile
from pytest import MonkeyPatch

from beatwright.targets.osu import readback as osu_readback


def _delivery(root: Path, sizes: list[tuple[int, int]]) -> None:
    assets = root / "sb"
    assets.mkdir()
    lines = ["[Events]"]
    for index, size in enumerate(sizes):
        name = f"{index:064x}.png"
        Image.new("RGBA", size, "white").save(assets / name)
        lines.extend([f'Sprite,Foreground,Centre,"sb/{name}",320,240', " _F,0,0,100,1,1"])
    (root / "test.osb").write_text("\n".join(lines))


def test_static_sources_admitted_together_before_any_decode(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    _delivery(tmp_path, [(2, 3), (3, 3)])
    monkeypatch.setattr(osu_readback, "_MAX_DELIVERY_RASTER_PIXELS", 14)

    def unexpected_decode(*args: object, **kwargs: object) -> None:
        pytest.fail("Decoded a texture before admitting the complete delivery")

    monkeypatch.setattr(Image.Image, "convert", unexpected_decode)
    with pytest.raises(ValueError, match=r"Delivery.*raster pixel budget"):
        osu_readback.load_delivery(tmp_path)


def test_exact_source_budget_and_duplicate_references(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    _delivery(tmp_path, [(2, 3), (3, 3)])
    osb = tmp_path / "test.osb"
    osb.write_text(osb.read_text() + "\n" + "\n".join(osb.read_text().splitlines()[1:3]))
    monkeypatch.setattr(osu_readback, "_MAX_DELIVERY_RASTER_PIXELS", 15)
    sprites, textures = osu_readback.load_delivery(tmp_path)
    assert len(sprites) == 3 and len(textures) == 2
    assert sum(image.width * image.height for image in textures.values()) == 15


def test_mixed_static_and_animation_share_retained_budget(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    _delivery(tmp_path, [(2, 3)])
    prefix = "a" * 64
    Image.new("RGBA", (3, 3), "blue").save(tmp_path / "sb" / f"{prefix}0.png")
    osb = tmp_path / "test.osb"
    osb.write_text(
        osb.read_text()
        + f'\nAnimation,Foreground,Centre,"sb/{prefix}.png",320,240,1,10,LoopOnce'
        + "\n _F,0,0,100,1,1"
    )
    monkeypatch.setattr(osu_readback, "_MAX_DELIVERY_RASTER_PIXELS", 14)
    with pytest.raises(ValueError, match=r"Delivery.*raster pixel budget"):
        osu_readback.load_delivery(tmp_path)


def test_texture_count_admitted_before_open(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    _delivery(tmp_path, [(1, 1), (1, 1)])
    monkeypatch.setattr(osu_readback, "_MAX_DELIVERY_TEXTURES", 1)

    def unexpected_open(*args: object, **kwargs: object) -> None:
        pytest.fail("Opened a source before admitting texture count")

    monkeypatch.setattr(Image, "open", unexpected_open)
    with pytest.raises(ValueError, match="texture count bound"):
        osu_readback.load_delivery(tmp_path)


def test_still_loads_only_textures_at_its_clock(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    _delivery(tmp_path, [(2, 3), (3, 3)])
    osb = tmp_path / "test.osb"
    lines = osb.read_text().splitlines()
    lines[-1] = " _F,0,200,300,1,1"
    osb.write_text("\n".join(lines))
    monkeypatch.setattr(osu_readback, "_MAX_DELIVERY_RASTER_PIXELS", 6)
    assert osu_readback.render_osb_frame(tmp_path, 50).getpixel((480, 270)) == (255,) * 4
    with pytest.raises(ValueError, match="raster pixel budget"):
        osu_readback.render_osb_frame(tmp_path, 250)


def test_background_draws_beneath_foreground_even_when_declared_last(tmp_path: Path) -> None:
    _delivery(tmp_path, [(3, 3), (3, 3)])
    Image.new("RGBA", (3, 3), "red").save(tmp_path / "sb" / f"{1:064x}.png")
    osb = tmp_path / "test.osb"
    lines = osb.read_text().splitlines()
    lines[-2] = lines[-2].replace("Foreground", "Background")
    osb.write_text("\n".join(lines))
    assert osu_readback.render_osb_frame(tmp_path, 50).getpixel((480, 270)) == (255,) * 4


def test_texture_dimensions_are_checked_at_decode(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    _delivery(tmp_path, [(2, 3)])
    monkeypatch.setattr(osu_readback, "_MAX_DELIVERY_RASTER_PIXELS", 6)
    open_image = Image.open
    calls = 0

    def open_replaced(path: Path) -> PngImageFile:
        nonlocal calls
        calls += 1
        if calls == 2:
            Image.new("RGBA", (3, 3), "white").save(path)
        return open_image(path)

    monkeypatch.setattr(Image, "open", open_replaced)
    with pytest.raises(ValueError, match="texture changed during readback"):
        osu_readback.load_delivery(tmp_path)


def test_shorthand_is_bounded_before_conversion(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    _delivery(tmp_path, [(2, 3)])
    osb = tmp_path / "test.osb"
    osb.write_text(osb.read_text() + "\n _F,0,0,100,invalid,0.5,1")
    monkeypatch.setattr(osu_readback, "MAX_SEGMENTS", 2)
    with pytest.raises(ValueError, match="expanded segment budget"):
        osu_readback.read_osb(osb)


def test_instant_command_takes_its_final_value_at_the_boundary(tmp_path: Path) -> None:
    _delivery(tmp_path, [(2, 3)])
    osb = tmp_path / "test.osb"
    osb.write_text(osb.read_text().replace("_F,0,0,100,1,1", "_F,0,10,10,0,1"))
    (sprite,) = osu_readback.read_osb(osb)
    assert osu_readback._track(sprite, "F", 9, ()) == (0,)
    assert osu_readback._track(sprite, "F", 10, ()) == (1,)
