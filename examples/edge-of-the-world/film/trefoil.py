"""From three winding knots to the single viewpoint of the Penrose triangle."""

from __future__ import annotations

from functools import cache
from math import cos, exp, fmod, pi, sin, sqrt, tau
from typing import TYPE_CHECKING

from geomotif.knots import torus_knot, tube_section
from geomotif.spatial import Camera

from .accent import lens
from .brush import Pen, light, noise
from .score import DUALITY
from .sky import atlas
from .space import add, ease, mix, pitch, polar, roll, scale
from .wake import Mark

if TYPE_CHECKING:
    from geomotif.spatial import Point3

    from beatwright.author.paths import PathFrame

    from .second import Peak


def _knots(p: Pen, s: float, beat: float, strength: float) -> None:
    def radius(u: float) -> float:
        return 0.89 + 0.48 * cos(3 * tau * u + s)

    for layer in range(3):

        def pose(q: Point3, layer: int = layer) -> Point3:
            x, y, z = roll(pitch(q, 0.34 * sin(s + layer)), -0.46 * s + layer * 0.76)
            return x, y, z + layer * 18 - 21

        knot = torus_knot(
            2, 3, major_radius=9.7, minor_radius=5.4, vertical_radius=6.5, transform=pose
        )
        # Six rails share each moving frame. The cross-sections follow the
        # world reference axis to keep each hoop aligned as the knot moves.
        frames = tuple(tube_section(knot, i / 174, radius=radius) for i in range(175))
        for k in range(6):
            angle = tau * k / 6
            rail = tuple(f.point(angle) for f in frames)
            p.path(
                f"knot/{layer}/rail/{k}",
                rail,
                1.3 if k % 3 else 2.12,
                strength * (0.4 if k % 3 else 0.91),
            )
        for k in range(84):
            u = k / 84.0
            wave = (0.5 + 0.5 * cos(9 * tau * u - 6.702 * s)) ** 5
            section = tube_section(knot, u, radius=radius)
            name = f"knot/{layer}/ring/{k}"
            p.path(
                name,
                tuple(section.point(tau * j / 8) for j in range(9)),
                1.6,
                (0.3 + 0.58 * wave) * strength,
            )
            if k % 7 == 0:
                p.star(
                    name + "/bead", section.center, 3.1 + beat * 2, strength * (0.4 + 0.5 * wave)
                )
        for k in range(5):
            p.star(f"knot/{layer}/light/{k}", knot(k / 5 + s * 0.14), 4.3 + 2.5 * beat, strength)


def _triangle(p: Pen, t: float, opacity: float, peak: Peak) -> None:
    # Construct the joins once in the view where all three arms line up.
    # The same projected seam lives on a different plane for each arm.
    side = 56.0
    h = side * sqrt(3) / 2
    a, b = 4 * side, 5 * side / sqrt(3)
    seam = (
        (-a, -b, 0.0),
        (-a + side * 0.5, h - b, 0.0),
        (a - 1.5 * side, h - b, 0.0),
        (a - 2 * side, 2 * h - b, 0.0),
    )
    release = ease(194900, 202200, t)
    for j, (depth, tone) in enumerate(((18.0, 0.34), (12.0, 0.085), (7.8, 0.56))):
        phase = j * tau / 3
        age = t - peak.triangle.times[peak.triangle.order.index(j)]
        hit = exp(-age / 378) if age >= 0 else 0.0

        def world(point: Point3, phase: float = phase, depth: float = depth, j: int = j) -> Point3:
            x, y, _ = roll(point, -phase)
            panel = scale((x, y, 670.0), depth / 670)
            return add(roll(panel, release * (j - 1) * 0.83), polar(5 * release, pi / 2 - phase))

        shape = (
            *tuple(world(q) for q in reversed(seam)),
            world((a, -b, 0.0)),
            *tuple(world(roll(q, tau / 3)) for q in seam),
        )
        pixels = []
        for q in shape:
            projected = p.view.project_point(q)
            if projected is None or projected.depth < 0.2:
                break
            pixels.append((640 + projected.x, 360 - projected.y))
        if len(pixels) != len(shape):
            continue
        name = f"triangle/{j}"
        p.flush()
        p.frame.face(name, pixels, level=p.alpha * opacity * (tone + 0.31 * hit))
        p.path(name + "/outline", (*shape, shape[0]), 2.9 * depth / 10, opacity * (0.8 + 0.2 * hit))
        p.star(name + "/joint", world((0.0, -b, 0.0)), (3.3 + 2.6 * hit) * depth / 10, opacity)
        start, stop = world((-a + 0.5 * side, -b, 0.0)), world((a, -b, 0.0))
        p.star(name + "/head", mix(start, stop, 1 - hit), depth / 2, opacity * hit)


