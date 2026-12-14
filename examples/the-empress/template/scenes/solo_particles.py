"""Animate the solo's 523 rising rays and 168 rim orbs.

Particles spawn in the lower band, and every sixth ray is pink. Most drift
upward, slow and move radially outward. Assign particles still alive at the
halt to a stratified ring of target angles and release them on Hermite curves.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from dataclasses import dataclass
from typing import Self, cast

from scenes.character import Character
from scenes.effects import Texture, canvas_x, canvas_y, fraction
from scenes.motion import angle_curve, sample_times, simplified_curve

from beatwright.author import Fidelity, Image, Transform, at_ms

START = 174199
SLOW = 186643
RADIAL = 188421
FINISH = 216199
HALT = 186643
RELEASE = 188421
CENTER = (320.0, 240.0)
MEAN_SPEED = 0.2569175649510075
RAY_FAMILIES = ("red", "orange", "yellow", "green", "purple")
RAY_SPEED_RANGE = (0.8, 2.0)
ORB_SPEED_RANGE = (0.28, 0.55)
BOTTOM = (520.0, 570.0)
# Above the castle panels (-70..-66) and below the vignette (-50), as shipped.
BAND_ORDERS = (-62, -60, -58, -56)
RING_RADIUS = 205.0
RING_GAP = 30.0
RING_SPEED_RAMP = 300

PARTICLE = Fidelity(2.0, 0.005, motion_budget="per_track")


@dataclass(frozen=True, slots=True)
class Mote:
    """Store one seeded mote's birth, motion and release geometry."""

    name: str
    birth: int
    death: int
    x: float
    y: float
    vx: float
    vy: float
    length: float
    width: float
    base_angle: float
    family: str
    survives: bool
    axis: float
    speed: float
    stop_x: float
    stop_y: float
    band: int
    delta: float
    orb: bool
    size: float

    @property
    def shifted_y(self: Self) -> float:
        """Return the birth height after the bottom-origin shift."""
        return self.y + self.delta


def _reconstruction(time: float) -> float:
    if time <= 215088:
        return 1.0
    if time >= 216199:
        return 0.0
    progress = (time - 215088) / (216199 - 215088)
    return 0.5 + 0.5 * math.cos(math.pi * progress)


def _point(mote: Mote, time: float) -> tuple[float, float]:
    """Return the position during drift, slowdown and radial release."""
    if not mote.survives or time <= SLOW:
        return (
            mote.x + mote.vx * (time - mote.birth),
            mote.shifted_y + mote.vy * (time - mote.birth),
        )
    if time <= RADIAL:
        progress = (time - SLOW) / (RADIAL - SLOW)
        integral = (RADIAL - SLOW) * (progress - progress**2 + progress**3 / 3)
        base_x = mote.x + mote.vx * (SLOW - mote.birth)
        base_y = mote.shifted_y + mote.vy * (SLOW - mote.birth)
        return (base_x + mote.vx * integral, base_y + mote.vy * integral)
    distance = mote.speed * (time - RADIAL)
    return (
        mote.stop_x + math.cos(mote.axis) * distance,
        mote.stop_y + mote.delta + math.sin(mote.axis) * distance,
    )


def _angle(mote: Mote, time: float) -> float:
    """Ease the ray angle from the drift direction to the radial axis."""
    initial = mote.base_angle
    direction = mote.axis if mote.survives else initial
    if mote.survives and SLOW < time < RADIAL:
        progress = 0.5 - 0.5 * math.cos(math.pi * (time - SLOW) / (RADIAL - SLOW))
        delta = (direction - initial + math.pi) % math.tau - math.pi
        return initial + delta * progress
    return direction if mote.survives and time >= RADIAL else initial


def _opacity(mote: Mote, time: float) -> float:
    fade_in = min(1.0, (time - mote.birth) / 96)
    if mote.survives and time <= RADIAL:
        fade_out = 1.0
    else:
        fade_out = min(1.0, max(0.0, (mote.death - time) / 160))
    return max(0.0, fade_in * fade_out * _reconstruction(time))


def _wrap_near(value: float, reference: float, period: float = math.tau) -> float:
    while value - reference > period / 2:
        value -= period
    while value - reference < -period / 2:
        value += period
    return value


def _hermite(
    start: tuple[float, float],
    velocity: tuple[float, float],
    end: tuple[float, float],
    end_velocity: tuple[float, float],
    progress: float,
    duration: float,
) -> tuple[float, float]:
    h00 = 2 * progress**3 - 3 * progress**2 + 1
    h10 = progress**3 - 2 * progress**2 + progress
    h01 = -2 * progress**3 + 3 * progress**2
    h11 = progress**3 - progress**2
    return tuple(
        h00 * start[axis]
        + h10 * duration * velocity[axis]
        + h01 * end[axis]
        + h11 * duration * end_velocity[axis]
        for axis in range(2)
    )  # type: ignore[return-value]


