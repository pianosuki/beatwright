"""Generate the white-on-alpha sprites referenced by the storyboard."""

from __future__ import annotations

import os
from array import array
from cmath import rect
from itertools import pairwise
from math import cos, exp, hypot, pi, sin, sqrt
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from geomotif.motifs import PoincarePentagons
from PIL import Image, ImageDraw, ImageFont

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from geomotif.motifs import PoincareTile

type _DiskTile = tuple[complex, tuple[complex, ...]]

_DUST = Path(__file__).resolve().parents[1] / "film" / "dust.png"

# PCG64 (state, increment) pairs for NumPy seeds 823 and 912. Keep the streams
# independent to reproduce the texture samples.
_SPLIT_STREAM = (255903947932324874241177454152289414289, 26736182544893113016392715926854430569)
_SKY_STREAM = (272330037861486003981651774212450979835, 43672681182481451195926296873683041867)
_PCG_MULTIPLIER = 47026247687942121848144207491837523525
_MASK64 = (1 << 64) - 1
_MASK128 = (1 << 128) - 1


def _random(stream: tuple[int, int]) -> Iterator[float]:
    """Yield PCG XSL RR 128/64 uniform samples in [0, 1)."""
    state, increment = stream
    while True:
        state = (state * _PCG_MULTIPLIER + increment) & _MASK128
        mixed = (state >> 64) ^ (state & _MASK64)
        rotation = state >> 122
        bits = ((mixed >> rotation) | (mixed << (64 - rotation))) & _MASK64
        yield (bits >> 11) * (1 / (1 << 53))


def _unit(value: float) -> float:
    return min(1.0, max(0.0, value))


def _alpha(value: float) -> int:
    # Use half-up rounding here. Python's round sends ties to even.
    return int(255 * _unit(value) + 0.5)


def _sample(size: int, opacity: Callable[[float, float], float]) -> Image.Image:
    axis = [(i + 0.5) / size * 2 - 1 for i in range(size)]
    pixels = bytes(_alpha(opacity(x, y)) for y in axis for x in axis)
    return Image.frombytes("L", (size, size), pixels)


def _save(folder: Path, stem: str, mask: Image.Image, *, optimize: bool = True) -> None:
    rgba = Image.new("RGBA", mask.size, "white")
    rgba.putalpha(mask)
    rgba.save(folder / f"{stem}.png", optimize=optimize)


def _star(x: float, y: float) -> float:
    radius = hypot(x, y)
    return (
        0.17 * exp(-radius * radius * 4)
        + 0.48 * exp(-radius * radius * 39)
        + 0.74 * exp(-radius * radius * 212)
        + 0.68 * exp(-abs(y) * 42 - abs(x) * 3.7)
        + 0.6 * exp(-abs(x) * 48 - abs(y) * 5)
    )


def _basic_masks(folder: Path) -> None:
    _save(folder, "field", Image.new("L", (8, 8), 255))
    east = _sample(384, lambda x, y: (-x - y) * 192 + 0.5)
    _save(folder, "east", east)
    _save(folder, "west", east.transpose(Image.Transpose.FLIP_LEFT_RIGHT))
    _save(folder, "iris", _sample(256, lambda x, y: (0.987 - hypot(x, y)) * 32))
    _save(folder, "dot", _sample(32, lambda x, y: (0.94 - hypot(x, y)) * 7))
    _save(folder, "star", _sample(256, _star))
    for size, stem in ((96, "small"), (288, "ring"), (640, "rim")):

        def ring(x: float, y: float, size: int = size) -> float:
            return 1.3 - abs(hypot(x, y) - 0.96) * size * 0.48

        _save(folder, stem, _sample(size, ring))

    # Beam widths run from decreasing through constant to increasing.
    across = [(i + 0.5) / 256 for i in range(256)]
    heights = [abs(i + 0.5 - 24) for i in range(48)]
    caps = [_unit(min(x, 1 - x) * 256 - 1) for x in across]
    for index in range(7):
        taper = 0.24 * (index - 3)
        half_widths = [22 * (1 + taper * (1 - 2 * x)) / (1 + abs(taper)) for x in across]
        pixels = bytes(
            _alpha(_unit(half_width - y + 0.5) * cap)
            for y in heights
            for half_width, cap in zip(half_widths, caps, strict=True)
        )
        _save(folder, f"b{index}", Image.frombytes("L", (256, 48), pixels))


