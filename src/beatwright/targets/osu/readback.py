"""Read back a delivered storyboard with the shared source reader."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from pathlib import Path
from typing import NotRequired, TypedDict

from PIL import Image

from beatwright.imports.storyboard import (
    MAX_COMMANDS,
    MAX_SEGMENTS,
    MAX_SOURCE_BYTES,
    MAX_SPRITES,
    parse_storyboard,
)
from beatwright.targets.osu.canvas import REFERENCE_SIZE
from beatwright.targets.osu.raster import RasterWorkLedger, composite_sprite

type _Command = tuple[str, int, int, list[float], str]


class _Sprite(TypedDict):
    """One parsed storyboard declaration and its animation commands."""

    layer: str
    path: str
    x: float
    y: float
    commands: list[_Command]
    paths: NotRequired[tuple[str, ...]]
    frame_delay: NotRequired[int]


_ASSET = re.compile(r"sb/[0-9a-f]{64}\.png")
_COMMANDS = {"M": 4, "MX": 2, "MY": 2, "V": 4, "S": 2, "R": 2, "F": 2, "C": 6}
_EASING: dict[str, Callable[[float], float]] = {
    "0": lambda t: t,
    "4": lambda t: t * (2 - t),
    "12": lambda t: t**5,
    "13": lambda t: 1 - (1 - t) ** 5,
    "17": lambda t: math.sin(math.pi * t / 2) ** 2,
}
_SCALE = 480 / REFERENCE_SIZE[1]
_MAX_ANIMATION_RASTER_PIXELS = 32 * 1024 * 1024
_MAX_DELIVERY_RASTER_PIXELS = 32 * 1024 * 1024
_MAX_DELIVERY_TEXTURES = 4096


def read_osb(path: Path) -> list[_Sprite]:
    """Parse a delivered storyboard and validate its packaged assets.

    Use the shared storyboard reader for declarations and commands, then check the files
    required by the delivery.
    """
    with path.open("rb") as file:
        data = file.read(MAX_SOURCE_BYTES + 1)
    if len(data) > MAX_SOURCE_BYTES:
        raise ValueError("Storyboard exceeds the readback byte limit")
    source = parse_storyboard(
        data,
        max_sprites=MAX_SPRITES,
        max_commands=MAX_COMMANDS,
        max_segments=MAX_SEGMENTS,
    )
    sprites: list[_Sprite] = []
    assets: set[str] = set()
    for sprite in source.sprites:
        if _ASSET.fullmatch(sprite.asset) is None:
            raise ValueError(f"Line {sprite.line}: unsafe sprite path")
        # Frame names are derived from the declared asset, so they inherit its check.
        assets.update(sprite.frames or (sprite.asset,))
        if len(assets) > _MAX_DELIVERY_TEXTURES:
            raise ValueError("Delivery exceeds the readback texture count bound")
        parsed = _Sprite(
            layer=sprite.layer,
            path=sprite.asset,
            x=sprite.position[0],
            y=sprite.position[1],
            commands=[
                (
                    command.code,
                    segment.start,
                    segment.end,
                    [*segment.first, *segment.last],
                    str(segment.easing),
                )
                for command in sprite.commands
                for segment in command.segments()
            ],
        )
        if sprite.frames:
            parsed["paths"] = sprite.frames
            parsed["frame_delay"] = sprite.frame_delay
        sprites.append(parsed)
    return sorted(sprites, key=lambda sprite: sprite["layer"] != "Background")


def referenced_assets(sprites: list[_Sprite]) -> set[str]:
    """Collect every texture referenced by the parsed storyboard sprites."""
    return {path for sprite in sprites for path in sprite.get("paths", [sprite["path"]])}


def _track(
    sprite: _Sprite, code: str, time_ms: int, default: tuple[float, ...]
) -> tuple[float, ...]:
    commands = [command for command in sprite["commands"] if command[0] == code]
    if not commands:
        return default
    eligible = [command for command in commands if command[1] <= time_ms]
    command = eligible[-1] if eligible else commands[0]
    _, start, end, values, easing = command
    size = len(values) // 2
    first, second = values[:size], values[size:]
    if start == end:
        return tuple(first if time_ms < start else second)
    fraction = _EASING[easing](min(1, max(0, (time_ms - start) / (end - start))))
    return tuple(a + (b - a) * fraction for a, b in zip(first, second, strict=True))


def _active_texture(sprite: _Sprite, time_ms: int) -> tuple[str, float] | None:
    commands = sprite["commands"]
    if not commands:
        return None
    start = min(command[1] for command in commands)
    end = max(command[2] for command in commands)
    if not start <= time_ms <= end:
        return None
    alpha = _track(sprite, "F", time_ms, (1,))[0]
    if alpha <= 0:
        return None
    if "paths" in sprite:
        paths = sprite["paths"]
        index = min(len(paths) - 1, (time_ms - start) // sprite["frame_delay"])
        return paths[index], alpha
    return sprite["path"], alpha


def load_delivery(
    folder: Path, *, time_ms: int | None = None
) -> tuple[list[_Sprite], dict[str, Image.Image]]:
    """Validate package paths and load the textures needed for the requested stills."""
    paths = sorted(folder.glob("*.osb"))
    if len(paths) != 1:
        raise ValueError("Readback folder must contain exactly one .osb")
    sprites = read_osb(paths[0])
    actual = {
        str(path.relative_to(folder)).replace("\\", "/") for path in (folder / "sb").glob("*.png")
    }
    if referenced_assets(sprites) != actual:
        raise ValueError("Referenced and packaged storyboard assets differ")
    animation_paths = {path for sprite in sprites for path in sprite.get("paths", [])}
    if time_ms is not None:
        actual = {active[0] for sprite in sprites if (active := _active_texture(sprite, time_ms))}
    animation_pixels = total_pixels = 0
    admitted_sizes: dict[str, tuple[int, int]] = {}
    # Admit every unique decoded source before converting even the first PNG.
    # Static and animation references share one retained-texture allocation.
    for path in sorted(actual):
        with Image.open(folder / path) as image:
            pixels = image.width * image.height
            admitted_sizes[path] = image.size
            total_pixels += pixels
            if path in animation_paths:
                animation_pixels += pixels
            if animation_pixels > _MAX_ANIMATION_RASTER_PIXELS:
                raise ValueError("Animation frames exceed the storyboard raster pixel budget")
            if total_pixels > _MAX_DELIVERY_RASTER_PIXELS:
                raise ValueError("Delivery exceeds the readback raster pixel budget")
    textures: dict[str, Image.Image] = {}
    try:
        for path in actual:
            with Image.open(folder / path) as image:
                if image.size != admitted_sizes[path]:
                    raise ValueError(f"Storyboard texture changed during readback at {path}")
                textures[path] = image.convert("RGBA")
    except BaseException:
        for texture in textures.values():
            texture.close()
        raise
    return sprites, textures


def render_loaded_frame(
    sprites: list[_Sprite],
    textures: dict[str, Image.Image],
    time_ms: int,
    *,
    transparent: bool = False,
) -> Image.Image:
    """Rasterize one parsed delivery frame at the native 960x540 stage size."""
    if type(transparent) is not bool:
        raise TypeError("transparent requires bool")
    frame = Image.new("RGBA", REFERENCE_SIZE, (0, 0, 0, 0) if transparent else "#0c1520")
    ledger = RasterWorkLedger()
    for sprite in sprites:
        active = _active_texture(sprite, time_ms)
        if active is None:
            continue
        path, alpha = active
        image = textures[path]
        x = _track(sprite, "MX", time_ms, (sprite["x"],))[0]
        y = _track(sprite, "MY", time_ms, (sprite["y"],))[0]
        x, y = _track(sprite, "M", time_ms, (x, y))
        scale = _track(sprite, "S", time_ms, (1,))[0]
        sx, sy = _track(sprite, "V", time_ms, (scale, scale))
        angle = _track(sprite, "R", time_ms, (0,))[0]
        red, green, blue = _track(sprite, "C", time_ms, (255, 255, 255))
        color = (red, green, blue)
        stage_x = REFERENCE_SIZE[0] / 2 + (x - 320) / _SCALE
        stage_y = y / _SCALE
        composite_sprite(
            frame,
            image,
            (stage_x, stage_y),
            (sx / _SCALE, sy / _SCALE),
            angle,
            color,
            alpha,
            ledger=ledger,
        )
    return frame


def render_osb_frame(folder: Path, time_ms: int) -> Image.Image:
    """Validate and rasterize a built package at one project timestamp."""
    sprites, textures = load_delivery(folder, time_ms=time_ms)
    return render_loaded_frame(sprites, textures, time_ms)
