"""Draw the chest light, apple layers, choir spokes and eyes on the portrait rig.

Eight spokes surround the apple, with eight more during each choir. The eye
bloom follows the choir and lead envelopes. These effects share the analytic
rig and its presence, choir and lead envelopes.

The apple has a four-layer drum-entry bloom, three sustained depth contours in
each world window, a red underlay, the signature and two purple chorus
overlays. The portrait's opacity controls the contour visibility boost.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise
from typing import Self

from scenes.character import Character
from scenes.effects import GENERAL, Texture, canvas_x, canvas_y
from scenes.motion import (
    angle_curve,
    keyframe_curve,
    piecewise,
    sample_times,
    simplified_curve,
    simplified_vec2,
    simplify_times,
)

from beatwright.author import (
    Color,
    Curve,
    Ease,
    Image,
    Transform,
    at_ms,
    curve,
    srgb,
    tween,
)

CORE_POINT = (970.0, 761.0)
CHOIRS = ((42643, 56865), (71088, 85310), (245310, 259532))
CHORUS2_RANGES = ((115532, 129754), (216865, 231088))
CHORUS2_ENTRANCES = ((113977, 115532), (215310, 216865))
CHORUS2_RETURNS = ((129754, 131310), (231088, 232643))
CHORUS2_CADENCE = 1777.7777777777778
CHORUS2_GROWTH = (0.015, 0.02, 0.025, 0.03, 0.035)
CHORUS2_BOOST = (4.82, 5.62)
CHORUS2_PURPLE = (152, 72, 255)

APPLE_DEPTH_STARTS = (14199, 216865)
APPLE_DEPTH_PERIOD = 7111.111111111111
APPLE_DEPTH_ACTIVE = ((0, 0.0), (14199, 0.0), (15977, 1.0), (259532, 1.0), (259754, 0.0))
APPLE_DEPTH_COLOURS = ((255, 20, 38), (255, 100, 112), (255, 186, 192), (255, 242, 244))
APPLE_DEPTH_PURPLE = ((152, 72, 255), (177, 110, 255), (214, 174, 255), (242, 228, 255))
APPLE_DEPTH_BOOST = (1.65, 4.0)
APPLE_DEPTH_SCENE = (0.25, 0.7)
APPLE_DEPTH_GROWTH = (0.02, 0.025, 0.03, 0.035)
APPLE_DEPTH_VISIBILITY = (1.8, 1.8, 2.2, 2.7)
APPLE_DEPTH_STEP_MS = 11

CORE_ORDER = -77
APPLE_ORDER = -76
EYE_HALO_ORDER = -81
EYES_ORDER = -80
SPOKE_ORDER = -76

RAY_SCALE_Y = 0.065 + 3 / 32


def core_alpha(character: Character, time: float) -> float:
    """The core's brightness from presence, choir and lead envelopes."""
    return (
        character.presence_at(time)
        * (0.26 + 0.18 * character.chorus_at(time) + 0.30 * character.chorus_at(time, True))
        * min(1.0, character.level_at(time) / 0.30)
    )


def signature_alpha(character: Character, time: float) -> float:
    """The red apple signature before the chorus purple hand-off."""
    return core_alpha(character, time) * (0.8 - 0.45 * character.chorus_at(time, True))


def chorus_alpha(character: Character, time: float) -> float:
    """The signature brightness with the chorus visibility boost applied."""
    base = signature_alpha(character, time)
    for (start, end), boost in zip(CHORUS2_RANGES, CHORUS2_BOOST, strict=True):
        if start <= time <= end:
            return min(1.0, base * boost)
    return base


def purple_weight(time: float) -> float:
    """How much of the signature has handed over to the purple outline."""
    for (start, peak), (hold, end) in zip(CHORUS2_ENTRANCES, CHORUS2_RETURNS, strict=True):
        if time < start or time > end:
            continue
        if time < peak:
            return ((time - start) / (peak - start)) ** 5
        if time <= hold:
            return 1.0
        return ((end - time) / (end - hold)) ** 5
    return 0.0