def _rain() -> list[Mote]:
    rng = random.Random("v63-single-lead-rays")
    count = math.ceil((SLOW - START) * 42 / 1000)
    result: list[Mote] = []
    for index in range(count):
        birth = START + round(index * 1000 / 42)
        life = rng.randint(1600, 3400)
        nominal = birth + life
        x = rng.uniform(-140, 780)
        y = rng.uniform(480, 570) if index > 42 else rng.uniform(0, 520)
        vx = rng.uniform(-130, 130) * 1.18 * 2 / life
        vy = -rng.uniform(420, 800) * 1.18 * 2 / life
        length = rng.uniform(20, 55) * 1.16 * 1.5
        width = rng.uniform(2, 4.5) + 2
        base_angle = math.atan2(vy, vx)
        family = rng.choice(RAY_FAMILIES)
        survives = nominal > SLOW
        axis, speed, stop_x, stop_y, death = 0.0, 0.0, 0.0, 0.0, nominal
        if survives:
            slow_x = x + vx * (SLOW - birth)
            slow_y = y + vy * (SLOW - birth)
            duration = RADIAL - SLOW
            stop_x = slow_x + vx * duration / 3
            stop_y = slow_y + vy * duration / 3
            axis = math.atan2(stop_y - 240, stop_x - 320)
            speed = MEAN_SPEED * rng.uniform(*RAY_SPEED_RANGE)
            death = min(FINISH, RADIAL + rng.randint(1500, 2900))
        band = rng.randrange(4)
        name = f"v63-rain-{index}"
        target = BOTTOM[0] + (BOTTOM[1] - BOTTOM[0]) * fraction(name + ":bottom-y")
        result.append(
            Mote(
                name,
                birth,
                death,
                x,
                y,
                vx,
                vy,
                length,
                width,
                base_angle,
                family,
                survives,
                axis,
                speed,
                stop_x,
                stop_y,
                band,
                target - y,
                False,
                0.0,
            )
        )
    return result


def _orbs() -> list[Mote]:
    rng = random.Random("v63-single-lead-orbs")
    count = math.ceil((SLOW - START) * 13.5 / 1000)
    result: list[Mote] = []
    for index in range(count):
        birth = START + round(index * 1000 / 13.5)
        life = rng.randint(2000, 4000)
        nominal = birth + life
        x = rng.uniform(-105, 745)
        y = rng.uniform(30, 490)
        vx = rng.uniform(-95, 95) * 2 / life
        vy = -rng.uniform(60, 165) * 2 / life
        size = rng.uniform(0.084, 0.168)
        survives = nominal > SLOW
        axis, speed, stop_x, stop_y, death = 0.0, 0.0, 0.0, 0.0, nominal
        if survives:
            slow_x = x + vx * (SLOW - birth)
            slow_y = y + vy * (SLOW - birth)
            duration = RADIAL - SLOW
            stop_x = slow_x + vx * duration / 3
            stop_y = slow_y + vy * duration / 3
            axis = math.atan2(stop_y - 240, stop_x - 320)
            speed = MEAN_SPEED * rng.uniform(*ORB_SPEED_RANGE)
            death = min(FINISH, RADIAL + rng.randint(3600, 6200))
        band = rng.randrange(4)
        name = f"v63-orb-{index}"
        target = BOTTOM[0] + (BOTTOM[1] - BOTTOM[0]) * fraction(name + ":bottom-y")
        result.append(
            Mote(
                name,
                birth,
                death,
                x,
                y,
                vx,
                vy,
                0.0,
                0.0,
                math.atan2(vy, vx),
                "",
                survives,
                axis,
                speed,
                stop_x,
                stop_y,
                band,
                target - y,
                True,
                size,
            )
        )
    return result


def _assignments(motes: list[Mote]) -> dict[str, float]:
    """Sort by approach angle and rotate the ring before assigning release angles."""
    rows = []
    for mote in motes:
        if not mote.survives:
            continue
        point = _point(mote, HALT)
        angle = math.atan2(point[1] - CENTER[1], point[0] - CENTER[0]) % math.tau
        rows.append((angle, mote.name))
    rows.sort()
    count = len(rows)
    best: tuple[float, dict[str, float]] | None = None
    for offset in range(count):
        assigned: dict[str, float] = {}
        cost = 0.0
        for index, (approach, name) in enumerate(rows):
            target = ((index + offset + 0.5) % count) * math.tau / count
            target = _wrap_near(target, approach)
            cost += (target - approach) ** 2
            assigned[name] = target
        if best is None or cost < best[0]:
            best = (cost, assigned)
    return best[1] if best else {}


