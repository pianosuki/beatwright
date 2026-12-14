"""Draw the solo's black field, paired ribbons and accents.

The V6 table defines the paths for both ribbons, the closing seam, travelling
edge highlights and the rupture.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Self, cast

from scenes.character import Character
from scenes.effects import GENERAL, HERO, Texture, canvas_x, canvas_y
from scenes.motion import (
    angle_curve,
    keyframe_curve,
    piecewise,
    sample_times,
    scalar_curve,
    simplified_curve,
    simplified_vec2,
    vec2_curve,
)

from beatwright.author import Curve, Ease, Image, Transform, at_ms, curve, rad, tween

START = 174199
FRACTURE = 188421
RETURN = 216865
SOLO_CHORDS = (
    188421,
    190199,
    191976,
    193754,
    195532,
    197310,
    199088,
    200865,
    202643,
    204421,
    206199,
    207976,
    209754,
    211532,
    213310,
)
SCORE = (
    174199,
    177754,
    181310,
    184865,
    *SOLO_CHORDS,
    208865,
    215088,
    216199,
    216865,
)
SEAM_ANCHORS = (*SCORE, 188650, 193920, 207500, 208055, 208100, 208110, 215532)

SEAM_WIDTH = (
    (174199, 1050),
    (188421, 1050),
    (193754, 1000),
    (195532, 1050),
    (202643, 740),
    (204421, 580),
    (206199, 400),
    (207976, 310),
    (208100, 1180),
    (208865, 1180),
    (215088, 1180),
    (216199, 1050),
    (216865, 1050),
)
SEAM_CENTER = (
    (174199, 250),
    (188421, 240),
    (193754, 220),
    (195532, 255),
    (202643, 410),
    (204421, 300),
    (206199, 205),
    (207976, 122),
    (208100, 230),
    (208865, 275),
    (209754, 285),
    (215088, 285),
    (215532, 345),
    (216199, 245),
    (216865, 245),
)
SEAM_SEPARATION = (
    (174199, 0),
    (188421, 0),
    (193754, 58),
    (195532, 80),
    (202643, 15),
    (206199, 25),
    (207976, 8),
    (208100, 125),
    (208865, 112),
    (215088, 112),
    (216199, 0),
)
SEAM_SLOPE = (
    (174199, 0.55),
    (188421, 0.55),
    (195532, 0.38),
    (202643, 0.07),
    (206199, 1.1),
    (207976, 1.4),
    (208100, 0.32),
    (215088, 0.32),
    (216199, 0.48),
)
SEAM_AMPLITUDE = (
    (174199, 17),
    (188421, 20),
    (193754, 42),
    (195532, 48),
    (202643, 25),
    (206199, 30),
    (207976, 12),
    (208110, 65),
    (209754, 75),
    (215088, 75),
    (216199, 8),
)
SEAM_SPEED = (
    (174199, 0.0012),
    (202643, 0.0012),
    (206199, 0.002),
    (207976, 0.004),
    (208865, 0.0018),
)
RIBBON_THICKNESS = (
    (174199, 0.18),
    (188421, 0.23),
    (193754, 0.55),
    (195532, 0.62),
    (202643, 0.48),
    (206199, 0.70),
    (207976, 0.35),
    (208055, 1.8),
    (208865, 1.05),
    (209754, 1.35),
    (215088, 1.35),
    (216199, 0.17),
    (216865, 0.04),
)
RIBBON_OPACITY = (
    (174199, 0.12),
    (174700, 0.22),
    (188421, 0.30),
    (188650, 0.68),
    (193754, 0.90),
    (195532, 0.78),
    (202643, 0.76),
    (206199, 0.92),
    (207976, 1.0),
    (209754, 0.94),
    (215088, 0.94),
    (216199, 0.64),
    (216865, 0.0),
)
EDGE_SCALE = (
    (188421, 0.75),
    (193754, 1.1),
    (195532, 0.8),
    (202643, 0.65),
    (206199, 1.0),
    (207976, 3.0),
    (208865, 1.0),
    (209754, 1.3),
    (215088, 0.8),
    (216199, 0.35),
)
EDGE_STARTS = (
    188421,
    190199,
    191976,
    193754,
    195532,
    197310,
    199088,
    200865,
    202643,
    204421,
    206199,
    207976,
    208865,
    209754,
    211532,
    213310,
    215088,
    216199,
)


def seam_point(time: float, u: float, voice: int) -> tuple[float, float]:
    """One point on a seam voice, in osu! field coordinates."""
    sign = 1 if voice == 0 else -1
    width = piecewise(SEAM_WIDTH, time)
    center = piecewise(SEAM_CENTER, time)
    separation = piecewise(SEAM_SEPARATION, time)
    slope = piecewise(SEAM_SLOPE, time)
    amplitude = piecewise(SEAM_AMPLITUDE, time)
    speed = piecewise(SEAM_SPEED, time)
    phase = (time - START) * 0.0012 + max(0.0, time - 206199) * speed
    x = 320 + (u - 0.5) * width
    y = center - sign * (u - 0.5) * width * slope + sign * separation
    y += amplitude * math.sin(u * math.tau + phase * sign) * math.sin(math.pi * u)
    if 209754 <= time < 215088:
        y += 4 * math.sin(time * 0.035 + u * 8 + voice)
    return x, y


def ribbon_geometry(
    time: float, u0: float, u1: float, voice: int
) -> tuple[float, float, float, float, float]:
    """Centre, length scale, thickness scale and rotation of one seam segment."""
    x, y = seam_point(time, u0, voice)
    nx, ny = seam_point(time, u1, voice)
    return (
        (x + nx) / 2,
        (y + ny) / 2,
        math.hypot(nx - x, ny - y) / 430,
        piecewise(RIBBON_THICKNESS, time),
        math.atan2(ny - y, nx - x),
    )


def extended_segment(
    geometry: tuple[float, float, float, float, float], side: float
) -> tuple[float, float, float, float, float]:
    """Continue an endpoint segment past the widescreen boundary.

    430 texture pixels span the segment's endpoint-to-endpoint distance, so the
    half-span is 215 scale units. The extension runs to the boundary and beyond
    by 64 px, which is what makes the two outer ribbons cross the whole frame.
    """
    x, y, length, thickness, angle = geometry
    ex = x + side * 215 * length * math.cos(angle)
    ey = y + side * 215 * length * math.sin(angle)
    outer_x = min(-260.0, ex - 64.0) if side < 0 else max(900.0, ex + 64.0)
    outer_y = ey + (outer_x - ex) * math.tan(angle)
    return (
        (ex + outer_x) / 2,
        (ey + outer_y) / 2,
        math.hypot(outer_x - ex, outer_y - ey) / 430,
        thickness,
        angle,
    )


@dataclass(frozen=True, slots=True)
class FractureField:
    """The black architectural void and its purple air."""

    def elements(self: Self, black: Texture, purple: Texture) -> list[Image]:
        """The two void layers in draw order."""
        return [
            Image(
                "fracture-black-field",
                (at_ms(FRACTURE), at_ms(RETURN)),
                black.width,
                black.height,
                black.ref,
                transform=Transform(position=(480.0, 270.0), scale=(854.0, 480.0)),
                opacity=curve(
                    1.0,
                    (tween(at_ms(216199), at_ms(216310), 1.0, 0.0, Ease.IN_OUT_SINE),),
                ),
                order=-75,
                fidelity=HERO,
            ),
            Image(
                "fracture-purple-air",
                (at_ms(FRACTURE), at_ms(RETURN)),
                purple.width,
                purple.height,
                purple.ref,
                transform=Transform(position=(480.0, 270.0), scale=(4.2, 4.2)),
                opacity=keyframe_curve(
                    [
                        (188421, 0.0),
                        (193754, 0.07),
                        (202643, 0.09),
                        (207976, 0.10),
                        (208110, 0.22),
                        (209754, 0.20),
                        (215088, 0.20),
                        (216199, 0.0),
                        (216865, 0.0),
                    ]
                ),
                order=-74,
                fidelity=HERO,
            ),
        ]


ENTRY_FLASH_RAMP_MS = 22
ENTRY_FLASH_LAYERS = (
    ("solo-entry-flash", 360, 0.42, (0.555772, 0.710154), (329.874, 235.709)),
    ("solo-entry-flash-far", 520, 0.25, (0.555772, 0.833658), (329.776, 235.674)),
)
ENTRY_FLASH_ORIGIN = (330.0, 235.83)
ENTRY_FLASH_ROTATION = (-0.006, -0.007)


@dataclass(frozen=True, slots=True)
class SoloEntry:
    """The reviewed double-layered flash that marks the solo entrance."""

    def elements(self: Self, flash: Texture) -> list[Image]:
        """The near and far flash layers, scaled exactly as the reviewed tracks."""
        start = START
        first = (canvas_x(ENTRY_FLASH_ORIGIN[0]), canvas_y(ENTRY_FLASH_ORIGIN[1]))
        result: list[Image] = []
        for label, duration, alpha, extent, end_point in ENTRY_FLASH_LAYERS:
            end = start + duration
            last = (canvas_x(end_point[0]), canvas_y(end_point[1]))
            ramp = start + ENTRY_FLASH_RAMP_MS
            first_scale = (extent[0], extent[0])
            last_scale = (extent[1], extent[1])
            result.append(
                Image(
                    label,
                    (at_ms(start), at_ms(end)),
                    flash.width,
                    flash.height,
                    flash.ref,
                    transform=Transform(
                        position=curve(first, (tween(at_ms(start), at_ms(end), first, last),)),
                        scale=curve(
                            first_scale,
                            (
                                tween(
                                    at_ms(start),
                                    at_ms(end),
                                    first_scale,
                                    last_scale,
                                    Ease.OUT_QUAD,
                                ),
                            ),
                        ),
                        rotation=curve(
                            rad(ENTRY_FLASH_ROTATION[0]),
                            (
                                tween(
                                    at_ms(start),
                                    at_ms(end),
                                    rad(ENTRY_FLASH_ROTATION[0]),
                                    rad(ENTRY_FLASH_ROTATION[1]),
                                ),
                            ),
                        ),
                    ),
                    opacity=curve(
                        0.0,
                        (
                            tween(at_ms(start), at_ms(ramp), 0.0, alpha, Ease.OUT_QUAD),
                            tween(at_ms(ramp), at_ms(end), alpha, 0.0, Ease.OUT_QUAD),
                        ),
                    ),
                    order=-67,
                    fidelity=GENERAL,
                )
            )
        return result


@dataclass(frozen=True, slots=True)
class SoloTides:
    """Eight light bands rising through each of the four solo downbeats."""

    character: Character

    def elements(self: Self, tide: Callable[[int], Texture]) -> list[Image]:
        """Every tide band in draw order."""
        result = []
        for start in (174199, 177754, 181310, 184865):
            for band in range(8):
                birth = start + band * 65
                end = birth + 520
                texture = tide(band)
                result.append(
                    Image(
                        f"solo-tide-{start}-{band}",
                        (at_ms(birth), at_ms(end)),
                        texture.width,
                        texture.height,
                        texture.ref,
                        transform=self.character.transform(birth, end, self.character.scenery_at),
                        opacity=scalar_curve(
                            sample_times(birth, end, 33),
                            cast(
                                "Callable[[int], float]",
                                lambda instant, a=birth, b=end: (
                                    0.858 * math.sin(math.pi * (instant - a) / (b - a))
                                ),
                            ),
                        ),
                        order=-66,
                        fidelity=GENERAL,
                    )
                )
        return result


@dataclass(frozen=True, slots=True)
class TwinCurrents:
    """The two seam-following ribbon voices."""

    def elements(self: Self, purple: Texture, orange: Texture) -> list[Image]:
        """Every ribbon segment in voice and segment order."""
        result = []
        for voice, texture in ((0, purple), (1, orange)):
            start = START if voice == 0 else FRACTURE
            for segment in range(14):
                u0, u1 = segment / 14, (segment + 1) / 14

                def position(
                    instant: int, a: float = u0, b: float = u1, v: int = voice
                ) -> tuple[float, float]:
                    x, y, _, _, _ = ribbon_geometry(instant, a, b, v)
                    return canvas_x(x), canvas_y(y)

                def scale(
                    instant: int, a: float = u0, b: float = u1, v: int = voice
                ) -> tuple[float, float]:
                    _, _, length, thickness, _ = ribbon_geometry(instant, a, b, v)
                    return length, thickness

                def rotation(instant: int, a: float = u0, b: float = u1, v: int = voice) -> float:
                    return ribbon_geometry(instant, a, b, v)[4]

                times = sample_times(start, RETURN, 33, SEAM_ANCHORS)
                result.append(
                    Image(
                        f"solo-current-{voice}-{segment}",
                        (at_ms(start), at_ms(RETURN)),
                        texture.width,
                        texture.height,
                        texture.ref,
                        transform=Transform(
                            position=simplified_curve(start, RETURN, 33, SEAM_ANCHORS, position),
                            scale=simplified_vec2(start, RETURN, 33, SEAM_ANCHORS, scale),
                            rotation=angle_curve(times, rotation),
                        ),
                        opacity=self._opacity(voice, start),
                        order=-69,
                        fidelity=HERO,
                    )
                )
            for segment, side in ((0, -1.0), (13, 1.0)):
                u0, u1 = segment / 14, (segment + 1) / 14

                def extension_position(
                    instant: int, a: float = u0, b: float = u1, v: int = voice, s: float = side
                ) -> tuple[float, float]:
                    x, y, _, _, _ = extended_segment(ribbon_geometry(instant, a, b, v), s)
                    return canvas_x(x), canvas_y(y)

                def extension_scale(
                    instant: int, a: float = u0, b: float = u1, v: int = voice, s: float = side
                ) -> tuple[float, float]:
                    _, _, length, thickness, _ = extended_segment(
                        ribbon_geometry(instant, a, b, v), s
                    )
                    return length, thickness

                def extension_rotation(
                    instant: int, a: float = u0, b: float = u1, v: int = voice, s: float = side
                ) -> float:
                    return extended_segment(ribbon_geometry(instant, a, b, v), s)[4]

                times = sample_times(start, RETURN, 33, SEAM_ANCHORS)
                result.append(
                    Image(
                        f"solo-current-{voice}-{segment}-extension",
                        (at_ms(start), at_ms(RETURN)),
                        texture.width,
                        texture.height,
                        texture.ref,
                        transform=Transform(
                            position=simplified_curve(
                                start, RETURN, 33, SEAM_ANCHORS, extension_position
                            ),
                            scale=simplified_vec2(start, RETURN, 33, SEAM_ANCHORS, extension_scale),
                            rotation=angle_curve(times, extension_rotation),
                        ),
                        opacity=self._opacity(voice, start),
                        order=-69,
                        fidelity=HERO,
                    )
                )
        return result

    def _opacity(self: Self, voice: int, start: int) -> Curve:
        def value(instant: int) -> float:
            level = piecewise(RIBBON_OPACITY, instant)
            if voice == 1:
                level *= min(1.0, (instant - start) / 160)
            return level

        return scalar_curve(sample_times(start, RETURN, 33, SEAM_ANCHORS), value)


@dataclass(frozen=True, slots=True)
class FinalSeam:
    """The purple seam that closes the solo."""

    def elements(self: Self, purple: Texture) -> list[Image]:
        """The fourteen closing seam segments."""
        result = []
        for segment in range(14):
            u0, u1 = segment / 14, (segment + 1) / 14

            def geometry(
                instant: int, a: float = u0, b: float = u1
            ) -> tuple[float, float, float, float, float]:
                x, y = seam_point(instant, a, 0)
                nx, ny = seam_point(instant, b, 0)
                thickness = piecewise([(216088, 0.22), (216199, 0.17), (216865, 0.025)], instant)
                return (
                    (x + nx) / 2,
                    (y + ny) / 2,
                    math.hypot(nx - x, ny - y) / 430,
                    thickness,
                    math.atan2(ny - y, nx - x),
                )

            result.append(
                Image(
                    f"final-seam-{segment}",
                    (at_ms(216088), at_ms(RETURN)),
                    purple.width,
                    purple.height,
                    purple.ref,
                    transform=Transform(
                        position=simplified_curve(
                            216088,
                            RETURN,
                            33,
                            (216199, 216643),
                            lambda instant: (
                                canvas_x(geometry(instant)[0]),
                                canvas_y(geometry(instant)[1]),
                            ),
                        ),
                        scale=simplified_vec2(
                            216088,
                            RETURN,
                            33,
                            (216199, 216643),
                            lambda instant: (geometry(instant)[2], geometry(instant)[3]),
                        ),
                        rotation=angle_curve(
                            sample_times(216088, RETURN, 33, (216199, 216643)),
                            lambda instant: geometry(instant)[4],
                        ),
                    ),
                    opacity=keyframe_curve(
                        [(216088, 0.0), (216199, 0.55), (216643, 0.32), (216865, 0.0)]
                    ),
                    order=-68,
                    fidelity=HERO,
                )
            )
        for segment, side in ((0, -1.0), (13, 1.0)):
            u0, u1 = segment / 14, (segment + 1) / 14

            def extension_geometry(
                instant: int, a: float = u0, b: float = u1, s: float = side
            ) -> tuple[float, float, float, float, float]:
                x, y = seam_point(instant, a, 0)
                nx, ny = seam_point(instant, b, 0)
                thickness = piecewise([(216088, 0.22), (216199, 0.17), (216865, 0.025)], instant)
                return extended_segment(
                    (
                        (x + nx) / 2,
                        (y + ny) / 2,
                        math.hypot(nx - x, ny - y) / 430,
                        thickness,
                        math.atan2(ny - y, nx - x),
                    ),
                    s,
                )

            result.append(
                Image(
                    f"final-seam-{segment}-extension",
                    (at_ms(216088), at_ms(RETURN)),
                    purple.width,
                    purple.height,
                    purple.ref,
                    transform=Transform(
                        position=simplified_curve(
                            216088,
                            RETURN,
                            33,
                            (216199, 216643),
                            lambda instant: (
                                canvas_x(extension_geometry(instant)[0]),
                                canvas_y(extension_geometry(instant)[1]),
                            ),
                        ),
                        scale=simplified_vec2(
                            216088,
                            RETURN,
                            33,
                            (216199, 216643),
                            lambda instant: (
                                extension_geometry(instant)[2],
                                extension_geometry(instant)[3],
                            ),
                        ),
                        rotation=angle_curve(
                            sample_times(216088, RETURN, 33, (216199, 216643)),
                            lambda instant: extension_geometry(instant)[4],
                        ),
                    ),
                    opacity=keyframe_curve(
                        [(216088, 0.0), (216199, 0.55), (216643, 0.32), (216865, 0.0)]
                    ),
                    order=-68,
                    fidelity=HERO,
                )
            )
        return result


@dataclass(frozen=True, slots=True)
class EdgeTravel:
    """Bright ribbon edges travelling along the seam at structural hits."""

    def elements(self: Self, purple: Texture, orange: Texture) -> list[Image]:
        """Every travelling pulse in start and voice order."""
        result = []
        for start in EDGE_STARTS:
            duration = 280 if start == 207976 else 650 if start < 195532 else 1050
            stop = min(RETURN, start + duration)
            for voice, texture in ((0, purple), (1, orange)):
                if start == 216199 and voice == 1:
                    continue
                scale = piecewise(EDGE_SCALE, start)

                def geometry(
                    instant: int, a: int = start, b: int = stop, v: int = voice
                ) -> tuple[float, float, float]:
                    progress = (instant - a) / (b - a)
                    u = progress if v == 0 else 1 - progress
                    segment = min(13, int(u * 14))
                    x, y, length, _, _ = ribbon_geometry(
                        instant, segment / 14, (segment + 1) / 14, v
                    )
                    center = max(0.0, min(13.0, u * 14 - 0.5))
                    low = int(center)
                    high = min(13, low + 1)
                    fraction = center - low
                    angle = (
                        ribbon_geometry(instant, low / 14, (low + 1) / 14, v)[4] * (1 - fraction)
                        + ribbon_geometry(instant, high / 14, (high + 1) / 14, v)[4] * fraction
                    )
                    along = (u * 14 - segment - 0.5) * length * 430
                    return x + along * math.cos(angle), y + along * math.sin(angle), angle

                result.append(
                    Image(
                        f"edge-travel-{start}-{voice}",
                        (at_ms(start), at_ms(stop)),
                        texture.width,
                        texture.height,
                        texture.ref,
                        transform=Transform(
                            position=simplified_curve(
                                start,
                                stop,
                                22,
                                (),
                                lambda instant: (
                                    canvas_x(geometry(instant)[0]),
                                    canvas_y(geometry(instant)[1]),
                                ),
                            ),
                            scale=(scale * 0.25, 0.55 * scale * 1.75),
                            rotation=angle_curve(
                                sample_times(start, stop, 22),
                                lambda instant: geometry(instant)[2],
                            ),
                        ),
                        opacity=scalar_curve(
                            sample_times(start, stop, 22),
                            cast(
                                "Callable[[int], float]",
                                lambda instant, a=start, b=stop: (
                                    0.475 * math.sin(math.pi * (instant - a) / (b - a))
                                ),
                            ),
                        ),
                        order=-65,
                        fidelity=HERO,
                    )
                )
        return result


@dataclass(frozen=True, slots=True)
class FrameFault:
    """Split the ribbon into two shards at the start of the climax."""

    def elements(self: Self, purple: Texture, orange: Texture) -> list[Image]:
        """The two rupture shards."""
        result = []
        for voice, texture in ((0, purple), (1, orange)):
            result.append(
                Image(
                    f"frame-fault-{voice}",
                    (at_ms(207976), at_ms(208421)),
                    texture.width,
                    texture.height,
                    texture.ref,
                    transform=Transform(
                        position=(canvas_x(320.0), canvas_y(200.0 + voice * 38.0)),
                        scale=vec2_curve(
                            sample_times(207976, 208421, 16),
                            lambda instant: (
                                2.7,
                                1.9 - 1.6 * (instant - 207976) / 445,
                            ),
                        ),
                        rotation=rad(-0.34 if voice == 0 else 0.34),
                    ),
                    opacity=scalar_curve(
                        sample_times(207976, 208421, 16),
                        lambda instant: (1 - (instant - 207976) / 445) ** 1.3,
                    ),
                    order=-64,
                    fidelity=HERO,
                )
            )
        return result