def pulse(time: float, growth: float) -> float:
    """The metronome growth applied to the apple during each lead."""
    for start, end in CHORUS2_RANGES:
        if start <= time <= end:
            return 1.0 + growth * (
                0.5 - 0.5 * math.cos(math.tau * (time - start) / CHORUS2_CADENCE)
            )
    return 1.0


def depth_boost(character: Character, time: float) -> float:
    """Scale the visibility boost by the portrait's opacity."""
    scene = character.presence_at(time) * character.level_at(time)
    low, high = APPLE_DEPTH_SCENE
    progress = max(0.0, min(1.0, (scene - low) / (high - low)))
    minimum, maximum = APPLE_DEPTH_BOOST
    return minimum + (maximum - minimum) * (0.5 - 0.5 * math.cos(math.pi * progress))


def depth_contract(time: float) -> float:
    """Pull the contours toward the signature at each lead edge."""
    for start, end in CHORUS2_RANGES:
        if start <= time <= end:
            edge = min(1.0, (time - start) / 222, (end - time) / 222)
            return 1.0 - 0.776 * (0.5 - 0.5 * math.cos(math.pi * edge))
    return 1.0


def depth_value(character: Character, time: float, index: int) -> tuple[float, float, float, float]:
    """One chorus contour's osu-space position, scale and rotation."""
    phase = (time - 14199) / APPLE_DEPTH_PERIOD * math.tau + index * 1.83
    active = piecewise(APPLE_DEPTH_ACTIVE, time)
    weight = 0.72 + 0.28 * max(character.chorus_at(time), character.chorus_at(time, True))
    choir = character.chorus_at(time)
    dx = 5 * math.sin(phase * 0.5) * active * weight
    dy = -5 * (0.5 - 0.5 * math.cos(phase)) * active * weight
    scale = 0.47 + 0.005 * (0.5 - 0.5 * math.cos(phase + 0.4)) * active
    rotation = 0.008 * math.sin(phase * 0.5 + 0.3) * active * weight
    x = 320 + dx + scale * (10 * math.cos(rotation) - 221 * math.sin(rotation))
    y = 248 + dy + scale * (10 * math.sin(rotation) + 221 * math.cos(rotation))
    core_x, core_y = character.core_point(time)
    x = x * (1 - choir) + choir * (core_x + 1.25 * math.sin(time * 0.19 + index * 2))
    y = y * (1 - choir) + choir * (core_y + 0.95 * math.sin(time * 0.23 + index))
    scale = scale * (1 - choir) + character.body_at(time)[2] * choir
    rotation = rotation * (1 - choir) + character.body_at(time)[3] * choir
    return x, y, scale * (1 + 0.018 * index), rotation


def hex_colour(colour: tuple[int, int, int]) -> str:
    """Encode an RGB triple as an sRGB authoring hex."""
    return f"#{colour[0]:02x}{colour[1]:02x}{colour[2]:02x}"


def depth_colour_curve(index: int, start: int, end: int) -> Curve:
    """One contour's red-to-purple hand-off across the two chorus windows."""
    red = srgb(hex_colour(APPLE_DEPTH_COLOURS[index]))
    purple = srgb(hex_colour(APPLE_DEPTH_PURPLE[index]))
    events: list[tuple[int, Color, Ease]] = [(start, red, Ease.LINEAR)]
    for (enter, peak), (hold, leave) in zip(CHORUS2_ENTRANCES, CHORUS2_RETURNS, strict=True):
        if start >= leave or end <= enter:
            continue
        if start < enter:
            events.append((enter, red, Ease.LINEAR))
        events.append((min(peak, end), purple, Ease.IN_QUINT))
        if hold < end:
            events.append((hold, purple, Ease.LINEAR))
        events.append((min(leave, end), red, Ease.OUT_QUINT))
        if leave < end:
            events.append((end, red, Ease.LINEAR))
    while len(events) > 1 and events[-1][1] == events[-2][1]:
        events.pop()
    segments = tuple(
        tween(at_ms(first_time), at_ms(last_time), first, last, ease)
        for (first_time, first, _), (last_time, last, ease) in pairwise(events)
        if last_time > first_time
    )
    return curve(events[0][1], segments)


