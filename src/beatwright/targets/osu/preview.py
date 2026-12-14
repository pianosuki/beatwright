"""Inspect the pixels of a flat linear export without running the project."""

from __future__ import annotations

import stat
from typing import TYPE_CHECKING, Self

from PIL import Image

from beatwright.runtime.engine import native_module

from .samples import sample_storyboard
from .set_budget import _check_name
from .stream import _TEXTURE

if TYPE_CHECKING:
    from pathlib import Path

    from .samples import FrameSample, SampleReport

_MAX_PIXELS = 16 * 1024 * 1024
_MAX_BYTES = 64 * 1024 * 1024


class SpritePreview:
    """Read a trusted, stationary folder with one linear .osb and its PNGs.

    Each query scans the whole file once. Reuse this object across frames
    to keep the textures in memory. Create a new one after editing assets.
    """

    def __init__(self: Self, folder: Path) -> None:
        atlas = getattr(native_module(), "_SpriteAtlas", None)
        if atlas is None:
            raise ValueError("Update beatwright-engine to preview flat sprite files")
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError("Use a regular sprite directory")
        self._folder = folder.resolve(strict=True)
        files = (p for p in self._folder.iterdir() if p.suffix.lower() == ".osb")
        board = next(files, None)
        if (
            board is None
            or next(files, None) is not None
            or board.is_symlink()
            or not board.is_file()
        ):
            raise ValueError("Expected exactly one regular .osb file")
        self._board = board
        self._atlas = atlas()
        self._ids: dict[str, int] = {}
        self._bytes = 0
        self._pixels = 0

    @property
    def source(self: Self) -> Path:
        """The single storyboard in the selected package."""
        return self._board

    def sample(self: Self, times: tuple[int, ...]) -> SampleReport:
        """Read sorted millisecond timestamps. Open images only at draw time."""
        return sample_storyboard(self._board, times)

    def _texture(self: Self, name: str) -> int:
        if name in self._ids:
            return self._ids[name]
        if len(name) > 240 or not _TEXTURE.fullmatch(name):
            raise ValueError(f"Unsafe sprite texture name {name!r}")
        path = self._folder
        for part in name.split("/"):
            _check_name(part)
            path /= part
            if path.is_symlink() or path.is_junction():
                raise ValueError(f"Linked sprite texture {name!r}")
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Expected regular PNG {name!r}")
        if len(self._ids) >= 1024 or self._bytes + info.st_size > _MAX_BYTES:
            raise ValueError("Preview accepts at most 1024 PNGs totaling 64 MiB")
        with Image.open(path, formats=("PNG",)) as image:
            pixels = image.width * image.height
            if max(image.size) > 4096 or self._pixels + pixels > _MAX_PIXELS:
                raise ValueError("Texture exceeds 4096 pixels per side or 16 megapixels total")
            if getattr(image, "is_animated", False):
                raise ValueError(f"Use a static PNG for {name!r}")
            raw = image.convert("RGBA").tobytes()
            index: int = self._atlas.add(image.width, image.height, raw)
        self._bytes += info.st_size
        self._pixels += pixels
        self._ids[name] = index
        return index

    def draw(self: Self, frame: FrameSample, *, width: int = 1280) -> Image.Image:
        """Composite one sample in source order over black at a 16:9 resolution.

        Filter premultiplied colors bilinearly. This diagnostic uses pixel
        centers and full resolution textures. Clients can choose other
        filtering, blend rounding, timing or scaling.
        """
        if type(width) is not int or width % 16 or not 16 <= width <= 3840:
            raise ValueError("Use a multiple of 16 between 16 and 3840 pixels")
        if len(frame.sprites) > 262144:
            raise ValueError("Too many sprites in one preview")
        rows = [
            (
                self._texture(sprite.name.replace("\\", "/")),
                (
                    sprite.x,
                    sprite.y,
                    sprite.w_scale,
                    sprite.h_scale,
                    sprite.angle,
                    sprite.opacity,
                    sprite.red,
                    sprite.green,
                    sprite.blue,
                ),
            )
            for sprite in frame.sprites
        ]
        data = self._atlas.draw(width, rows)
        return Image.frombytes("RGB", (width, width // 16 * 9), data)
