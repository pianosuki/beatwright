"""Read storyboard sprites and commands for offline conversion.

The parser preserves declaration order and shorthand without opening artwork
or running project Python. Conversion to native curves rejects overlapping tracks.
"""

from __future__ import annotations

import csv
import hashlib
import io
import math
import re
import struct
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Self, cast

from beatwright.model.curves import Ease

if TYPE_CHECKING:
    from beatwright.author import Curve, Image, PropertyValue, Step, Tween

WIDTHS = {"M": 2, "V": 2, "MX": 1, "MY": 1, "S": 1, "R": 1, "F": 1, "C": 3}
LAYERS = ("Background", "Foreground")
_CONVERTIBLE = frozenset({"M", "V", "R", "F", "C"})
MAX_ANIMATION_FRAMES = 240
MAX_FRAME_DELAY = 1000
EASINGS = {
    0: Ease.LINEAR,
    4: Ease.OUT_QUAD,
    12: Ease.IN_QUINT,
    13: Ease.OUT_QUINT,
    17: Ease.IN_OUT_SINE,
}
MAX_RECORD_CHARS = 256 * 1024
MAX_SOURCE_BYTES = 32 * 1024 * 1024
MAX_SPRITES = 16384
MAX_COMMANDS = 512000
MAX_SEGMENTS = 2 * 1024 * 1024
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z")
_INTEGER = re.compile(r"[+-]?[0-9]+\Z")


@dataclass(frozen=True, slots=True)
class SourceSegment:
    """One command interval after expanding a shorthand point list."""

    start: int
    end: int
    first: tuple[float, ...]
    last: tuple[float, ...]
    easing: int
    line: int
    index: int


@dataclass(frozen=True, slots=True)
class SourceCommand:
    """A sprite command as written, with its source line and unexpanded points."""

    code: str
    easing: int
    start: int
    end: int
    points: tuple[tuple[float, ...], ...]
    line: int
    raw: str

    @property
    def segment_count(self: Self) -> int:
        """Count the intervals the point list expands into."""
        return max(1, len(self.points) - 1)

    def segments(self: Self) -> Iterator[SourceSegment]:
        """Expand shorthand using the first interval's duration for each pair."""
        duration = self.end - self.start
        points = self.points if len(self.points) > 1 else self.points * 2
        for index in range(len(points) - 1):
            yield SourceSegment(
                self.start + index * duration,
                self.end + index * duration,
                points[index],
                points[index + 1],
                self.easing,
                self.line,
                index,
            )


@dataclass(frozen=True, slots=True)
class SourceSprite:
    """A centered sprite declaration and the commands listed under it."""

    ordinal: int
    line: int
    asset: str
    position: tuple[float, float]
    commands: tuple[SourceCommand, ...]
    layer: str = "Background"
    frames: tuple[str, ...] = ()
    frame_delay: int = 0

    @property
    def window(self: Self) -> tuple[int, int]:
        """Return the earliest start and latest expanded end in milliseconds."""
        if not self.commands:
            raise ValueError(f"Line {self.line}: sprite has no commands")
        return (
            min(c.start for c in self.commands),
            max(c.start + (c.end - c.start) * c.segment_count for c in self.commands),
        )

    def track(self: Self, code: str) -> tuple[SourceSegment, ...]:
        """Collect the expanded commands for a property in source order."""
        return tuple(segment for c in self.commands if c.code == code for segment in c.segments())


@dataclass(frozen=True, slots=True)
class SourceStoryboard:
    """Parsed sprites in declaration order and the hash of their source bytes."""

    sha256: str
    sprites: tuple[SourceSprite, ...]

    @property
    def assets(self: Self) -> tuple[str, ...]:
        """List distinct artwork paths in the order they are first referenced."""
        return tuple(dict.fromkeys(s.asset for s in self.sprites))


def _numbers(fields: Sequence[str], line: int) -> tuple[float, ...]:
    if any(_NUMBER.fullmatch(value.strip()) is None for value in fields):
        raise ValueError(f"Line {line}: expected finite decimal numbers")
    try:
        values = tuple(float(value) for value in fields)
    except ValueError as error:
        raise ValueError(f"Line {line}: expected finite numbers") from error
    if any(not math.isfinite(value) for value in values):
        raise ValueError(f"Line {line}: expected finite numbers")
    return values