def _sample_curve(
    start: int,
    end: int,
    value: Callable[[float], tuple[float, float, float, float]],
    step_ms: int = 55,
    anchors: tuple[int, ...] = (),
    position: Callable[[int], tuple[float, float]] | None = None,
    scale: Callable[[int], tuple[float, float]] | None = None,
) -> Transform:
    """Evaluate each pose once, then simplify the three channels independently."""
    times = sample_times(start, end, step_ms, anchors)
    poses = {instant: value(instant) for instant in times}
    position = position or (
        lambda instant: (canvas_x(poses[instant][0]), canvas_y(poses[instant][1]))
    )
    scale = scale or (lambda instant: (poses[instant][2], poses[instant][2]))
    return Transform(
        position=simplified_curve(start, end, step_ms, anchors, position),
        scale=simplified_vec2(start, end, step_ms, anchors, scale, 0.0005),
        rotation=angle_curve(times, lambda instant: poses[instant][3]),
    )


@dataclass(frozen=True, slots=True)
class CoreLights:
    """The chest glow in its three colours."""

    character: Character

    def elements(self: Self, textures: dict[str, Texture]) -> list[Image]:
        """One glow per colour, all on the core envelope."""
        end = self.character.world_end_ms
        return [
            self._glow(textures[f"energy-{family}-glow"], family, end)
            for family in ("crimson", "purple", "orange")
        ]

    def _glow(self: Self, texture: Texture, family: str, end: int) -> Image:
        def value(time: float) -> tuple[float, float, float, float]:
            x, y = self.character.core_point(time)
            _, _, scale, rotation = self.character.body_at(time)
            factor = 1.8 + 0.15 * math.sin(time / 1132)
            return x, y, scale * factor, rotation

        def opacity(time: float) -> float:
            base = core_alpha(self.character, time)
            if family == "crimson":
                return base * 0.8
            return base * 0.6 * self.character.chorus_at(time, True)

        return Image(
            f"core-glow-{family}",
            (at_ms(14199), at_ms(end)),
            texture.width,
            texture.height,
            texture.ref,
            transform=_sample_curve(14199, end, value),
            opacity=self.character.opacity(14199, end, opacity),
            order=CORE_ORDER,
            fidelity=GENERAL,
        )