@cache
def _streaks() -> tuple[tuple[float, float, float, float], ...]:
    return tuple(
        (
            tau * noise(17 * i + 45),
            125 + 69 * noise(i * 13 + 2),
            0.22 + 0.75 * noise(i * 31),
            2 + 24 * noise(i * 41 + 11),
        )
        for i in range(360)
    )


def _reply(p: Pen, t: float, peak: Peak) -> None:
    sites = tuple(polar(3.29, pi * 0.5 - tau * index / 5, 6.74) for index in peak.reply.order)
    strength = ease(193252, 192925, t)
    for k, start in enumerate(peak.reply.times):
        if t < start:
            break
        a, b = sites[k], sites[(k + 1) % len(sites)]
        tip = mix(a, b, ease(start, start + 225, t))
        name = f"return/{k}"
        p.line(name, a, tip, 2.45, 0.92 * strength)
        p.star(name + "/start", a, 3.61, strength)
        p.star(name + "/tip", tip, 3, strength)


def road(frame: PathFrame, t: float, alpha: float, peak: Peak) -> None:
    """Open a pinhole into depth, then put the eye on the common line of sight."""
    s = (t - 187627) * 0.001
    glide = min(1.0, max(0.0, s / 5.61))
    reach = 1 - (1 - glide) ** 1.71
    leave = ease(194420, 199860, t)
    beat = peak.pulse(t, 136)
    eye = add(
        add(
            mix((0.0, 0.0, -40.0), (0.0, 0.0, 0.0), reach),
            (1.24 * sin(tau * glide), 0.95 * sin(pi * glide), 0.0),
        ),
        (10 * leave, 4.7 * sin(pi * leave), 7.3 * leave),
    )
    target = (-3.2 * leave, 0.8 * leave, 12.0)
    bank = -0.235 * sin(tau * glide) - 0.32 * sin(pi * leave)
    gain = min(1.0, max(0.0, (t - 187627) / 632)) ** 0.51
    camera = Camera(
        eye=eye, target=target, focal=6 + (431 + 233 * reach - 152 * leave) * gain, roll=bank
    )
    p = Pen(frame, lens(camera, t), DUALITY, alpha)
    align = ease(190167, 193020, t)
    canopy = (1 - 0.90 * align) * ease(197320, 195040, t)
    atlas(p, t, (0.26 + 0.31 * gain) * ease(198077, 194752, t))
    if canopy:
        _knots(p, s, peak.pulse(t), canopy)
        for i, (angle, start, level, radius) in enumerate(_streaks()):
            d = fmod(start - s * 4.4, 69.0)
            strength = canopy * ease(68, 27, d) * level
            h = polar(radius, angle, d + eye[2])
            name = f"fall/{i}"
            p.line(
                name,
                h,
                add(h, (0.0, 0.0, 0.18 + 7 * exp(-max(0.0, s) * 2) + beat * 0.58)),
                1.55,
                strength,
            )
            p.point(name + "/head", h, 2.6, strength, 11)
    show = ease(191340, 193218, t) * ease(198611, 196274, t)
    if show > 0.001:
        _triangle(p, t, show, peak)
    _reply(p, t, peak)
    p.star("axis", (0.0, 0.0, 12.0), 5.2 + beat * 3, 1 - 0.89 * align)
    p.flush()
    light(frame, "flare", Mark(640, 360, 8 * (1 - gain), alpha * (1 - gain)))