def _flare(x: float, y: float, distance2: float) -> float:
    light = 0.0
    for radius, opacity in ((21, 0.17), (7, 0.46), (3, 0.69)):
        light += opacity * max(0, 1 - distance2 / radius**2) ** 4 * (1 - light)
    for along, across, length, half in ((x, y, 14, 0.30), (y, x, 8, 0.245)):
        if abs(along) < length:
            stripe = (half * (1 - abs(along) / length) + 0.11 - abs(across)) * 6
            light = max(light, _unit(stripe))
    return max(light, _unit((1.06 - sqrt(distance2)) * 6))


def _lights(folder: Path) -> None:
    axis = [(i + 0.5 - 128) / 6 for i in range(256)]
    flare, mist, coal = bytearray(), bytearray(), bytearray()
    for y in axis:
        for x in axis:
            distance2 = x**2 + y**2
            falloff = max(0, 1 - distance2 / 430) ** 4
            flare.append(_alpha(_flare(x, y, distance2)))
            mist.append(_alpha(falloff))
            coal.append(_alpha(max(0.4 * falloff, _unit((2.1 - sqrt(distance2)) * 6))))
    for stem, pixels in (("flare", flare), ("mist", mist), ("coal", coal)):
        _save(folder, stem, Image.frombytes("L", (256, 256), bytes(pixels)))


def _splits(folder: Path) -> None:
    # The narrow starting ends of these filaments are anchored to the rim.
    random = _random(_SPLIT_STREAM)
    for i in range(12):
        mask = Image.new("L", (768, 288))
        draw = ImageDraw.Draw(mask)
        last = (2, 144)
        for j in range(1, 8):
            point = (
                round(2 + 764 * j / 7),
                round(144 + (2 * next(random) - 1) * 115 * sin(pi * j / 7)),
            )
            draw.line((last, point), fill=255 - 16 * j, width=14 - j)
            last = point
        _save(folder, f"split{i}", mask.resize((192, 72), Image.Resampling.LANCZOS))


def _midpoint(a: complex, b: complex) -> complex:
    relative = (b - a) / (1 - a.conjugate() * b)
    half = relative / (1 + sqrt(max(0, 1 - abs(relative) ** 2)))
    return (half + a) / (1 + a.conjugate() * half)


def _edge(a: complex, b: complex, depth: int) -> Iterator[complex]:
    if depth == 0:
        yield a
        return
    mid = _midpoint(a, b)
    yield from _edge(a, mid, depth - 1)
    yield from _edge(mid, b, depth - 1)


def _disk_key(point: complex) -> tuple[float, float]:
    return round(point.real, 7), round(point.imag, 7)


def _film_reflection(a: complex, b: complex) -> Callable[[complex], complex]:
    # The film reflects in a circle orthogonal to the disk boundary.
    # Geomotif's Möbius transform to a diameter rounds differently.
    det = a.real * b.imag - b.real * a.imag
    if abs(det) < 1e-12:
        return lambda z: z.conjugate() * a / a.conjugate()
    aa, bb = (1 + abs(a) ** 2) * 0.5, (1 + abs(b) ** 2) * 0.5
    center = complex(aa * b.imag - bb * a.imag, bb * a.real - aa * b.real) / det
    radius2 = abs(center) ** 2 - 1
    return lambda z: center + radius2 / (z - center).conjugate()