@dataclass(frozen=True, slots=True)
class WorldApple:
    """Draw the drum-entry bloom, sustained contours, signature and overlays.

    Every sprite shares one draw band and is emitted in the reviewed order, so
    the red signature sits above the contours and the purple overlays sit above
    the signature.
    """

    character: Character

    def elements(self: Self, textures: dict[str, Texture]) -> list[Image]:
        """The thirteen apple sprites in reviewed draw order."""
        bloom = [self._bloom(index, textures[f"apple-layer-{index}"]) for index in range(4)]
        contours = {
            (index, start): self._contour(index, start, textures["apple-outline-mask"])
            for start in APPLE_DEPTH_STARTS
            for index in range(4)
        }
        result = [bloom[0], bloom[1]]
        result += [contours[(1, start)] for start in APPLE_DEPTH_STARTS]
        result += [contours[(0, start)] for start in APPLE_DEPTH_STARTS]
        result.append(bloom[2])
        result += [contours[(2, start)] for start in APPLE_DEPTH_STARTS]
        result.append(bloom[3])
        result += [contours[(3, start)] for start in APPLE_DEPTH_STARTS]
        result.append(self._signature(textures["energy-crimson-apple"]))
        overlay = textures["apple-outline-mask"]
        for label, (start, _), (_, finish) in zip(
            ("first", "return"), CHORUS2_ENTRANCES, CHORUS2_RETURNS, strict=True
        ):
            result.append(self._overlay(overlay, label, start, finish))
        return result

    def _bloom(self: Self, index: int, texture: Texture) -> Image:
        def value(time: float, j: int = index) -> tuple[float, float, float, float]:
            x, y = self.character.core_point(time)
            _, _, scale, rotation = self.character.body_at(time)
            progress = min(1.0, (time - 14199) / 560)
            # The entry peaks at 14759 ms and returns to its resting size by 15088 ms.
            release = min(1.0, max(0.0, (time - 14759) / 329))
            growth = 1.0 + (1.0 - (1.0 - progress) ** 2) * (0.24 - 0.047 * j) * (
                1.0 - release * release * (3 - 2 * release)
            )
            return x, y, scale * growth, rotation

        return Image(
            f"drum-entry-apple-{index}",
            (at_ms(14199), at_ms(15200)),
            texture.width,
            texture.height,
            texture.ref,
            transform=_sample_curve(
                14199, 15200, value, step_ms=16, anchors=(14230, 14254, 14360, 14643, 14759)
            ),
            opacity=keyframe_curve(
                (
                    (14199, 0.0),
                    (14230, 0.88 - 0.10 * index),
                    (14360, 0.792 - 0.09 * index),
                    (14643, 0.3696 - 0.042 * index),
                    (15200, 0.0),
                )
            ),
            order=APPLE_ORDER,
            fidelity=GENERAL,
        )

    def _contour(self: Self, index: int, start: int, texture: Texture) -> Image:
        """One sustained contour. Index 0 is the red underlay of contour 1."""
        end = 173977 if start == 14199 else self.character.world_end_ms
        underlay = index == 0
        shift = (-1.5, 1.0) if underlay else (0.0, 0.0)
        shrink = 0.985 if underlay else 1.0
        base = 1 if underlay else index
        growth = APPLE_DEPTH_GROWTH[index]
        offsets = {
            range_start: self._offset(base, range_start, shift) for range_start, _ in CHORUS2_RANGES
        }

        def value(time: float) -> tuple[float, float, float, float]:
            x, y, scale, rotation = depth_value(self.character, time, base)
            x += shift[0]
            y += shift[1]
            contract = depth_contract(time)
            if contract != 1.0:
                range_start = next(
                    start_ms for start_ms, end_ms in CHORUS2_RANGES if start_ms <= time <= end_ms
                )
                offset_x, offset_y = offsets[range_start]
                core_x, core_y = self.character.core_point(time)
                anchor_x = core_x + offset_x
                anchor_y = core_y + offset_y
                x = anchor_x + (x - anchor_x) * contract
                y = anchor_y + (y - anchor_y) * contract
            return x, y, scale * shrink * pulse(time, growth), rotation

        name = f"v65-apple-red-underlay-{start}" if underlay else f"apple-layer-{index}-{start}"
        return Image(
            name,
            (at_ms(start), at_ms(end)),
            texture.width,
            texture.height,
            texture.ref,
            transform=_sample_curve(start, end, value, step_ms=APPLE_DEPTH_STEP_MS),
            opacity=self._opacity(start, end, base, APPLE_DEPTH_VISIBILITY[index]),
            tint=depth_colour_curve(index, start, end),
            order=APPLE_ORDER,
            fidelity=GENERAL,
        )

    def _opacity(self: Self, start: int, end: int, base: int, visibility: float) -> Curve:
        """Simplify the base envelope before applying the visibility boost.

        Evaluate the boost only at the retained keyframes.
        """

        def alpha(time: float) -> float:
            return signature_alpha(self.character, time) * (0.58 - 0.11 * base)

        times = sample_times(start, end, APPLE_DEPTH_STEP_MS)
        kept = simplify_times(
            times, lambda time: (alpha(time), 0.0), 0.002, distance=lambda a, b: abs(a[0] - b[0])
        )
        points = [
            (
                time,
                min(
                    1.0,
                    alpha(time) * depth_boost(self.character, time) * visibility,
                ),
            )
            for time in kept
        ]
        return curve(
            points[0][1],
            tuple(
                tween(at_ms(first_time), at_ms(last_time), first, last)
                for (first_time, first), (last_time, last) in pairwise(points)
            ),
        )

    def _offset(
        self: Self, index: int, range_start: int, shift: tuple[float, float]
    ) -> tuple[float, float]:
        """The contour's displacement from the signature when a lead begins."""
        x, y, _, _ = depth_value(self.character, range_start, index)
        core_x, core_y = self.character.core_point(range_start)
        return x + shift[0] - core_x, y + shift[1] - core_y

    def _signature(self: Self, texture: Texture) -> Image:
        end = self.character.world_end_ms

        def value(time: float) -> tuple[float, float, float, float]:
            x, y = self.character.core_point(time)
            _, _, scale, rotation = self.character.body_at(time)
            return x, y, scale * pulse(time, CHORUS2_GROWTH[0]), rotation

        def opacity(time: float) -> float:
            return chorus_alpha(self.character, time) * (1.0 - purple_weight(time))

        return Image(
            "apple-signature",
            (at_ms(14199), at_ms(end)),
            texture.width,
            texture.height,
            texture.ref,
            transform=_sample_curve(14199, end, value),
            opacity=self.character.opacity(14199, end, opacity),
            order=APPLE_ORDER,
            fidelity=GENERAL,
        )

    def _overlay(self: Self, texture: Texture, label: str, start: int, finish: int) -> Image:
        def value(time: float) -> tuple[float, float, float, float]:
            x, y = self.character.core_point(time)
            _, _, scale, rotation = self.character.body_at(time)
            return x, y, scale * pulse(time, CHORUS2_GROWTH[0]), rotation

        def opacity(time: float) -> float:
            return chorus_alpha(self.character, time) * purple_weight(time)

        return Image(
            f"v72-chorus2-apple-signature-{label}",
            (at_ms(start), at_ms(finish)),
            texture.width,
            texture.height,
            texture.ref,
            transform=_sample_curve(start, finish, value, step_ms=16),
            opacity=self.character.opacity(start, finish, opacity, 0.001),
            tint=srgb("#9848ff"),
            order=APPLE_ORDER,
            fidelity=GENERAL,
        )


