"""Check sample order, PNG admission and pixel coordinates of the offline preview."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from PIL import Image

from beatwright.targets.osu.preview import SpritePreview
from beatwright.targets.osu.samples import FrameSample, SpriteSample

if TYPE_CHECKING:
    from pathlib import Path


def _package(root: Path) -> SpritePreview:
    (root / "sb").mkdir()
    # Work at 1280 x 720. A 2 x 2 texture at twice its usual scale covers 6 x 6 pixels.
    (root / "one.osb").write_bytes(
        b'[Events]\nSprite,Background,Centre,"sb/title.png",320,240\n'
        b" V,0,0,900,2,2\n C,0,0,,200,120,40\n"
        b'Sprite,Background,Centre,"sb\\title.png",320,240\n'
        b" V,0,150,250,1,1\n C,0,150,,100,80,20\n F,0,150,250,0.5\n"
    )
    Image.new("RGBA", (2, 2), (255, 255, 255, 255)).save(root / "sb/title.png")
    return SpritePreview(root)


def test_draw_order_and_inclusive_lifetimes(tmp_path: Path) -> None:
    preview = _package(tmp_path)
    frames = preview.sample((-1, 0, 250, 251, 901)).frames
    first, early, middle, later, last = (preview.draw(f) for f in frames)
    assert first.getbbox() is None
    assert early.size == (1280, 720)
    assert early.getbbox() == (637, 357, 643, 363)
    assert early.getpixel((640, 360)) == (200, 120, 40)
    assert middle.getpixel((640, 360)) == (150, 100, 30)
    assert middle.getpixel((637, 357)) == (200, 120, 40)
    assert later.tobytes() == early.tobytes()
    assert last.getbbox() is None
    assert preview.draw(frames[2], width=960).size == (960, 540)


def test_preview_clips_at_the_canvas_and_reuses_uploaded_art(tmp_path: Path) -> None:
    preview = _package(tmp_path)
    sprite = SpriteSample(1, "sb/title.png", 320, 0, 40, 20, 0, 1, 250, 0, 0)
    frame = FrameSample(1, (sprite,))
    image = preview.draw(frame)
    assert image.getbbox() == (580, 0, 700, 30)
    (tmp_path / sprite.name).unlink()
    assert preview.draw(frame).tobytes() == image.tobytes()
    with pytest.raises(FileNotFoundError):
        SpritePreview(tmp_path).draw(frame)
    with pytest.raises(ValueError, match="multiple"):
        preview.draw(frame, width=0)
    with pytest.raises(ValueError, match="range"):
        preview.draw(FrameSample(1, (replace(sprite, angle=float("nan")),)))


@pytest.mark.parametrize(
    "name", ["../a.png", "sb/../a.png", "/a.png", "sb/a.jpg", "C:/a.png", "aux.png"]
)
def test_reject_unsafe_texture_names(tmp_path: Path, name: str) -> None:
    preview = _package(tmp_path)
    sprite = SpriteSample(1, name, 320, 240, 1, 1, 0, 1, 255, 255, 255)
    with pytest.raises(ValueError, match="Unsafe"):
        preview.draw(FrameSample(0, (sprite,)))


def test_preview_rejects_ambiguous_boards_and_linked_pngs(tmp_path: Path) -> None:
    preview = _package(tmp_path)
    sample = preview.sample((0,)).frames[0]
    original = tmp_path / "sb/title.png"
    target = tmp_path / "real.png"
    original.rename(target)
    original.symlink_to(target)
    with pytest.raises(ValueError, match="Linked"):
        preview.draw(sample)
    (tmp_path / "two.OSB").write_bytes(b"[Events]\n")
    with pytest.raises(ValueError, match="exactly one"):
        SpritePreview(tmp_path)


def test_reject_large_or_disguised_images(tmp_path: Path) -> None:
    preview = _package(tmp_path)
    sample = preview.sample((0,)).frames[0]
    path = tmp_path / "sb/title.png"
    Image.new("L", (4097, 1)).save(path)
    with pytest.raises(ValueError, match="4096"):
        preview.draw(sample)
    Image.new("L", (1, 1)).save(path, format="JPEG")
    with pytest.raises(OSError):
        preview.draw(sample)
