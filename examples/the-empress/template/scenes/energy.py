"""Draw chest charges and releases and animate the lead spokes.

The first drop has a crimson charge and release. A purple charge precedes the
first lead. Each lead ends with an orange charge and a gold release. A charge
pulls eight spokes inward. A release sends out three expanding contours, a
glow and forty radial sparks that grow to three times their birth length.

During each lead, thirty-two spokes spin and two broken rings circulate.
Integrate angular velocity so the spokes slow to a stop at the end.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from dataclasses import dataclass
from typing import Self, cast

from scenes.character import Character
from scenes.effects import Texture, canvas_x, canvas_y
from scenes.motion import (
    angle_curve,
    sample_times,
    simplified_curve,
    simplified_vec2,
)

from beatwright.author import Ease, Fidelity, Image, Transform, at_ms, curve, tween

LEADS = ((115532, 129754), (216865, 231088))
CHARGES = (
    (97977, 99532, "crimson", 1.0),
    (113310, 115088, "purple", 1.2),
    (127977, 129754, "orange", 1.7),
    (229310, 231088, "orange", 1.7),
)
RELEASES = (
    (99532, 1778, "crimson", 4.8),
    (129754, 2667, "gold", 8.0),
    (231088, 2667, "gold", 8.0),
)
RAY_SCALE_Y = 0.055 + 1 / 32
SPIKE_WIDTH = 6 / 32
SPARK_BIRTH = 6 / 32
SPARK_DEATH = 8 / 32
SPARK_GROWTH = 3.0

CHARGE_ORDER = -75
SPIKE_ORDER = -74
RELEASE_ORDER = -73
ERUPTION_ORDER = -72
SPARK_ORDER = -71
LEAD_ORDER = -70
CIRCULATION_ORDER = -69

ENERGY = Fidelity(0.40, 0.002, motion_budget="per_track")
SPARK = Fidelity(2.0, 0.005, motion_budget="per_track")


def spin(time: float, start: int, end: int) -> float:
    """Integrate the spoke angle through acceleration, a 70 ms slowdown and the lock."""
    charge = end - 3556
    brake, lock = end - 86, end - 16
    base = (min(time, charge) - start) / 4200
    progress = max(0.0, min(time, brake) - charge) / (brake - charge)
    angle = base + (brake - charge) * (progress / 4200 + 0.006 * progress**4 / 4)
    lock_progress = max(0.0, min(time, lock) - brake) / (lock - brake)
    return angle + (lock - brake) * (1 / 4200 + 0.006) * (lock_progress - lock_progress**2 / 2)


def _sample(
    start: int,
    end: int,
    value: Callable[[float], tuple[float, float, float, float]],
    step_ms: int,
    anchors: tuple[int, ...] = (),
    scale: Callable[[int], tuple[float, float]] | None = None,
) -> Transform:
    times = sample_times(start, end, step_ms, anchors)
    return Transform(
        position=simplified_curve(
            start,
            end,
            step_ms,
            anchors,
            lambda instant: (canvas_x(value(instant)[0]), canvas_y(value(instant)[1])),
        ),
        scale=simplified_vec2(
            start,
            end,
            step_ms,
            anchors,
            scale or (lambda instant: (value(instant)[2], value(instant)[2])),
            0.0005,
        ),
        rotation=angle_curve(times, lambda instant: value(instant)[3]),
    )


@dataclass(frozen=True, slots=True)
class ChargeRelease:
    """Every charge, its contracting spokes and the matching release."""

    character: Character

    def elements(self: Self, textures: dict[str, Texture]) -> list[Image]:
        """The charge and release sprites for all four reviewed events."""
        result: list[Image] = []
        for start, end, family, size in CHARGES:
            result.extend(self._charge(textures, start, end, family, size))
        for start, duration, family, size in RELEASES:
            result.extend(self._release(textures, start, duration, family, size))
        return result

    def _core(
        self: Self, time: float, factor: float, angle: float
    ) -> tuple[float, float, float, float]:
        x, y = self.character.core_point(time)
        _, _, scale, rotation = self.character.body_at(time)
        return x, y, scale * factor, rotation + angle

    def _charge(
        self: Self, textures: dict[str, Texture], start: int, end: int, family: str, size: float
    ) -> list[Image]:
        broken = textures[f"energy-{family}-broken"]
        ray = textures[f"ray-{family}"]
        span = end - start
        result: list[Image] = []
        for layer in range(2):
            direction = 1 if layer else -1

            def value(
                time: float, j: int = layer, d: int = direction
            ) -> tuple[float, float, float, float]:
                progress = (time - start) / span
                return self._core(
                    time,
                    size * (2.5 - 1.85 * progress),
                    j * 1.1 + (time - start) / 1300 * d,
                )

            result.append(
                Image(
                    f"charge-{start}-{layer}",
                    (at_ms(start), at_ms(end)),
                    broken.width,
                    broken.height,
                    broken.ref,
                    transform=_sample(start, end, value, 55),
                    opacity=self.character.opacity(
                        start,
                        end,
                        lambda instant: min(
                            1.0, 0.78 * math.sin(math.pi * (instant - start) / span) * 1.35
                        ),
                        0.002,
                    ),
                    order=CHARGE_ORDER,
                    fidelity=ENERGY,
                )
            )
        for index in range(8):
            theta = index * math.tau / 8

            def spoke_value(time: float, angle: float = theta) -> tuple[float, float, float, float]:
                progress = (time - start) / span
                x, y = self.character.core_point(time)
                radius = size * (130 - 105 * progress)
                return (
                    x + radius * math.cos(angle),
                    y + radius * math.sin(angle),
                    0.35,
                    angle,
                )

            result.append(
                Image(
                    f"charge-spike-{start}-{index}",
                    (at_ms(start), at_ms(end)),
                    ray.width,
                    ray.height,
                    ray.ref,
                    transform=_sample(
                        start,
                        end,
                        spoke_value,
                        55,
                        scale=lambda instant: (0.35, SPIKE_WIDTH),
                    ),
                    opacity=self.character.opacity(
                        start,
                        end,
                        lambda instant: math.sin(math.pi * (instant - start) / span),
                        0.002,
                    ),
                    order=SPIKE_ORDER,
                    fidelity=ENERGY,
                )
            )
        return result

    def _release(
        self: Self,
        textures: dict[str, Texture],
        start: int,
        duration: int,
        family: str,
        size: float,
    ) -> list[Image]:
        end = start + duration
        result: list[Image] = []
        for layer in range(3):
            texture = textures[f"energy-{family}-{'ring' if layer == 0 else 'broken'}"]

            def value(time: float, j: int = layer) -> tuple[float, float, float, float]:
                progress = (time - start) / duration
                growth = 0.5 + size * (1 - (1 - progress) ** 2) * (1 - 0.12 * j)
                return self._core(time, growth, j * 0.6)

            result.append(
                Image(
                    f"release-{start}-{layer}",
                    (at_ms(start), at_ms(end)),
                    texture.width,
                    texture.height,
                    texture.ref,
                    transform=_sample(start, end, value, 55),
                    opacity=self.character.opacity(
                        start,
                        end,
                        cast(
                            "Callable[[float], float]",
                            lambda instant, j=layer: min(
                                1.0,
                                (0.90 - 0.17 * j)
                                * (1 - (instant - start) / duration) ** 1.5
                                * 1.35,
                            ),
                        ),
                        0.002,
                    ),
                    order=RELEASE_ORDER,
                    fidelity=ENERGY,
                )
            )
        eruption = textures[f"energy-{family}-glow"]

        def burst(time: float) -> tuple[float, float, float, float]:
            progress = (time - start) / duration
            return self._core(time, 1 + 9 * (1 - (1 - progress) ** 2), 0.0)

        result.append(
            Image(
                f"eruption-light-{start}",
                (at_ms(start), at_ms(end)),
                eruption.width,
                eruption.height,
                eruption.ref,
                transform=_sample(start, end, burst, 55),
                opacity=self.character.opacity(
                    start,
                    end,
                    lambda instant: min(
                        1.0, 0.9 * (1 - (instant - start) / duration) ** 1.5 * 1.35
                    ),
                    0.002,
                ),
                order=ERUPTION_ORDER,
                fidelity=ENERGY,
            )
        )
        result.extend(self._sparks(textures[f"ray-{family}"], start, duration))
        return result

    def _sparks(self: Self, texture: Texture, start: int, duration: int) -> list[Image]:
        rng = random.Random(f"v5-release-{start}")
        x, y = self.character.core_point(start)
        result: list[Image] = []
        for index in range(40):
            angle = rng.uniform(0, math.tau)
            distance = rng.uniform(170, 440)
            life = rng.randint(850, duration)
            end = start + life

            def value(
                time: float, a: float = angle, d: float = distance, span: int = life
            ) -> tuple[float, float, float, float]:
                progress = (time - start) / span
                reach = 1 - (1 - progress) ** 2
                return (
                    x + math.cos(a) * d * reach,
                    y + math.sin(a) * d * reach,
                    0.13,
                    a,
                )

            result.append(
                Image(
                    f"release-spark-{start}-{index}",
                    (at_ms(start), at_ms(end)),
                    texture.width,
                    texture.height,
                    texture.ref,
                    transform=Transform(
                        position=simplified_curve(
                            start,
                            end,
                            222,
                            (),
                            lambda instant: (
                                canvas_x(value(instant)[0]),
                                canvas_y(value(instant)[1]),
                            ),
                        ),
                        scale=curve(
                            (0.13, SPARK_BIRTH),
                            (
                                tween(
                                    at_ms(start),
                                    at_ms(end),
                                    (0.13, SPARK_BIRTH),
                                    (0.13 * SPARK_GROWTH, SPARK_DEATH),
                                    Ease.OUT_QUAD,
                                ),
                            ),
                        ),
                        rotation=angle_curve(
                            sample_times(start, end, 222), lambda instant: value(instant)[3]
                        ),
                    ),
                    opacity=self.character.opacity(
                        start,
                        end,
                        cast(
                            "Callable[[float], float]",
                            lambda instant, span=life: (1 - (instant - start) / span) ** 2,
                        ),
                        0.005,
                    ),
                    order=SPARK_ORDER,
                    fidelity=SPARK,
                )
            )
        return result


@dataclass(frozen=True, slots=True)
class LeadFlow:
    """The thirty-two spinning spokes and two circulating rings per lead."""

    character: Character

    def elements(self: Self, textures: dict[str, Texture]) -> list[Image]:
        """Every spoke and circulation ring for both lead sections."""
        result: list[Image] = []
        for start, end in LEADS:
            anchors = (end - 3556, end - 86, end - 16, end - 1)
            for index in range(32):
                family = "purple" if index % 2 else "orange"
                result.append(self._spoke(textures[f"ray-{family}"], start, end, index, anchors))
            for index, family in enumerate(("purple", "orange")):
                result.append(
                    self._circulation(
                        textures[f"energy-{family}-broken"], start, end, index, anchors
                    )
                )
        return result

    def _spoke(
        self: Self,
        texture: Texture,
        start: int,
        end: int,
        index: int,
        anchors: tuple[int, ...],
    ) -> Image:
        direction = 1 if index % 2 else -1

        def charge(time: float) -> float:
            if time <= end - 3556:
                return 0.0
            if time >= end - 16:
                return 1.0
            return 0.5 - 0.5 * math.cos(math.pi * (time - (end - 3556)) / (3556 - 16))

        def value(time: float) -> tuple[float, float, float, float]:
            level = charge(time)
            theta = index * math.tau / 32 + spin(time, start, end) * direction
            phase = (min(time, end - 16) - start) / 1778 * math.tau
            length = (70 + 40 * (0.5 + 0.5 * math.sin(phase + index * 1.9))) * (1 - 0.38 * level)
            x, y = self.character.core_point(time)
            return (
                x + math.cos(theta) * length / 2,
                y + math.sin(theta) * length / 2,
                length / 256,
                theta,
            )

        def opacity(time: float) -> float:
            gate = 0.0 if time == end else min(1.0, (time - start) / 111)
            return gate * (0.4 + 0.2 * math.sin((time - start) / 1132 + index) ** 2) / 0.6

        return Image(
            f"lead-spoke-{start}-{index}",
            (at_ms(start), at_ms(end)),
            texture.width,
            texture.height,
            texture.ref,
            transform=_sample(
                start,
                end,
                value,
                28,
                anchors,
                scale=lambda instant: (value(instant)[2], RAY_SCALE_Y + 0.035 * charge(instant)),
            ),
            opacity=self.character.opacity(start, end, opacity, 0.002),
            order=LEAD_ORDER,
            fidelity=SPARK,
        )

    def _circulation(
        self: Self,
        texture: Texture,
        start: int,
        end: int,
        index: int,
        anchors: tuple[int, ...],
    ) -> Image:
        direction = 1 if index else -1

        def value(time: float) -> tuple[float, float, float, float]:
            x, y = self.character.core_point(time)
            _, _, scale, rotation = self.character.body_at(time)
            return (
                x,
                y,
                scale * (1.1 + 0.2 * math.sin((min(time, end - 16) - start) / 566 + index)),
                rotation + spin(time, start, end) * 2.3 * direction,
            )

        def opacity(time: float) -> float:
            gate = 0.0 if time == end else min(1.0, (time - start) / 111)
            return gate * 0.46 * 1.5

        return Image(
            f"lead-circulation-{start}-{index}",
            (at_ms(start), at_ms(end)),
            texture.width,
            texture.height,
            texture.ref,
            transform=_sample(start, end, value, 28, anchors),
            opacity=self.character.opacity(start, end, opacity, 0.002),
            order=CIRCULATION_ORDER,
            fidelity=SPARK,
        )