@dataclass(frozen=True, slots=True)
class EyeBreath:
    """Two local eye blooms and the full eye layer that breathes with the choir."""

    character: Character

    def elements(self: Self, textures: dict[str, Texture]) -> list[Image]:
        """Both halos plus the chorus eye layer."""
        end = self.character.world_end_ms
        result: list[Image] = []
        for index, center in enumerate(self.character.eye_centers):
            texture = textures[f"eye-halo-{index}"]

            def value(
                time: float, point: tuple[float, float] = center
            ) -> tuple[float, float, float, float]:
                x, y = self.character.attached(time, point)
                _, _, scale, rotation = self.character.body_at(time)
                beat = 0.5 + 0.5 * math.sin((time - 42643) / 1778 * math.tau)
                return (
                    x,
                    y,
                    scale * (1.0 + 0.50 * beat + 0.18 * self.character.chorus_at(time, True)),
                    rotation,
                )

            result.append(
                Image(
                    f"eye-halo-{index}",
                    (at_ms(14199), at_ms(end)),
                    texture.width,
                    texture.height,
                    texture.ref,
                    transform=_sample_curve(14199, end, value),
                    opacity=self.character.opacity(
                        14199,
                        end,
                        lambda instant: (
                            self.character.presence_at(instant)
                            * (
                                0.70 * self.character.chorus_at(instant)
                                + 0.95 * self.character.chorus_at(instant, True)
                            )
                        ),
                    ),
                    order=EYE_HALO_ORDER,
                    fidelity=GENERAL,
                )
            )
        eyes = textures["eyes"]
        result.append(
            Image(
                "chorus-eyes",
                (at_ms(14199), at_ms(end)),
                eyes.width,
                eyes.height,
                eyes.ref,
                transform=self.character.transform(14199, end, self.character.body_at),
                opacity=self.character.opacity(
                    14199,
                    end,
                    lambda instant: (
                        self.character.presence_at(instant)
                        * max(
                            self.character.chorus_at(instant),
                            self.character.chorus_at(instant, True),
                        )
                        * (
                            0.40
                            + 0.20 * (0.5 + 0.5 * math.sin((instant - 42643) / 1778 * math.tau))
                        )
                    ),
                ),
                order=EYES_ORDER,
                fidelity=GENERAL,
            )
        )
        return result


def _activity(time: float) -> float:
    """The raised-cosine choir gate that widens the ambient spokes."""
    return max(
        piecewise(
            ((start, 0.0), (start + 300, 1.0), (end, 1.0), (min(259754, end + 444), 0.0)), time
        )
        for start, end in CHOIRS
    )


