"""Glyph paint partitions and the raster limits they are admitted against."""

from dataclasses import dataclass

MAX_GLYPHS = 4096
MAX_SPANS = 256
MAX_SLOTS = 16
MAX_MASK_WIDTH = 8192
MAX_MASK_HEIGHT = 4096
MAX_MASK_PIXELS = 16 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class PaintPartition:
    """A contiguous range of glyphs using the same paint slot."""

    first: int
    stop: int
    slot: int
