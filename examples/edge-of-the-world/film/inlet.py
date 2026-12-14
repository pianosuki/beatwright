"""Draw the five pools and their twenty windings in river coordinates."""

from __future__ import annotations

from collections.abc import Callable
from itertools import groupby
from math import cos, exp, fmod, pi, sin, tau
from typing import TYPE_CHECKING

from . import basin, riverbed, wake
from .space import add, ease, mix
from .space import xz as _xz

if TYPE_CHECKING:
    from .brush import Pen


def _springs(
    p: Pen,
    t: float,
    guide: Callable[[], None],
    seconds: float,
    drift: float,
    dive: float,
    release: float,
    join: basin.Join | None,
) -> None:
    for j in range(5):
        name = f"spring/{j}"
        if j == 0:
            centre = (0.0, 0.0, 0.0)
            gain = 1 - 0.6 * dive
            radius, count = basin.POOL_RADIUS, basin.POOL_RIPPLES
            hits = p.score.pool
        else:
            centre = _xz(5.5, pi * 0.5 + (j - 1) * pi / 2)
            onset = 1100 * (j - 1)
            gain = ease(basin.STRIKE + onset, 51400 + onset, t)
            radius, count = 2.25, 10
            hits = p.score.pool[j - 1 :: 4]
        centre = add(centre, wake.MOUTH, -1)
        hand = join if j == 0 else None
        lip = hand.lip() if hand else 1.0
        gain *= 1 - release
        ages = tuple(t - hit for hit in hits if hit <= t)
        power = sum(ease(0, 165, age) * exp(-age / 825) for age in ages)

        for k in range(count):
            phase = (k + 0.5) / count
            r = radius * (0.04 + phase * 0.93)
            alive = hand.wave(phase) if hand else 1.0
            if hand:
                r = hand.ripple(k, r)
            delayed = (age - phase * 1250 for age in ages)
            amp = sum(
                ease(0, 235, age) * exp(-age / 510) * sin(age * 0.009)
                for age in delayed
                if 0 <= age < 2000
            )
            volume = 0.26 + 0.38 * cos(8.1 * phase - seconds * 1.36) ** 2 + 0.48 * abs(amp)
            light = gain * volume * (1 - ease(0, 1, phase - 0.60))
            width = 1.2 if k % 4 else 2.1
            if hand:
                flat_width = basin.NAVE_RIPPLE_WIDTH * hand.scale
                flat_light = 0.0 if k % 2 else 0.083
                width = flat_width + (width - flat_width) * alive
                light = flat_light + (light - flat_light) * alive
            height = alive * sin(phase * pi)
            points = []
            for step in range(65):
                angle = tau * (step / 64)
                wave = sin(4 * angle - r * 3 + seconds * 0.94)
                reach = r * (1 + alive * (0.05 * wave * drift + 0.045 * amp))
                y = (0.18 * wave + 0.22 * amp) * height
                points.append(add(centre, _xz(reach, angle, y)))
            p.path(f"{name}/ripple/{k}", tuple(points), width, light)

        moulding = basin.MOULDING if hand else basin.MOULDING[:3]
        for k, profile in enumerate(moulding):
            r = radius + 0.052 * k
            h = 0.0
            strength = gain * (0.93 if k == 0 else 0.3 if k < 3 else 0.0)
            width = 1.0 if k else 2.0
            if hand:
                stone_radius = profile.radius * hand.scale
                stone_strength = profile.opacity * 1.03
                stone_width = profile.width * basin.STONE_WIDTH_SCALE * hand.scale
                r = stone_radius + (r - stone_radius) * lip
                h = (profile.height - hand.surface[1]) * hand.scale * (1 - lip)
                strength = stone_strength + (strength - stone_strength) * lip
                width = stone_width + (width - stone_width) * lip
            rim = tuple(add(centre, _xz(r, tau * step / 112, h)) for step in range(113))
            p.path(f"{name}/rim/{k}", rim, width, strength)
        for k in range(32):
            dot = _xz(radius + 0.08, k * tau / 32, sin(k * 3 + seconds) * 0.08)
            p.point(f"{name}/dot/{k}", add(centre, dot), 1.7, gain * 0.7 * lip, 7.0)

        if j == 1 and t >= wake.START:
            guide()
            gain *= 1 - ease(wake.START, 63300, t)
        else:
            lamp = add(centre, (0.0, 0.12 + power * 0.24, 0.0))
            size = (3 if j else 4) + power * 2.8
            brightness = gain
            if hand:
                lift = hand.lift()
                lamp = mix(add(hand.lamp, wake.MOUTH, -1), lamp, lift)
                reflection_size = basin.REFLECTION_SIZE * hand.scale
                size = reflection_size + (size - reflection_size) * lift
                brightness = (
                    basin.REFLECTION_OPACITY + (brightness - basin.REFLECTION_OPACITY) * lift
                )
            p.star(f"{name}/lamp", lamp, size, brightness)
        if j:
            top = add(centre, (0.0, 10.0, 0.0))
            p.line(f"{name}/upright", centre, top, 1.25, gain * (0.21 + 0.57 * power))


def _windings(p: Pen, t: float, seconds: float, drift: float, dive: float) -> None:
    travel = ease(wake.INLET, wake.OPEN, t)
    unfurl = ease(wake.INLET, riverbed.UNFURLED, t)
    river_seconds, _, z = wake.current(t)
    runs = groupby(riverbed.segments(t), key=lambda segment: segment.rail)
    for winding, rail in enumerate(riverbed.WINDING_RAILS):
        name = f"rail_m{-rail}" if rail < 0 else f"rail_{rail}"
        if t < wake.START:
            # The geometry helper starts with the guide. These frames use the
            # same 42-edge pool winding, sampled at their own clock time.
            points = tuple(riverbed._winding(winding, k / 42, seconds, dive) for k in range(43))
            p.path(name, points, 1.45, drift * 0.46)
        else:
            _, segments = next(runs)
            run = tuple(segments)
            points = (run[0].a, *(segment.b for segment in run))
            opacity = tuple(segment.opacity for segment in run)
            p.path(name, points, run[0].width, opacity)

        v = fmod(seconds * 0.18 + winding / 20 + 1, 1)
        bead = riverbed._winding(winding, v, seconds, dive)
        if t >= wake.INLET:
            downstream = riverbed._strand(rail, z + 52.5 * (1 - v), river_seconds)
            bead = mix(bead, downstream, unfurl)
        p.point(f"{name}/bead", bead, 1.9, drift * sin(pi * v) * (1 - travel), 10.0)


def inlet(p: Pen, t: float, guide: Callable[[], None]) -> None:
    """Queue the five pools from TRANSFER to wake.OPEN on the song clock.

    Use a river-local Pen with `wake.camera(t)`. Look up the active basin join
    on the same clock. During the overlap, queue this after the
    sanctuary. The guide callback preserves paint order when the guide starts moving.
    """
    if t < basin.TRANSFER:
        return
    join = basin.join_at(t)
    seconds, drift, dive = basin.pool_motion(t)
    release = ease(63400, 65200, t)
    if release < 1:
        _springs(p, t, guide, seconds, drift, dive, release, join)
    else:
        guide()

    _windings(p, t, seconds, drift, dive)
    dust = 0.7 * (1 - ease(63000, 68300, t)) * (1 - release)
    if join:
        dust *= join.lip()
    offset = add((0.0, 0.0, 0.0), wake.MOUTH, -1)
    p.powder("pool/dust", seconds + 12, 260, dust, offset)