def _integrated(time: float) -> float:
    """The accumulated raised-cosine gate, so the spoke spin never jumps."""
    total = 0.0
    for start, end in CHOIRS:
        for low, high, rising in (
            (start, start + 300, True),
            (end, min(259754, end + 444), False),
        ):
            u = max(0.0, min(1.0, (time - low) / (high - low)))
            area = (high - low) * (0.5 * u - math.sin(math.pi * u) / (2 * math.pi))
            total += area if rising else (high - low) * u - area
        total += max(0.0, min(time, end) - (start + 300))
    return total


@dataclass(frozen=True, slots=True)
class AmbientSpokes:
    """Eight slow ambient spokes and eight extra spokes per choir."""

    character: Character

    def elements(self: Self, textures: dict[str, Texture]) -> list[Image]:
        """The ambient ring plus each choir's burst."""
        texture = textures["ray-crimson"]
        end = self.character.world_end_ms
        result: list[Image] = []
        for index in range(8):
            result.append(self._ambient(texture, index, end))
        for start, stop in CHOIRS:
            for index in range(8):
                result.append(self._choir(texture, start, stop, index))
        return result

    def _ambient(self: Self, texture: Texture, index: int, end: int) -> Image:
        def value(time: float) -> tuple[float, float, float, float]:
            integrated = _integrated(time)
            gate = _activity(time)
            theta = index * math.tau / 8 + ((time - 14199) + 2.4 * integrated) / 21000 * (
                1 if index % 2 else -1
            )
            length = (48 + 25 * math.sin((time + 1.2 * integrated) / 1150 + index * 1.7)) * (
                1 + 0.68 * gate
            )
            x, y = self.character.core_point(time)
            return (
                x + math.cos(theta) * length / 2,
                y + math.sin(theta) * length / 2,
                length / 256,
                theta,
            )

        def opacity(time: float) -> float:
            return (
                core_alpha(self.character, time)
                * 0.35
                * (0.6 + 0.4 * math.sin(time / 900 + index) ** 2)
            )

        return self._ray(f"ambient-spoke-{index}", texture, 14199, end, value, opacity)

    def _choir(self: Self, texture: Texture, start: int, end: int, index: int) -> Image:
        stop = min(self.character.world_end_ms, end + 444)

        def gate(time: float) -> float:
            return piecewise(((start, 0.0), (start + 300, 1.0), (end, 1.0), (stop, 0.0)), time)

        def value(time: float) -> tuple[float, float, float, float]:
            theta = index * math.tau / 8 + 0.32 + (time - start) / 6200 * (1 if index % 2 else -1)
            length = (80 + 40 * math.sin((time - start) / 610 + index) ** 2) * gate(time)
            x, y = self.character.core_point(time)
            return (
                x + math.cos(theta) * length / 2,
                y + math.sin(theta) * length / 2,
                length / 256,
                theta,
            )

        return self._ray(
            f"choir-extra-spoke-{start}-{index}",
            texture,
            start,
            stop,
            value,
            lambda time: gate(time),
            step_ms=28,
        )

    def _ray(
        self: Self,
        name: str,
        texture: Texture,
        start: int,
        end: int,
        value: Callable[[float], tuple[float, float, float, float]],
        opacity: Callable[[float], float],
        step_ms: int = 55,
    ) -> Image:
        times = sample_times(start, end, step_ms)
        peak = max(opacity(instant) for instant in times) or 1.0
        return Image(
            name,
            (at_ms(start), at_ms(end)),
            texture.width,
            texture.height,
            texture.ref,
            transform=_sample_curve(
                start,
                end,
                value,
                step_ms=step_ms,
                anchors=(start + 300, end) if end - start > 300 else (),
                scale=lambda instant: (value(instant)[2], RAY_SCALE_Y),
            ),
            opacity=self.character.opacity(
                start, end, lambda instant: opacity(instant) / peak, 0.002
            ),
            order=SPOKE_ORDER,
            fidelity=GENERAL,
        )
