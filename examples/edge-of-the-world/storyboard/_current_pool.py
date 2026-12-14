"""Pool waves, reflected lamp and the dust carried into the collector."""

from __future__ import annotations

from dataclasses import replace
from math import cos, exp, fmod, pi, sin, tau
from typing import TYPE_CHECKING

from film import basin, wake
from film.brush import noise
from film.score import DUALITY
from film.space import add, ease, mix, xz

if TYPE_CHECKING:
    from geomotif.spatial import Point3

    from .project import Plot


def guide_radius(t: int) -> float:
    """Let the spring and slider attacks swell the guide before it settles."""
    radius = 3 + 2.8 * wake.spring(t, DUALITY.pool)
    radius += (5.8 - radius) * ease(wake.START, 65400, t)
    radius += 2.45 * ease(77000, wake.ARRIVAL, t)
    for birth, _, _ in DUALITY.heads:
        age = t - birth
        if 0 <= age < 234:
            radius += 0.59 * ease(0, 58, age) * ease(234, 58, age)
    return radius + (3 - radius) * ease(wake.ARRIVAL, wake.END, t)


def takeoff(t: int) -> float:
    """Crossfade the receding spring into the fine guide flare."""
    return ease(wake.START, 62400, t)


def drift(plot: Plot, base: int, seconds: float, count: int, opacity: float) -> None:
    """Raise a fixed set of dust motes through the pool or collector."""
    for j in range(count):
        u = fmod(noise(97 * j + 10) + seconds * (0.004 + 0.01 * noise(13 * j + 6)), 1)
        size = noise(692 * j + 257)
        point = (
            (noise(j * 61 + 12) - 0.5) * 42 + 0.4 * cos(j + 0.3 * seconds),
            12 * (u - 0.5),
            noise(79 * j + 22) * 25 - 5,
        )
        plot.dot(base + j, point, 0.85 + 1.6 * size, opacity * sin(pi * u) * (0.3 + 0.7 * size))


def pools(plot: Plot, t: int, join: basin.Join | None) -> None:
    """Draw the transferred basin and its four satellite springs."""
    release = ease(63400, 65200, t)
    plot = replace(plot, alpha=plot.alpha * (1 - release))
    if plot.alpha <= 0:
        return
    seconds, drift_progress, dive = basin.pool_motion(t)
    rim_detail = ease(62100, 56500, t)
    for spring in range(5):
        base = 1000 + 100 * spring
        if spring == 0:
            center = (0.0, 0.0, 0.0)
            gain, radius = 1 - 0.6 * dive, basin.POOL_RADIUS
            hand = join
            hits = DUALITY.pool
        else:
            center = xz(5.5, spring * pi / 2)
            offset = 1100 * (spring - 1)
            gain, radius = ease(basin.STRIKE + offset, 51400 + offset, t), 2.25
            hand = None
            hits = DUALITY.pool[spring - 1 :: 4]

        ages = tuple(t - hit for hit in hits)
        for k in range(16):
            if spring and k % 4 == 3:
                continue
            _ripple(plot, base, center, gain, radius, hand, k, ages, seconds, drift_progress)

        outer = radius + 0.09
        lip = hand.lip() if hand is not None else 1.0
        moulding = basin.MOULDING if hand is not None else basin.MOULDING[:2]
        for k, profile in enumerate(moulding):
            stone_radius = profile.radius * hand.scale if hand is not None else 0.0
            r = stone_radius + ((outer if k else radius) - stone_radius) * lip
            height = (profile.height - hand.surface[1]) * hand.scale * (1 - lip) if hand else 0.0
            level = 0.92 * gain if k == 0 else 0.34 * gain * rim_detail if k == 1 else 0.0
            stone_level = profile.opacity * 1.03
            feature = base + (16 + k if k < 2 else 50 + k)
            plot.ring(
                feature,
                add(center, (0.0, height, 0.0)),
                (r, 0.0, 0.0),
                (0.0, 0.0, r),
                stone_level + (level - stone_level) * lip,
            )
        for k in range(12):
            point = add(center, xz(outer, k * tau / 12, sin(k * 3 + seconds) * 0.065))
            opacity = gain * rim_detail * (0.4 + 0.25 * cos(k * 0.9 - seconds)) * lip
            plot.dot(base + 20 + k, point, 1.8, opacity)

        power = 0.0
        for age in ages:
            if age >= 0:
                power += ease(0, 165, age) * exp(-age / 825)
        light = add(center, (0.0, 0.12 + power * 0.24, 0.0))
        size = (3 if spring else 4) + power * 2.8
        if hand is not None:
            lift = hand.lift()
            reflection_size = basin.REFLECTION_SIZE * hand.scale
            reflection_gain = basin.REFLECTION_OPACITY
            plot.star(
                base + 40,
                mix(hand.lamp, light, lift),
                reflection_size + (size - reflection_size) * lift,
                reflection_gain + (gain - reflection_gain) * lift,
            )
        elif spring == 1 and t >= wake.START:
            blend = takeoff(t)
            if blend < 1:
                point = add(wake.flight(t, DUALITY.pool), wake.MOUTH)
                plot.star(base + 40, point, guide_radius(t), 1 - blend)
        else:
            plot.star(base + 40, light, size, gain)
        if spring:
            shaft = 1 - ease(wake.START, 63300, t) if spring == 1 else 1.0
            plot.line(
                base + 41,
                center,
                add(center, (0.0, 10.0, 0.0)),
                1.5,
                gain * (0.21 + 0.57 * power) * shaft,
            )
    drift(plot, 1600, seconds + 12, 26, 0.55 * rim_detail * (join.lip() if join else 1))