def parse_storyboard(
    data: bytes,
    *,
    max_sprites: int | None = None,
    max_commands: int | None = None,
    max_segments: int | None = None,
) -> SourceStoryboard:
    """Parse the sprite and command subset osu! storyboards share, without assets.

    Args:
        data: Storyboard bytes, optionally starting with a byte order mark.
        max_sprites: Maximum number of sprite declarations.
        max_commands: Maximum number of command lines.
        max_segments: Intervals the shorthand point lists may expand into.

    Raises:
        ValueError: The source is malformed, unsafe, or beyond a bound.
    """
    if type(data) is not bytes or len(data) > MAX_SOURCE_BYTES:
        raise ValueError("Storyboard source requires at most 32 MiB of bytes")
    sprite_limit = MAX_SPRITES if max_sprites is None else max_sprites
    command_limit = MAX_COMMANDS if max_commands is None else max_commands
    segment_limit = MAX_SEGMENTS if max_segments is None else max_segments
    sprites: list[SourceSprite] = []
    commands: list[SourceCommand] = []
    header: tuple[int, str, tuple[float, float], str, tuple[str, ...], int] | None = None
    command_count = segment_count = 0
    in_events = False

    def finish() -> None:
        if header is not None:
            line_number, asset, position, layer, frames, delay = header
            sprites.append(
                SourceSprite(
                    len(sprites),
                    line_number,
                    asset,
                    position,
                    tuple(commands),
                    layer,
                    frames,
                    delay,
                )
            )

    for line, raw in enumerate(io.StringIO(data.decode("utf-8-sig"), newline=None), 1):
        if len(raw) > MAX_RECORD_CHARS:
            raise ValueError(f"Line {line}: storyboard record exceeds 256 Ki characters")
        raw = raw.removesuffix("\n")
        if not raw.strip() or raw.startswith("//"):
            continue
        if raw == "[Events]" and not in_events:
            in_events = True
            continue
        if not in_events:
            raise ValueError(f"Line {line}: expected [Events]")
        # Command lines start with a space or underscore to distinguish them from declarations.
        prefixed = raw[0].isspace() or raw[0] == "_"
        try:
            fields = next(
                csv.reader([raw.strip().lstrip("_") if prefixed else raw.strip()], strict=True)
            )
        except csv.Error as error:
            raise ValueError(f"Line {line}: malformed CSV") from error
        if fields[0] in ("Sprite", "Animation") and not prefixed:
            frames: tuple[str, ...] = ()
            delay = 0
            if fields[0] == "Sprite":
                if len(fields) != 6 or fields[1] not in LAYERS or fields[2] != "Centre":
                    raise ValueError(f"Line {line}: unsupported sprite declaration")
                layer = fields[1]
            else:
                if len(fields) != 9 or fields[1:3] != ["Foreground", "Centre"]:
                    raise ValueError(f"Line {line}: unsupported animation declaration")
                if any(_INTEGER.fullmatch(value.strip()) is None for value in fields[6:8]):
                    raise ValueError(f"Line {line}: animation frames and delay must be integers")
                count, delay = int(fields[6]), int(fields[7])
                if (
                    not 1 <= count <= MAX_ANIMATION_FRAMES
                    or not 1 <= delay <= MAX_FRAME_DELAY
                    or fields[8] != "LoopOnce"
                ):
                    raise ValueError(f"Line {line}: unsafe animation bounds")
                layer = fields[1]
                frames = tuple(f"{fields[3][:-4]}{index}.png" for index in range(count))
            path = PurePosixPath(fields[3])
            if (
                not fields[3]
                or not path.parts
                or path.is_absolute()
                or path.as_posix() != fields[3]
                or any(p in (".", "..") for p in path.parts)
                or "\\" in fields[3]
                or ":" in fields[3]
                or any(ord(character) < 32 or ord(character) == 127 for character in fields[3])
            ):
                raise ValueError(f"Line {line}: unsafe artwork path")
            finish()
            if len(sprites) >= sprite_limit:
                raise ValueError("Storyboard exceeds 16384 sprites")
            x, y = _numbers(fields[4:6], line)
            header = (line, fields[3], (x, y), layer, frames, delay)
            commands = []
            continue
        code = fields[0]
        if header is None or not prefixed or code not in WIDTHS or len(fields) < 5:
            raise ValueError(f"Line {line}: unsupported storyboard command")
        try:
            if any(
                _INTEGER.fullmatch(value.strip()) is None for value in fields[1:4] if value != ""
            ):
                raise ValueError("Nondecimal integer")
            easing = int(fields[1])
            start = int(fields[2])
            end = int(fields[3]) if fields[3] else start
        except ValueError as error:
            raise ValueError(f"Line {line}: command times and easing must be integers") from error
        if easing not in EASINGS or not 0 <= start <= end <= 2147483647:
            raise ValueError(f"Line {line}: unsupported easing or command time")
        width = WIDTHS[code]
        value_count = len(fields) - 4
        if value_count % width or not 1 <= value_count // width <= 4096:
            raise ValueError(f"Line {line}: invalid {code} point count")
        expanded_count = max(1, value_count // width - 1)
        if command_count >= command_limit or segment_count + expanded_count > segment_limit:
            raise ValueError("Storyboard exceeds its command or expanded segment budget")
        if start == end and value_count // width > 2:
            raise ValueError(f"Line {line}: repeated shorthand needs a positive duration")
        expanded_end = start + (end - start) * expanded_count
        if expanded_end > 2147483647:
            raise ValueError(f"Line {line}: shorthand exceeds the command time bound")
        values = _numbers(fields[4:], line)
        points = tuple(values[i : i + width] for i in range(0, len(values), width))
        commands.append(SourceCommand(code, easing, start, end, points, line, raw))
        command_count += 1
        segment_count += expanded_count
    finish()
    if not in_events or not sprites:
        raise ValueError("Storyboard requires an Events section and sprites")
    return SourceStoryboard(hashlib.sha256(data).hexdigest(), tuple(sprites))


def native_image(sprite: SourceSprite, asset_ref: str, pixel_size: tuple[int, int]) -> Image:
    """Convert a source sprite to native curves on the 960x540 canvas.

    A superseded instantaneous command still sets the property's value before
    its first command.

    Args:
        sprite: The source sprite and its commands.
        asset_ref: Content reference for the PNG produced by the converter.
        pixel_size: Captured image width and height.

    Raises:
        ValueError: Property commands overlap or image dimensions are invalid.
    """
    from beatwright.author import Image, Transform, at_ms, curve, rad, step, tween
    from beatwright.model.curves import Color, ColorSpace, SourceSpan

    if sprite.layer != "Background" or sprite.frames:
        raise ValueError(f"Line {sprite.line}: only Background/Centre sprites convert")
    if unsupported := sorted({c.code for c in sprite.commands} - set(WIDTHS) & _CONVERTIBLE):
        raise ValueError(f"Line {sprite.line}: {', '.join(unsupported)} does not convert")

    def position(value: tuple[float, ...]) -> tuple[float, float]:
        return (480 + (value[0] - 320) * 9 / 8, value[1] * 9 / 8)

    def paint(value: tuple[float, ...]) -> Color:
        red, green, blue = value
        return Color(red / 255, green / 255, blue / 255, 1, ColorSpace.ENCODED_SRGB)

    def track[T: PropertyValue](
        code: str, default: tuple[float, ...], convert: Callable[[tuple[float, ...]], T]
    ) -> T | Curve:
        segments = sorted(sprite.track(code), key=lambda s: (s.start, s.line, s.index))
        if not segments:
            return convert(default)
        original_first = segments[0].first
        default_value = convert(original_first)
        # At a shared start time, a later command supersedes an earlier point
        # command. The first command's initial value still sets the pre-roll.
        segments = [
            segment
            for index, segment in enumerate(segments)
            if not (
                segment.start == segment.end
                and index + 1 < len(segments)
                and segments[index + 1].start == segment.start
            )
        ]
        previous = None
        for segment in segments:
            if previous is not None and (
                segment.start < previous.end or segment.start == previous.start
            ):
                raise ValueError(
                    f"Line {segment.line}: overlapping {code} commands need normalization"
                )
            previous = segment
        first_bits = tuple(struct.pack(">d", value) for value in original_first)
        if all(
            tuple(struct.pack(">d", value) for value in point) == first_bits
            for segment in segments
            for point in (segment.first, segment.last)
        ):
            return default_value
        entries: list[Step | Tween] = []
        for segment in segments:
            source = SourceSpan("storyboard.osb", segment.line)
            if segment.start == segment.end:
                entries.append(step(at_ms(segment.start), convert(segment.last), source=source))
            else:
                entries.append(
                    tween(
                        at_ms(segment.start),
                        at_ms(segment.end),
                        convert(segment.first),
                        convert(segment.last),
                        EASINGS[segment.easing],
                        source=source,
                    )
                )
        return curve(default_value, tuple(entries))

    if (
        type(pixel_size) is not tuple
        or len(pixel_size) != 2
        or any(type(v) is not int or not 1 <= v <= 16384 for v in pixel_size)
    ):
        raise ValueError("Native sprite requires positive captured pixel dimensions")
    start, end = sprite.window
    return Image(
        f"source_{sprite.ordinal}",
        (at_ms(start), at_ms(end)),
        pixel_size[0] * 9 / 8,
        pixel_size[1] * 9 / 8,
        asset_ref,
        transform=Transform(
            position=track("M", sprite.position, position),
            scale=track("V", (1, 1), lambda value: cast("tuple[float, float]", tuple(value))),
            rotation=track("R", (0,), lambda v: rad(v[0])),
        ),
        opacity=track("F", (1,), lambda v: v[0]),
        tint=track("C", (255, 255, 255), paint),
        order=sprite.ordinal,
    )
