"""Draw portrait impact pulses and silhouette auras.

Each flash draws a bright copy of the part and two echoes that expand from
the body centre. The strongest hits add a paired aura on the same transform.
The sky reversal before the solo uses the same echo motion with a contracting
factor. Sample the analytic rig directly to preserve the authored motion.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Self, cast

from scenes.character import (
    AURA_ORDER,
    PULSE_ORDER,
    Character,
    window,
)
from scenes.effects import GENERAL, Texture
from scenes.motion import keyframe_curve, piecewise

from beatwright.author import Image, at_ms

PARTS = ("wing_l", "wing_r", "flandre")

# Flash strength increases across each of the three crescendo groups.
FLASH_STARTS = (
    28421,
    42643,
    49754,
    56865,
    71088,
    78199,
    85310,
    99532,
    106643,
    108421,
    110199,
    111976,
    113754,
    115532,
    122643,
    129754,
    143976,
    158199,
    165310,
    167088,
    168865,
    170643,
    216865,
    223976,
    231088,
    243532,
    243977,
    244421,
    245310,
    252421,
)
CRESCENDOS = (
    (106643, 108421, 110199, 111976, 113754),
    (165310, 167088, 168865, 170643),
)
CRESCENDO_POWERS = (0.30, 0.46, 0.63, 0.81, 1.0)
FINAL_GROUP = (243532, 243977, 244421)
FINAL_POWERS = (0.36, 0.66, 1.0)

FLASH_DURATION = 700
FLASH_OPACITY = 0.78
OUTWARD = ((820, 400, 0.24, 0.25), (920, 510, 0.14, 0.17))
SKY_START, SKY_PEAK, SKY_END = 172421, 172865, 173977
LEADS = ((115532, 129754), (216865, 231088))
AURA_OPACITY = 0.28
AURA_RAMP = 222


def powers() -> dict[int, float]:
    """The reviewed per-flash strength."""
    table: dict[int, float] = {}
    for group in CRESCENDOS:
        for index, start in enumerate(group):
            table[start] = CRESCENDO_POWERS[index]
    for start, power in zip(FINAL_GROUP, FINAL_POWERS, strict=True):
        table[start] = power
    return table


def _rig(character: Character, name: str) -> Callable[[float], tuple[float, float, float, float]]:
    if name == "flandre":
        return character.body_at
    return lambda instant: character.wing_at(name, instant)


@dataclass(frozen=True, slots=True)
class PortraitPulses:
    """The impact copy, the two outward echoes and the sky reversal."""

    character: Character

    def elements(self: Self, textures: dict[str, Texture]) -> list[Image]:
        """Every pulse layer for every reviewed flash start."""
        strengths = powers()
        result: list[Image] = []
        for start in FLASH_STARTS:
            power = strengths.get(start, 1.0)
            for name in PARTS:
                result.extend(self._part(textures, name, start, power))
        result.extend(self._sky(textures))
        return result

    def _part(
        self: Self, textures: dict[str, Texture], name: str, start: int, power: float
    ) -> list[Image]:
        texture = textures[f"{name}-flash"]
        rig = _rig(self.character, name)
        result: list[Image] = []
        for layer, (duration, travel, extent, opacity) in enumerate(OUTWARD):
            expansion = extent * (0.55 + 0.45 * power)

            def value(
                time: float,
                r: Callable[[float], tuple[float, float, float, float]] = rig,
                a: int = start,
                e: float = expansion,
                d: int = travel,
            ) -> tuple[float, float, float, float]:
                x, y, scale, angle = r(time)
                bx, by, _, _ = self.character.body_at(time)
                progress = min(1.0, (time - a) / d)
                factor = 1.0 + e * (1.0 - (1.0 - progress) ** 2)
                return (
                    bx + (x - bx) * factor,
                    by + (y - by) * factor,
                    scale * factor,
                    angle,
                )

            peak = power * opacity
            result.append(
                Image(
                    f"portrait-outward-{start}-{name}-{layer}",
                    (at_ms(start), at_ms(start + duration)),
                    texture.width,
                    texture.height,
                    texture.ref,
                    transform=self.character.transform(
                        start,
                        start + duration,
                        value,
                        (start + 32, start + 220, start + travel),
                        step_ms=16,
                    ),
                    opacity=keyframe_curve(
                        (
                            (start, 0.0),
                            (start + 32, peak),
                            (start + 220, peak * 0.84),
                            (start + duration, 0.0),
                        )
                    ),
                    order=PULSE_ORDER[name],
                    fidelity=GENERAL,
                )
            )
        result.append(
            Image(
                f"portrait-flash-{start}-{name}",
                (at_ms(start), at_ms(start + FLASH_DURATION)),
                texture.width,
                texture.height,
                texture.ref,
                transform=self.character.transform(start, start + FLASH_DURATION, rig),
                opacity=self.character.opacity(
                    start,
                    start + FLASH_DURATION,
                    cast(
                        "Callable[[float], float]",
                        lambda instant, a=start, p=power: (
                            p * FLASH_OPACITY * (1.0 - (instant - a) / FLASH_DURATION) ** 2
                        ),
                    ),
                ),
                order=PULSE_ORDER[name],
                fidelity=GENERAL,
            )
        )
        return result

    def _sky(self: Self, textures: dict[str, Texture]) -> list[Image]:
        result: list[Image] = []
        envelope = (
            (SKY_START, 0.0),
            (172643, 0.85),
            (SKY_PEAK, 1.0),
            (173310, 0.65),
            (SKY_END, 0.0),
        )
        for name in PARTS:
            texture = textures[f"{name}-flash"]
            rig = _rig(self.character, name)
            for layer in (0, 1):
                peak = 1.15 - layer * 0.055
                points = (
                    (SKY_START, 1.0),
                    (SKY_PEAK, peak),
                    (SKY_END, 0.92),
                )

                def value(
                    time: float,
                    r: Callable[[float], tuple[float, float, float, float]] = rig,
                    table: tuple[tuple[int, float], ...] = points,
                ) -> tuple[float, float, float, float]:
                    x, y, scale, angle = r(time)
                    bx, by, _, _ = self.character.body_at(time)
                    amount = piecewise(table, time)
                    return (
                        bx + (x - bx) * amount,
                        by + (y - by) * amount,
                        scale * amount,
                        angle,
                    )

                alpha = 0.19 - layer * 0.055
                result.append(
                    Image(
                        f"sky-reverse-{name}-{layer}",
                        (at_ms(SKY_START), at_ms(SKY_END)),
                        texture.width,
                        texture.height,
                        texture.ref,
                        transform=self.character.transform(
                            SKY_START,
                            SKY_END,
                            value,
                            (172643, SKY_PEAK, 173310),
                            step_ms=16,
                        ),
                        opacity=keyframe_curve(
                            tuple((time, value * alpha) for time, value in envelope)
                        ),
                        order=PULSE_ORDER[name],
                        fidelity=GENERAL,
                    )
                )
        return result


@dataclass(frozen=True, slots=True)
class Auras:
    """The padded silhouette aura that rides each lead section."""

    character: Character

    def elements(self: Self, textures: dict[str, Texture]) -> list[Image]:
        """One aura per part per lead section."""
        result: list[Image] = []
        for name in PARTS:
            texture = textures[f"aura-{name}"]
            rig = _rig(self.character, name)
            for start, end in LEADS:
                result.append(
                    Image(
                        f"aura-{name}-{start}",
                        (at_ms(start), at_ms(end)),
                        texture.width,
                        texture.height,
                        texture.ref,
                        transform=self.character.transform(start, end, rig),
                        opacity=self.character.opacity(
                            start,
                            end,
                            cast(
                                "Callable[[float], float]",
                                lambda instant, a=start, b=end: (
                                    AURA_OPACITY
                                    * window(instant, a, b, AURA_RAMP)
                                    * (0.86 + 0.14 * math.sin((instant - a) / 566) ** 2)
                                ),
                            ),
                        ),
                        order=AURA_ORDER[name],
                        fidelity=GENERAL,
                    )
                )
        return result