def _film_tiles(tiles: tuple[PoincareTile, ...]) -> Iterator[_DiskTile]:
    """Reflect Geomotif's ordered patch with the film's floating-point operation order."""
    keys = {_disk_key(complex(*tile.center)) for tile in tiles}
    center_angle, corner_angle = pi / 5, pi / 4
    radius = sqrt(cos(center_angle + corner_angle) / cos(center_angle - corner_angle))
    seed = tuple(rect(radius, pi / 2 + i * 2 * center_angle) for i in range(5))
    reflected: dict[tuple[float, float], _DiskTile] = {(0.0, 0.0): (0j, seed)}
    for tile in tiles:
        center, corners = reflected[_disk_key(complex(*tile.center))]
        yield center, corners
        for a, b in pairwise((*corners, corners[0])):
            reflect = _film_reflection(a, b)
            neighbor = reflect(center)
            key = _disk_key(neighbor)
            if key in keys and key not in reflected:
                reflected[key] = neighbor, tuple(map(reflect, corners))


def _outline(corners: tuple[complex, ...]) -> list[complex]:
    return [point for a, b in pairwise((*corners, corners[0])) for point in _edge(a, b, 3)]


def _disk_coordinates(
    center: complex, outline: list[complex], scale: float
) -> Iterator[tuple[float, float]]:
    # The smaller strokes are Euclidean insets in material coordinates.
    for point in outline:
        inset = center + (point - center) * scale
        yield 1200 + 1194 * inset.real, 1200 + 1194 * inset.imag


def _disk_pixel(coordinate: float, original: float) -> int:
    # Pillow truncates line endpoints. Preserve the film's side of a pixel
    # boundary when the reflection round-off can change that truncation.
    return int(original if abs(coordinate - round(coordinate)) < 1e-8 else coordinate)


def _disk() -> Image.Image:
    mask = Image.new("L", (2400, 2400))
    draw = ImageDraw.Draw(mask)
    tiles = tuple(PoincarePentagons(cutoff=0.984).tiles())
    for tile, (film_center, film_corners) in zip(tiles, _film_tiles(tiles), strict=True):
        center = complex(*tile.center)
        outline = _outline(tuple(complex(*point) for point in tile.corners))
        film_outline = _outline(film_corners)
        for scale, value, width in ((1.0, 255, 5), (0.56, 142, 3)):
            coordinates = _disk_coordinates(center, outline, scale)
            film_coordinates = _disk_coordinates(film_center, film_outline, scale)
            points = [
                (_disk_pixel(x, film_x), _disk_pixel(y, film_y))
                for (x, y), (film_x, film_y) in zip(coordinates, film_coordinates, strict=True)
            ]
            draw.line([*points, points[0]], fill=value, width=width)
    return mask.resize((960, 960), Image.Resampling.LANCZOS)


def _heaven() -> Image.Image:
    width, height = 1792, 1080
    with Image.open(_DUST) as dust:
        if dust.mode != "L" or dust.size != (4096, 768):
            raise ValueError(f"Expected a 4096 by 768 grayscale dust panorama at {_DUST}")
        fog = dust.resize((width, 340), Image.Resampling.BICUBIC)
    sky = array("d", [0.0]) * (width * height)
    sky[370 * width : 710 * width] = array("d", (value / 255 * 0.88 for value in fog.tobytes()))

    random = _random(_SKY_STREAM)
    for _ in range(1100):
        x = int(next(random) * 1780) + 5
        y = int(next(random) * 1068) + 5
        light = next(random)
        for dy in range(2):
            for dx in range(2):
                sky[(y + dy) * width + x + dx] = 0.2 + 0.7 * light
        if light > 0.9:
            # Each arm adds light after the core is replaced. The arms overlap at the core.
            for dy in range(-4, 6):
                for dx in range(2):
                    sky[(y + dy) * width + x + dx] += 0.19
            for dy in range(2):
                for dx in range(-4, 6):
                    sky[(y + dy) * width + x + dx] += 0.19
    return Image.frombytes("L", (width, height), bytes(map(_alpha, sky)))