def _ripple(
    plot: Plot,
    base: int,
    center: Point3,
    gain: float,
    radius: float,
    hand: basin.Join | None,
    k: int,
    ages: tuple[int, ...],
    seconds: float,
    drift_progress: float,
) -> None:
    phase = (k + 0.5) / 16
    wave = 0.0
    for age in ages:
        delay = age - phase * 1250
        if 0 <= delay < 2400:
            wave += (
                ease(0, 235, delay)
                * exp(-delay / 510)
                * sin(delay * 0.009)
                * ease(2400, 2000, delay)
            )
    reach = radius * (0.04 + 0.93 * phase)
    r = reach * (1 + 0.052 * wave)
    alive = hand.wave(phase) if hand else 1.0
    if hand:
        r = hand.ripple(k, r)
    ripple = sin(phase * pi) * alive
    u = (r, 0.09 * ripple * sin(seconds * 0.94 - 3 * r), 0.0)
    v = (0.0, 0.09 * ripple * cos(seconds * 0.94 - 3 * r), r)
    crest_brightness = 0.38 * cos(8.1 * phase - 1.36 * seconds) ** 2
    band = 0.22 + crest_brightness + 0.55 * abs(wave)
    # The central pool's conic splits into short crests as the wave rises.
    lifted = ease(0, 0.55, alive) if base == 1000 else 0.0
    flat = 0.0 if k % 2 else 0.079
    light = min(1.0, gain * band * (0.75 if k % 4 else 1))
    plot.ring(
        base + k,
        add(center, (0.0, 0.22 * wave * ripple, 0.0)),
        u,
        v,
        (1 - lifted) * (flat + (light - flat) * alive),
    )
    if lifted <= 0:
        return

    count = 28 + 4 * (k // 3)
    if hand:
        reach = hand.ripple(k, reach)

    def crest(n: int) -> Point3:
        angle = tau * n / count
        w = sin(4 * angle - reach * 3 + seconds * 0.94)
        return xz(
            reach * (1 + alive * (0.05 * w * drift_progress + 0.045 * wave)),
            angle,
            (0.18 * w + 0.22 * wave) * ripple,
        )

    power = (0.26 + crest_brightness + 0.48 * abs(wave)) * (1 - ease(0, 1, phase - 0.60))
    volume = (flat + (power * gain - flat) * alive) * lifted
    width = 0.74 + ((1.28 if k % 4 else 2.14) - 0.74) * alive
    a = crest(0)
    for n in range(1, count + 1):
        b = crest(n)
        plot.line(30000 + 64 * k + n, a, b, width, volume)
        a = b