def _ring_radius(motes: list[Mote], textures: dict[str, Texture]) -> float:
    """Return the rendered half-extent of one survivor family."""
    return max(textures[_texture_name(mote)].visible_width * _scale(mote)[0] / 2 for mote in motes)


def _texture_name(mote: Mote) -> str:
    if mote.orb:
        return "spark-solo-rim"
    if int(mote.name.rsplit("-", 1)[1]) % 6 == 0:
        return "ray-pink"
    return f"ray-{mote.family}"


def _scale(mote: Mote) -> tuple[float, float]:
    return (mote.size, mote.size) if mote.orb else (mote.length / 256, mote.width / 32)


@dataclass(frozen=True, slots=True)
class SoloParticles:
    """The rain, the orbs and their survivor release."""

    character: Character

    def elements(self: Self, textures: dict[str, Texture]) -> list[Image]:
        """Every rain ray and rim orb, with the survivor release applied."""
        rays = [mote for mote in _rain() if mote.survives]
        orbs = [mote for mote in _orbs() if mote.survives]
        inner = RING_RADIUS - _ring_radius(rays, textures) - _ring_radius(orbs, textures) - RING_GAP
        rings = {
            False: (_assignments(rays), RING_RADIUS),
            True: (_assignments(orbs), inner),
        }
        motes = _rain() + _orbs()
        result: list[Image] = []
        for mote in motes:
            assignments, radius = rings[mote.orb]
            result.append(self._element(mote, textures[_texture_name(mote)], assignments, radius))
        return result

    def _element(
        self: Self, mote: Mote, texture: Texture, assignments: dict[str, float], radius: float
    ) -> Image:
        survivor = mote.survives and mote.name in assignments
        if survivor:
            target_angle = assignments[mote.name]
            halt = _point(mote, HALT)
            before = _point(mote, HALT - 20)
            velocity = ((halt[0] - before[0]) / 20, (halt[1] - before[1]) / 20)
            target = (
                CENTER[0] + math.cos(target_angle) * radius,
                CENTER[1] + math.sin(target_angle) * radius,
            )
            full_speed = max(0.28, min(0.72, math.hypot(*velocity)))
            initial = _angle(mote, HALT)
            final = _wrap_near(target_angle, initial, math.pi)

            def position(time: float) -> tuple[float, float]:
                if time <= HALT:
                    return _point(mote, time)
                if time <= RELEASE:
                    return _hermite(
                        halt,
                        velocity,
                        target,
                        (0.0, 0.0),
                        (time - HALT) / (RELEASE - HALT),
                        RELEASE - HALT,
                    )
                elapsed = time - RELEASE
                if elapsed < RING_SPEED_RAMP:
                    progress = elapsed / RING_SPEED_RAMP
                    distance = full_speed * RING_SPEED_RAMP * (progress**3 - 0.5 * progress**4)
                else:
                    distance = full_speed * (elapsed - RING_SPEED_RAMP / 2)
                return (
                    target[0] + math.cos(target_angle) * distance,
                    target[1] + math.sin(target_angle) * distance,
                )

            def rotation(time: float) -> float:
                if not mote.orb:
                    if time <= HALT:
                        return _angle(mote, time)
                    if time <= RELEASE:
                        progress = 0.5 - 0.5 * math.cos(math.pi * (time - HALT) / (RELEASE - HALT))
                        return initial + (final - initial) * progress
                    return final
                return 0.0

            step = 10
        else:

            def plain_position(time: float, m: Mote = mote) -> tuple[float, float]:
                return _point(m, time)

            def plain_rotation(time: float, m: Mote = mote) -> float:
                return 0.0 if m.orb else _angle(m, time)

            position, rotation = plain_position, plain_rotation
            step = 55

        scale = _scale(mote)
        return Image(
            mote.name,
            (at_ms(mote.birth), at_ms(mote.death)),
            texture.width,
            texture.height,
            texture.ref,
            transform=Transform(
                position=simplified_curve(
                    mote.birth,
                    mote.death,
                    step,
                    (HALT, RELEASE, RELEASE + RING_SPEED_RAMP) if survivor else (),
                    lambda time: (canvas_x(position(time)[0]), canvas_y(position(time)[1])),
                    1.0,
                ),
                scale=scale,
                rotation=angle_curve(
                    sample_times(
                        mote.birth,
                        mote.death,
                        step,
                        (HALT, RELEASE, RELEASE + RING_SPEED_RAMP) if survivor else (),
                    ),
                    rotation,
                    0.002,
                ),
            ),
            opacity=self.character.opacity(
                mote.birth,
                mote.death,
                cast("Callable[[float], float]", lambda time, m=mote: _opacity(m, time)),
                0.002,
            ),
            order=BAND_ORDERS[mote.band],
            fidelity=PARTICLE,
        )
