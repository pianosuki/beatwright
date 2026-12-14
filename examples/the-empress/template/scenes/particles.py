"""Draw the seeded choir sparks, lead spirals and rear tremors.

Choir motes drift up and right and peak at 0.9 opacity. Lead motes spiral inward
and accelerate as the core charges. Rear tremors jitter behind choirs and
leads. Lead motes and rear tremors peak at full opacity.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import pairwise
from typing import Self, cast

from scenes.character import Character, window
from scenes.effects import Texture, canvas_x, canvas_y, fraction
from scenes.motion import (
    angle_curve,
    linear_curve,
    piecewise,
    simplified_curve,
)

from beatwright.author import Curve, Fidelity, Image, Transform, at_ms, curve, rad, tween

CHOIRS = ((42643, 56865), (71088, 85310), (245310, 259532))
LEADS = ((115532, 129754), (216865, 231088))
CHOIR_FAMILIES = ("crimson", "purple", "gold")
LEAD_FAMILIES = ("purple", "orange")
TREMOR_FAMILIES = ("red", "ember", "scarlet")
CHOIR_PEAK = 0.9
CHOIR_ADDED_REDS = 6
CHOIR_RATE = 10
LEAD_RATE = 0.021
TREMOR_LEAD_RATE = 16.5

PARTICLE = Fidelity(2.0, 0.005, motion_budget="per_track")
# Above the castle panels (-70..-66) and below the vignette (-50), as shipped.
PARTICLE_ORDER = -60
FIRE_ORDER = -60

type ChoirRecord = tuple[int, int, int, int, str, float, float, float, float]


def _envelope(birth: int, death: int, value: Callable[[int], float]) -> Curve:
    """Three-point opacity through the peak.

    The ranked delivery keeps start, peak and end for the fields it simplifies
    (``opacity_envelope`` in the original optimizer), so a dense fade would
    disagree with the shipped storyboard even where the values agree.
    """
    step = max(1, (death - birth) // 64)
    peak = max(range(birth, death + 1, step), key=value)
    points = [(birth, value(birth)), (peak, value(peak)), (death, value(death))]
    return curve(
        points[0][1],
        tuple(
            tween(at_ms(first[0]), at_ms(second[0]), first[1], second[1])
            for first, second in pairwise(points)
            if second[0] > first[0]
        ),
    )


def _tremor_times(birth: int, death: int, interval: int = 330) -> list[int]:
    """Sample a rear tremor every 330 ms to match the ranked storyboard."""
    times = list(range(birth, death, interval))
    if not times or times[0] != birth:
        times.insert(0, birth)
    if times[-1] != death:
        times.append(death)
    return times


def _mote(
    name: str,
    texture: Texture,
    birth: int,
    death: int,
    position: Callable[[int], tuple[float, float]],
    scale: float,
    opacity: Curve,
    step_ms: int,
    tolerance: float = 1.5,
    samples: list[int] | None = None,
) -> Image:
    def path(time: int) -> tuple[float, float]:
        return canvas_x(position(time)[0]), canvas_y(position(time)[1])

    return Image(
        name,
        (at_ms(birth), at_ms(death)),
        texture.width,
        texture.height,
        texture.ref,
        transform=Transform(
            position=(
                linear_curve(samples, path)
                if samples is not None
                else simplified_curve(birth, death, step_ms, (), path, tolerance)
            ),
            scale=(scale, scale),
            rotation=rad(0.0),
        ),
        opacity=opacity,
        order=PARTICLE_ORDER,
        fidelity=PARTICLE,
    )


@dataclass(frozen=True, slots=True)
class ChoirParticles:
    """Draw rising choir motes and their red copies."""

    character: Character

    def elements(self: Self, textures: dict[str, Texture]) -> list[Image]:
        """Emit the seeded choir motes and their red copies."""
        result: list[Image] = []
        for start, end in CHOIRS:
            result.extend(self._choir(start, end, textures))
            result.extend(self._reds(start, end, textures))
        return result

    def _params(self: Self, start: int, end: int) -> Iterator[ChoirRecord]:
        rng = random.Random(f"v5-particles:{start}:False:False")
        count = math.ceil((end - start) / 1000 * CHOIR_RATE)
        for index in range(count):
            birth = start + round(index * 1000 / CHOIR_RATE)
            nominal = rng.randint(1600, 2800)
            visible = min(end, birth + nominal)
            if visible - birth < 120:
                continue
            family = rng.choice(CHOIR_FAMILIES)
            x = rng.uniform(-100, 740)
            y = rng.uniform(100, 500)
            dx = rng.uniform(-85, 85)
            dy = -rng.uniform(55, 160)
            rng.uniform(0.09, 0.22)
            rng.uniform(0.25, 0.55)
            yield index, birth, visible, nominal, family, x, y, dx, dy

    def _v5_sizes(self: Self, start: int, end: int) -> dict[int, float]:
        """Sample choir mote scales from the separate V5 seed stream."""
        rng = random.Random(f"v5-particles:{start}:False:False")
        count = math.ceil((end - start) / 1000 * CHOIR_RATE)
        sizes: dict[int, float] = {}
        for index in range(count):
            birth = start + round(index * 1000 / CHOIR_RATE)
            visible = min(end, birth + rng.randint(1600, 2800))
            if visible - birth < 120:
                continue
            rng.choice(CHOIR_FAMILIES)
            rng.uniform(0.25, 0.55)
            rng.uniform(-100, 740)
            rng.uniform(100, 500)
            rng.uniform(-85, 85)
            rng.uniform(55, 160)
            sizes[index] = rng.uniform(0.09, 0.22)
        return sizes

    def _choir(self: Self, start: int, end: int, textures: dict[str, Texture]) -> list[Image]:
        result: list[Image] = []
        sizes = self._v5_sizes(start, end)
        for index, birth, visible, nominal, family, x, y, dx, dy in self._params(start, end):
            fade = min(222, (visible - birth) / 3)

            def position(
                time: float,
                a: int = birth,
                span: int = nominal,
                cx: float = x,
                cy: float = y,
                mx: float = dx,
                my: float = dy,
            ) -> tuple[float, float]:
                progress = (time - a) / span
                return (
                    cx + mx * progress + 12 * math.sin(progress * math.pi),
                    cy + my * progress,
                )

            result.append(
                _mote(
                    f"particle-{start}-{index}",
                    textures[f"spark-{family}"],
                    birth,
                    visible,
                    position,
                    sizes[index],
                    self.character.opacity(
                        birth,
                        visible,
                        cast(
                            "Callable[[float], float]",
                            lambda time, a=birth, b=visible, f=fade: (
                                CHOIR_PEAK * window(time, a, b, f)
                            ),
                        ),
                        0.002,
                    ),
                    222,
                )
            )
        return result

    def _reds(self: Self, start: int, end: int, textures: dict[str, Texture]) -> list[Image]:
        candidates = sorted(
            self._params(start, end),
            key=lambda record: fraction(f"v64-choir-red-additions:particle-{start}-{record[0]}"),
        )[:CHOIR_ADDED_REDS]
        texture = textures["spark-scarlet"]
        sizes = self._v5_sizes(start, end)
        result: list[Image] = []
        for red, record in enumerate(candidates):
            index, birth, visible, nominal, _, x, y, dx, dy = record
            offset_x = -18 + 36 * fraction(f"v64-choir-red-{start}-{red}:x")
            offset_y = -12 + 24 * fraction(f"v64-choir-red-{start}-{red}:y")
            fade = min(222, (visible - birth) / 3)

            def position(
                time: float,
                a: int = birth,
                span: int = nominal,
                cx: float = x + offset_x,
                cy: float = y + offset_y,
                mx: float = dx,
                my: float = dy,
            ) -> tuple[float, float]:
                progress = (time - a) / span
                return (
                    cx + mx * progress + 12 * math.sin(progress * math.pi),
                    cy + my * progress,
                )

            result.append(
                _mote(
                    f"v64-choir-red-{start}-{red}",
                    texture,
                    birth,
                    visible,
                    position,
                    sizes[index],
                    self.character.opacity(
                        birth,
                        visible,
                        cast(
                            "Callable[[float], float]",
                            lambda time, a=birth, b=visible, f=fade: (
                                CHOIR_PEAK * window(time, a, b, f)
                            ),
                        ),
                        0.002,
                    ),
                    222,
                )
            )
        return result


@dataclass(frozen=True, slots=True)
class LeadParticles:
    """The inward spiral motes that tighten as a lead charges."""

    character: Character

    def elements(self: Self, textures: dict[str, Texture]) -> list[Image]:
        """Every seeded lead mote for both leads."""
        result: list[Image] = []
        for start, end in LEADS:
            rng = random.Random(f"v6-inward-{start}")
            count = math.ceil((end - start) * LEAD_RATE)
            for index in range(count):
                birth = start + round(index / 21 * 1000)
                if end - birth < 150:
                    continue
                charge = max(0.0, (birth - (end - 3556)) / 3556)
                life = round(rng.randint(1800, 2800) * (1 - 0.58 * charge))
                death = min(end, birth + life)
                radius = rng.uniform(230, 470)
                angle = rng.uniform(0, math.tau)
                size = rng.uniform(0.10, 0.22)
                rng.uniform(0.36, 0.66)
                family = rng.choice(LEAD_FAMILIES)
                result.append(
                    self._mote(
                        f"lead-particle-{start}-{index}",
                        textures[f"spark-{family}"],
                        start,
                        end,
                        birth,
                        death,
                        radius,
                        angle,
                        size,
                        charge,
                    )
                )
        return result

    def _mote(
        self: Self,
        name: str,
        texture: Texture,
        lead_start: int,
        lead_end: int,
        birth: int,
        death: int,
        radius: float,
        angle: float,
        size: float,
        charge: float,
    ) -> Image:
        dx = math.cos(angle) * radius
        dy = math.sin(angle) * radius
        initial = math.hypot(dx, dy)
        theta0 = math.atan2(dy, dx)
        turns = 2.3 + 2.2 * charge
        exponent = 1.24 + 1.35 * charge

        def position(time: float) -> tuple[float, float]:
            progress = (time - birth) / (death - birth)
            progress = progress**exponent
            theta = theta0 + progress * turns
            reach = initial * (1 - 0.985 * progress)
            x, y = self.character.core_point(time)
            return (
                x + math.cos(theta) * reach,
                y + math.sin(theta) * reach * 0.76,
            )

        fade = min(160, (death - birth) / 3)
        return _mote(
            name,
            texture,
            birth,
            death,
            position,
            size,
            self.character.opacity(
                birth,
                death,
                cast(
                    "Callable[[float], float]",
                    lambda time, a=birth, b=death, f=fade: window(time, a, b, f),
                ),
                0.002,
            ),
            55,
        )


@dataclass(frozen=True, slots=True)
class RearAmbience:
    """The background tremors that jitter under every choir and lead."""

    character: Character

    def elements(self: Self, textures: dict[str, Texture]) -> list[Image]:
        """Every seeded rear tremor under the lead sections."""
        result: list[Image] = []
        for start, end in LEADS:
            result.extend(self._field(start, end, TREMOR_LEAD_RATE, textures))
        return result

    def _field(
        self: Self, start: int, end: int, rate: float, textures: dict[str, Texture]
    ) -> list[Image]:
        rng = random.Random(f"v61-tremor-{start}")
        count = math.ceil((end - start) * rate / 1000)
        result: list[Image] = []
        for index in range(count):
            birth = start + round(index * 1000 / rate)
            life = rng.randint(2000, 4000)
            if birth + life > end:
                continue
            death = birth + life
            x = rng.uniform(-105, 745)
            y = rng.uniform(30, 490)
            dx = rng.uniform(-95, 95)
            dy = rng.uniform(-100, 100)
            size = rng.uniform(0.075, 0.15)
            rng.uniform(0.55, 0.82)
            phase = rng.uniform(0, math.tau)
            family = rng.choice(TREMOR_FAMILIES)

            def position(
                time: float,
                a: int = birth,
                span: int = life,
                cx: float = x,
                cy: float = y,
                mx: float = dx,
                my: float = dy,
                ph: float = phase,
            ) -> tuple[float, float]:
                progress = (time - a) / span
                return (
                    cx + mx * progress + 2.8 * math.sin((time - a) * 0.19 + ph),
                    cy + my * progress + 2.3 * math.sin((time - a) * 0.237 + ph),
                )

            result.append(
                _mote(
                    f"tremor-{start}-{index}",
                    textures[f"spark-{family}"],
                    birth,
                    death,
                    position,
                    size,
                    _envelope(
                        birth,
                        death,
                        cast(
                            "Callable[[int], float]",
                            lambda time, a=birth, b=death: window(time, a, b, 380),
                        ),
                    ),
                    330,
                    samples=_tremor_times(birth, death),
                )
            )
        return result


FIRE_START, FIRE_END = 174199, 188421
FIRE_ENVELOPE = ((174199, 0.0), (174480, 1.0), (187976, 1.0), (188421, 0.0))


@dataclass(frozen=True, slots=True)
class PurpleFire:
    """The staggered purple tongues and rising wisps under the solo vignette."""

    character: Character

    def elements(self: Self, textures: dict[str, Texture]) -> list[Image]:
        """Every seeded tongue and wisp."""
        result: list[Image] = []
        rng = random.Random("v61-purple-fire")
        for index in range(720):
            birth = FIRE_START + round(index * (FIRE_END - FIRE_START) / 720)
            life = rng.randint(650, 1350)
            death = min(FIRE_END, birth + life)
            if death - birth < 150:
                continue
            x = rng.uniform(-145, 785)
            width = rng.uniform(0.44, 0.82)
            height = rng.uniform(0.34, 0.72)
            phase = rng.uniform(0, math.tau)
            sway = rng.uniform(9, 26)
            base = rng.uniform(488, 512)
            result.append(
                self._tongue(
                    textures[f"flame-purple-{index % 6}"],
                    index,
                    birth,
                    death,
                    x,
                    width,
                    height,
                    phase,
                    sway,
                    base,
                )
            )
        for index in range(240):
            birth = FIRE_START + round(index * (FIRE_END - FIRE_START) / 240)
            death = min(FIRE_END, birth + rng.randint(500, 1050))
            if death - birth < 120:
                continue
            x = rng.uniform(-120, 760)
            size = rng.uniform(0.10, 0.25)
            travel = rng.uniform(65, 150)
            phase = rng.uniform(0, math.tau)
            result.append(
                self._wisp(textures["flame-purple-4"], index, birth, death, x, size, travel, phase)
            )
        return result

    def _tongue(
        self: Self,
        texture: Texture,
        index: int,
        birth: int,
        death: int,
        x: float,
        width: float,
        height: float,
        phase: float,
        sway: float,
        base: float,
    ) -> Image:
        span = death - birth

        def value(time: float) -> tuple[float, float, float, float, float]:
            progress = (time - birth) / span
            sx = (
                width
                * (1 - 0.32 * progress)
                * (0.94 + 0.06 * math.sin((time - birth) * 0.039 + phase))
            )
            sy = (
                height
                * (0.52 + 0.65 * math.sin(math.pi * progress / 2))
                * (1 + 0.09 * math.sin((time - birth) * 0.024 + phase))
            )
            angle = 0.075 * math.sin((time - birth) * 0.008 + phase)
            return (
                x + sway * math.sin(progress * 3.4 + phase) * progress,
                base - 152 * sy,
                sx,
                sy,
                angle,
            )

        def opacity(time: float) -> float:
            progress = (time - birth) / span
            return float(
                0.72
                * max(0.0, math.sin(math.pi * progress)) ** 0.65
                * piecewise(FIRE_ENVELOPE, time)
            )

        return self._flame(f"purple-flame-{index}", texture, birth, death, value, opacity)

    def _wisp(
        self: Self,
        texture: Texture,
        index: int,
        birth: int,
        death: int,
        x: float,
        size: float,
        travel: float,
        phase: float,
    ) -> Image:
        span = death - birth

        def value(time: float) -> tuple[float, float, float, float, float]:
            progress = (time - birth) / span
            return (
                x + 12 * math.sin((time - birth) / 180 + phase),
                480 - travel * progress,
                size * (1 - 0.6 * progress),
                size * 1.9,
                0.12 * math.sin((time - birth) / 160 + phase),
            )

        def opacity(time: float) -> float:
            return max(0.0, 0.38 * math.sin(math.pi * (time - birth) / span))

        return self._flame(f"purple-fire-wisp-{index}", texture, birth, death, value, opacity)

    def _flame(
        self: Self,
        name: str,
        texture: Texture,
        birth: int,
        death: int,
        value: Callable[[int], tuple[float, float, float, float, float]],
        opacity: Callable[[int], float],
    ) -> Image:
        # Match the ranked storyboard's ``sampled_transport`` by sampling only at
        # birth, midpoint and death. Intermediate samples introduce extra sway.
        times = [birth, (birth + death) // 2, death]
        return Image(
            name,
            (at_ms(birth), at_ms(death)),
            texture.width,
            texture.height,
            texture.ref,
            transform=Transform(
                position=linear_curve(
                    times, lambda time: (canvas_x(value(time)[0]), canvas_y(value(time)[1]))
                ),
                scale=linear_curve(times, lambda time: (value(time)[2], value(time)[3])),
                rotation=angle_curve(times, lambda time: value(time)[4], 0.002),
            ),
            opacity=_envelope(birth, death, opacity),
            order=FIRE_ORDER,
            fidelity=PARTICLE,
        )
