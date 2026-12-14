"""Reusable lighting and panorama data for connected paths."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Literal, Self


def _alpha(value: float) -> float:
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ValueError("Path opacity must be between zero and one")
    return value


@dataclass(frozen=True, slots=True)
class Panorama:
    """One repeating longitude band of row-major gray8 pixels shared by a clip."""

    width: int
    height: int
    pixels: bytes = field(repr=False)
    _digest: bytes = field(init=False, repr=False)

    def __post_init__(self: Self) -> None:
        for value in (self.width, self.height):
            if type(value) is not int or not 2 <= value <= 16_384:
                raise ValueError("Panorama dimensions must be integers from 2 to 16384")
        if (
            type(self.pixels) is not bytes
            or len(self.pixels) != self.width * self.height
            or len(self.pixels) > 1 << 24
        ):
            raise ValueError("Panorama needs one gray8 byte per pixel, up to 16 MiB")
        digest = hashlib.sha256(f"panorama/{self.width}/{self.height}\0".encode())
        digest.update(self.pixels)
        object.__setattr__(self, "_digest", digest.digest())


def _triple(value: tuple[float, float, float]) -> bool:
    return (
        isinstance(value, tuple) and len(value) == 3 and all(type(x) in (float, int) for x in value)
    )


@dataclass(frozen=True, slots=True)
class PathTint:
    """Pull highlights toward a Y, U, V color before subsampling chroma.

    The strength is `opacity * min(1, gain * coverage)` before inversion.
    The optional ring gives a radius and falloff width in canvas units, then
    the fraction of the strength that remains away from the ring.
    """

    yuv: tuple[float, float, float]
    opacity: float = 1.0
    gain: float = 1.0
    ring: tuple[float, float, float] | None = None

    def __post_init__(self: Self) -> None:
        if not _triple(self.yuv) or any(not 0 <= n <= 255 for n in self.yuv):
            raise ValueError("Tint needs three YUV code values in [0, 255]")
        _alpha(self.opacity)
        if type(self.gain) not in (int, float) or not 0 <= self.gain <= 64:
            raise ValueError("Tint gain must be in [0, 64]")
        if self.ring is not None and (
            not _triple(self.ring)
            or not -1e7 <= self.ring[0] <= 1e7
            or not 1e-6 <= self.ring[1] <= 1e7
            or not 0 <= self.ring[2] <= 1
        ):
            raise ValueError("Tint ring needs a radius, positive width and base in [0, 1]")


@dataclass(frozen=True, slots=True)
class PathExposure:
    """Output levels and optional outward wipe from the reverse levels.

    The wipe pair gives the outer radius and feather width in canvas units.
    A block of two shares one radial weight across each 2 by 2 output block.
    Cross glow takes strength and two sampling distances in canvas units.
    Fade mixes both grayscale levels toward (target, amount) before tinting.
    """

    dark: int = 0
    light: int = 255
    wipe: tuple[float, float] | None = None
    block: Literal[1, 2] = 1
    fade: tuple[int, float] | None = None
    cross_glow: tuple[float, float, float] | None = None
    tint: PathTint | None = None

    def __post_init__(self: Self) -> None:
        if any(type(n) is not int or not 0 <= n <= 255 for n in (self.dark, self.light)):
            raise ValueError("Exposure levels must be integers from 0 to 255")
        if type(self.block) is not int or self.block not in (1, 2):
            raise ValueError("Exposure block must be 1 or 2")
        if self.wipe is not None and (
            not isinstance(self.wipe, tuple)
            or len(self.wipe) != 2
            or any(type(x) not in (int, float) for x in self.wipe)
            or not -1e7 <= self.wipe[0] <= 1e7
            or not 1e-6 <= self.wipe[1] <= 1e7
        ):
            raise ValueError("Wipe needs a finite radius and positive feather width")
        if self.fade is not None and (
            not isinstance(self.fade, tuple)
            or len(self.fade) != 2
            or type(self.fade[0]) is not int
            or not 0 <= self.fade[0] <= 255
            or type(self.fade[1]) not in (float, int)
            or not 0 <= self.fade[1] <= 1
        ):
            raise ValueError("Fade needs an integer gray level and an amount in [0, 1]")
        if self.cross_glow is not None and (
            not _triple(self.cross_glow)
            or not 0 <= self.cross_glow[0] <= 1
            or not 1e-6 <= self.cross_glow[1] <= self.cross_glow[2] <= 16_384
        ):
            raise ValueError("Cross glow needs a strength in [0, 1] and near and far distances")
        if self.tint is not None and not isinstance(self.tint, PathTint):
            raise ValueError("Use a PathTint to set the highlight color")