def _spires(folder: Path) -> None:
    for i, neck in enumerate((45, 38)):
        mask = Image.new("L", (160, 384))
        draw = ImageDraw.Draw(mask)
        for x, y, bottom in ((8, 308, 381), (20, 126, 308), (neck, 5, 126)):
            draw.rectangle((x, y, 159 - x, bottom), fill=40, outline=119, width=2)
            draw.rectangle((x + 2, y + 2, x + 16, bottom - 2), fill=58)
            draw.line((x + 17, y, x + 17, bottom), fill=87, width=2)
            draw.line((x, y, 159 - x, y), fill=135, width=3)
            for seam in range(y + 23, bottom - 4, 23):
                draw.line((x + 20, seam, 155 - x, seam), fill=59, width=1)
        _save(folder, f"spire{i}", mask)


def _street_details(folder: Path, font: ImageFont.FreeTypeFont) -> None:
    wake = Image.new("L", (80, 28))
    draw = ImageDraw.Draw(wake)
    draw.polygon(
        [(2, 15), (14, 11), (39, 10), (56, 7), (77, 11), (62, 14), (42, 14), (22, 17)],
        fill=151,
    )
    draw.polygon([(14, 22), (36, 19), (50, 19), (66, 14), (61, 19), (42, 22)], fill=96)
    draw.line((27, 12, 44, 11, 56, 9), fill=214, width=2)
    _save(folder, "swake", wake.resize((40, 14), Image.Resampling.LANCZOS), optimize=False)

    bar = Image.new("L", (64, 24))
    ImageDraw.Draw(bar).rounded_rectangle((1, 1, 62, 22), radius=3, fill=255)
    _save(folder, "sbar", bar.resize((32, 12), Image.Resampling.LANCZOS), optimize=False)

    for stem, caption, width in (
        ("smade_with", "Made with", 160),
        ("sbeatwright_repo", "github.com/pianosuki/beatwright", 464),
    ):
        mask = Image.new("L", (width, 32))
        ImageDraw.Draw(mask).text((width / 2, 16), caption, font=font, anchor="mm", fill=255)
        _save(folder, stem, mask, optimize=False)


def _choir_glow() -> Image.Image:
    size = 64
    axis = [(2 * i + 1) / size - 1 for i in range(size)]
    edge = exp(-6.8)
    # This recipe uses ties-to-even rounding and removes the glow's baseline.
    pixels = bytes(
        round(255 * max(0.0, (exp(-6.8 * (x**2 + y**2)) - edge) / (1 - edge)))
        for y in axis
        for x in axis
    )
    return Image.frombytes("L", (size, size), pixels)


def _caption_font() -> ImageFont.FreeTypeFont:
    try:
        if filename := os.environ.get("JETBRAINS_MONO_FONT"):
            with Path(filename).open("rb") as font:
                return ImageFont.truetype(font, 24)
        return ImageFont.truetype("JetBrainsMono-Medium.ttf", 24)
    except OSError as error:
        raise OSError(
            "Install JetBrains Mono Medium or set JETBRAINS_MONO_FONT to its TTF path"
        ) from error


def build(target: Path) -> None:
    """Write the 40 sprite PNGs directly into a new or empty directory.

    Uses the film dust panorama and installed JetBrains Mono Medium
    (use JETBRAINS_MONO_FONT to specify its TTF path). All raster dimensions and
    sample counts are fixed. Expected PNG bytes depend on Pillow and its codecs.

    The target's parent must allow directory creation and replacement. The
    complete set replaces the empty directory in one operation on POSIX.
    """
    if target.is_symlink():
        raise ValueError(f"Texture output must be a real directory: {target}")
    if target.exists() and any(target.iterdir()):
        raise FileExistsError(f"Texture output must be empty: {target}")

    font = _caption_font()
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".textures-", dir=target.parent) as temporary:
        folder = Path(temporary) / "sprites"
        folder.mkdir()
        _basic_masks(folder)
        _lights(folder)
        _splits(folder)
        _spires(folder)
        _save(folder, "disk", _disk())
        _save(folder, "heaven", _heaven())
        _save(folder, "qglow", _choir_glow(), optimize=False)
        _street_details(folder, font)
        folder.replace(target)
