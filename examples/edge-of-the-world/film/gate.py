"""The last stair, its inscribed window, and the outward arcs.

All times are song milliseconds. Draw with the current view's Pen and apply
film.accent.exposure to the composited image for the film's polarity and red
pulses. World geometry is shared by the two views through the window.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from itertools import pairwise
from math import cos, dist, exp, isclose, pi, sin, tau
from typing import TYPE_CHECKING

from .accent import TRIPLETS
from .brush import DARK, Pen, noise
from .space import add, cross, ease, mix, pitch, scale, unit, xz, yaw

if TYPE_CHECKING:
    from geomotif.spatial import Point3

    from beatwright.imports.rhythm import HitObject, Rhythm

GATE_CENTRE = (0.0, 3.32, 20.38)
_SLANT = -0.355
_RIGHT = yaw((2.6, 0.0, 0.0), _SLANT)
_UP = (0.0, 2.6, 0.0)
_NORMAL = yaw((0.0, 0.0, 1.0), _SLANT)
_COPPER_STARTS = (236377, 243877)
_PICKUP_START = 231806
_RED = TRIPLETS[-1]
_TRIANGLE = (238252, 238603, 238955)
_CROSSING_TIMES = (246806, 247158, 247275, 247392, 247509)
_CROSSING_ORDER = (0, 3, 1, 4, 2)
_PERIMETER_ORDER = (0, 4, 3, 2, 1, 0, 4, 3, 2, 1, 0, 4)
_OUTREACH = (120, 111, 102, 93, 84, 75, 66, 57, 48, 39, 30, 30)
_LONG_NOTES = tuple(range(247627, 290753, 1875))

type Pickup = tuple[int, complex]


@dataclass(frozen=True, slots=True)
class Etching:
    """One red slider's duration and five welded, normalized joints."""

    time: int
    duration: float
    joints: tuple[complex, ...]


@dataclass(frozen=True, slots=True)
class Copper:
    """One copper slider's duration and head on the unit circle."""

    time: int
    duration: float
    tip: complex


@dataclass(frozen=True, slots=True)
class GateScore:
    """Relative geometry and active attacks for the stair."""

    rose: tuple[Etching, ...]
    copper: tuple[tuple[Copper, ...], ...]
    pickup: tuple[Pickup, ...]
    attacks: tuple[int, ...]


def _head(note: HitObject) -> complex:
    x, y = note.points[0]
    return complex(x - 256, 192 - y)


def _round_point(point: complex, digits: int) -> complex:
    return complex(round(point.real, digits), round(point.imag, digits))


def _direction(point: complex) -> complex:
    if not point:
        raise ValueError("A stair inscription head cannot lie at the playfield centre")
    return _round_point(point / abs(point), 9)


def gate_score(rhythm: Rhythm) -> GateScore:
    """Read the final rose, flipped walks and pickup star using Duality's timings."""
    red = rhythm.active(_RED[0], _CROSSING_TIMES[0])
    if tuple(note.time for note in red) != _RED:
        raise ValueError("Expected the final three red sliders in Duality")
    rose = []
    for i, note in enumerate(red):
        if (
            note.kind != "slider"
            or note.spans != 1
            or len(note.points) != 5
            or not isclose(note.length, 256, abs_tol=0.01)
        ):
            raise ValueError(f"Expected four red segments at {note.time} ms")
        joints = tuple(complex(x - 256, 192 - y) / 133 for x, y in note.points)
        # Weld to the next authored head in contour order (0, 2, 1).
        seam = _head(red[(i - 1) % 3]) / 133
        if abs(joints[-1] - seam) > 0.01 or seam in joints[:-1]:
            raise ValueError(f"Red slider does not meet the next head at {note.time} ms")
        joints = tuple(_round_point(point, 8) for point in (*joints[:-1], seam))
        if any(a == b for a, b in pairwise(joints)):
            raise ValueError(f"Red slider has a zero-length edge at {note.time} ms")
        rose.append(Etching(note.time, round(note.end - note.time, 6), joints))

    copper = []
    for start in _COPPER_STARTS:
        notes = rhythm.active(start, start + 1875)
        if len(notes) != 5 or any(note.kind != "slider" or note.spans != 1 for note in notes):
            raise ValueError(f"Expected five copper sliders at {start} ms")
        copper.append(
            tuple(
                Copper(note.time, round(note.end - note.time, 6), _direction(_head(note)))
                for note in notes
            )
        )
    for a, b in zip(*copper, strict=True):
        if b.time - a.time != 7500 or b.tip != -a.tip:
            raise ValueError("The second copper walk must be a half turn from the first")

    star = rhythm.active(_PICKUP_START, 232628)
    if len(star) != 7 or _head(star[1]) != _head(star[-1]):
        raise ValueError("Expected a pickup and a closed star on the stair")
    pickup = tuple((note.time, _direction(_head(note))) for note in star)
    if any(
        not isclose((b / a).real, -0.809, abs_tol=0.01) for (_, a), (_, b) in pairwise(pickup[1:])
    ):
        raise ValueError("Expected the pickup star to skip a tip on each stroke")
    attacks = tuple(note.time for note in rhythm.active(_PICKUP_START, 249503))
    return GateScore(tuple(rose), tuple(copper), pickup, attacks)


# Relative integer offsets encode the same contours without requiring the map.
_ROSE_OFFSETS = (
    (133j, 34 + 75j, 90 + 51j, 81 - 8j, 115 - 67j),
    (-115 - 67j, -82 - 9j, -90 + 52j, -34 + 74j, 133j),
    (115 - 67j, 48 - 67j, -105j, -48 - 67j, -115 - 67j),
)
_COPPER_OFFSETS = (147 - 131j, -79 - 180j, -196 + 20j, -42 + 192j, 170 + 99j)
_COPPER_TIMES = (236377, 236728, 237080, 237431, 237783)
_PICKUP_HEADS = (
    (231806, -176j),
    (231923, -96j),
    (232158, -57 + 78j),
    (232275, 91 - 30j),
    (232392, -91 - 30j),
    (232509, 57 + 78j),
    (232627, -96j),
)
# fmt: off
_ATTACKS = (
    231806, 231923, 232158, 232275, 232392, 232509, 232627, 233212, 233330, 233447,
    233564, 233916, 234267, 234619, 234853, 234970, 235205, 235322, 235673, 235908,
    236142, 236377, 236728, 237080, 237431, 237783, 238252, 238603, 238955, 239306,
    239423, 239658, 239775, 239892, 240009, 240127, 240712, 240830, 240947, 241064,
    241416, 241767, 242119, 242353, 242470, 242705, 242822, 243173, 243408, 243642,
    243877, 244228, 244580, 244931, 245283, 245752, 246103, 246455, 246806, 246923,
    247158, 247275, 247392, 247509, 247627, 249502,
)
# fmt: on
DUALITY = GateScore(
    tuple(
        Etching(time, 234.374998, tuple(_round_point(p / 133, 8) for p in offsets))
        for time, offsets in zip(_RED, _ROSE_OFFSETS, strict=True)
    ),
    tuple(
        tuple(
            Copper(time + shift, 234.375005 if i < 4 else tail, _direction(sign * point))
            for i, (time, point) in enumerate(zip(_COPPER_TIMES, _COPPER_OFFSETS, strict=True))
        )
        for shift, sign, tail in ((0, 1, 351.562507), (7500, -1, 233.309664))
    ),
    tuple((time, _direction(point)) for time, point in _PICKUP_HEADS),
    _ATTACKS,
)


def _clamp(u: float) -> float:
    return min(1.0, max(0.0, u))


def _flash(age: float, decay: float) -> float:
    return 0.0 if age < 0 else exp(-age / decay)


def _inlay(point: complex, depth: float = 0.0) -> Point3:
    return add(GATE_CENTRE, yaw((2.6 * point.real, 2.6 * point.imag, depth), _SLANT))


def anchor(n: int) -> Point3:
    """Return a spoke of the five-point inlay, clockwise from the top."""
    angle = pi / 2 - tau * n / 5
    return _inlay(0.624 * complex(cos(angle), sin(angle)))


def _rose_tip(k: int, score: GateScore) -> tuple[Etching, int]:
    group, joint = divmod(k, 4)
    return score.rose[-group % 3], joint


def bevel(k: int, width: float = 1.0, depth: float = 0.0, *, score: GateScore = DUALITY) -> Point3:
    """Return one of the 12 concave rim vertices in contour order.

    Width scales the aperture about GATE_CENTRE. Depth moves it along the
    tilted window's normal. Use indices 0 through 11 for the opening mask.
    """
    section, joint = _rose_tip(k, score)
    return _inlay(section.joints[joint] * width, depth)


def _tread(pen: Pen, name: str, at: Point3, depth: float, light: float) -> None:
    b = add(at, (2.08, 0, 0))
    c = add(b, (0, 0, depth))
    d = add(c, (-2.08, 0, 0))
    base = (at, b, c, d)
    deck = tuple(add(v, (0, 0.105, 0)) for v in base)
    if 0.45 * light * pen.alpha >= DARK:
        pen.path(f"{name}/base", (*base, at), 1.3, 0.45 * light)
    # Pen.line preserves the gain above unity on the deck's peak beats.
    for j, (a, b) in enumerate(pairwise((*deck, deck[0]))):
        pen.line(f"{name}/deck/{j}", a, b, 2.1, light)
    for j, (foot, top) in enumerate(zip(base, deck, strict=True)):
        pen.line(f"{name}/riser/{j}", foot, top, 1.6, 0.74 * light)


def _cut_glass(pen: Pen, name: str, section: Etching, t: float, light: float) -> None:
    age = t - section.time
    if age < 0 or light < 0.001:
        return
    joints = tuple(_inlay(p, -0.053) for p in section.joints)
    runs = tuple((a, b, dist(a, b)) for a, b in pairwise(joints))
    reach = sum(run[2] for run in runs) * _clamp(age / section.duration)
    head = joints[0]
    for j, (a, b, length) in enumerate(runs):
        if reach <= 0:
            break
        cut = f"{name}/{j}"
        head = mix(a, b, _clamp(reach / length))
        edge = scale(unit(cross(add(b, a, -1), _NORMAL)), 0.038)
        pen.line(f"{cut}/cut", a, head, 4.25, light)
        for sign in (-1, 1):
            pen.line(
                f"{cut}/edge/{sign}", add(a, edge, sign), add(head, edge, sign), 1.13, light * 0.74
            )
        pen.point(f"{cut}/joint", a, 2.32, light, 12)
        reach -= length
    pen.star(f"{name}/start", joints[0], 3.2, 0.88 * light)
    pen.star(f"{name}/head", head, 4.5, light * _flash(age, 415))


def _fissure(pen: Pen, name: str, t: float, strength: float, score: GateScore) -> None:
    if t < 245752 or strength <= 0:
        return
    life = ease(246455, 247627, t)
    beat = _flash(t - 247627, 460)
    exposed = ease(247392, 248654, t)
    for i in range(12):
        section, joint = _rose_tip(i, score)
        age = t - (section.time + joint * 58.59)
        if age < 0:
            continue
        tip = f"{name}/{i}"
        a = bevel(i, score=score)
        if i % 2 == 0:
            radial = add(a, GATE_CENTRE, -1)
            perp = unit(cross(radial, _NORMAL))
            for h in range(3):
                length = 0.12 + 0.37 * noise(i * 67 + h * 5)
                direction = scale(add(radial, perp, (h - 1) * 1.1), length)
                v = a
                for j in range(1, 9):
                    u = min(j / 8, ease(0, 695, age - 37 * h))
                    w = add(a, scale(direction, u), 0.66 + 0.32 * life + 0.16 * beat)
                    w = add(w, perp, (noise(59 * i + 29 * j + h) - 0.5) * 0.16 * sin(pi * u))
                    pen.line(
                        f"{tip}/crack/{h}/{j}",
                        v,
                        w,
                        (1.03 if h else 1.87) * (1 - 0.59 * u),
                        strength * (0.2 + 0.63 * life) * (1 - 0.75 * u),
                    )
                    v = w
                    if u < j / 8:
                        break
        if not exposed:
            continue
        for j in range(1, 5):
            width, depth = 1 + 0.045 * j * (1 + 0.12 * beat), j * 0.087
            c = bevel(i, width, depth, score=score)
            d = bevel((i + 1) % 12, width, depth, score=score)
            pen.line(f"{tip}/rim/{j}", c, d, 1.24, strength * exposed * (0.69 - 0.11 * j))
            if j == 4:
                pen.line(f"{tip}/seam", a, c, 1.65, strength * exposed * 0.77)
        pen.point(f"{tip}/spark", a, 3.1 + 1.8 * beat, strength * exposed, 27)


def _answer(pen: Pen, name: str, t: float, pickup: tuple[Pickup, ...]) -> None:
    finish = t - pickup[-1][0]
    if t < pickup[0][0] or finish >= 765:
        return
    gain = ease(765, 154, finish) * 0.71
    size = 1.31
    tips = tuple(
        add(add(GATE_CENTRE, scale(_RIGHT, 1.10), point.real), scale(_UP, 1.10), point.imag)
        for _, point in pickup
    )
    pen.star(f"{name}/pickup", tips[0], size * 3.98, gain * _flash(t - pickup[0][0], 217))
    for i in range(1, 6):
        at, next_at = pickup[i][0], pickup[i + 1][0]
        age = t - at
        if age < 0:
            break
        u = _clamp(age / (next_at - at))
        a, b = tips[i : i + 2]
        head = mix(a, b, 0.74 * u + 0.26 * ease(0, 1, u))
        edge = f"{name}/{i}"
        flashback = 0.73 + 0.27 * _flash(age, 260) + 0.22 * _flash(finish, 110)
        pen.line(f"{edge}/trace", a, head, 1.48 * size, gain * flashback)
        pen.line(f"{edge}/taper", mix(a, head, 0.77), head, 2.08 * size, gain * 0.66 * (1 - u))
        pen.star(f"{edge}/tip", a, size * 3.18, gain * (0.48 + 0.52 * _flash(age, 184)))
        if u < 1:
            pen.star(f"{edge}/head", head, 3.48 * size, gain)
    if finish >= 0:
        pen.star(f"{name}/close", tips[-1], size * 4.26, gain * _flash(finish, 180))


def _hands(pen: Pen, name: str, t: float, copper: tuple[tuple[Copper, ...], ...]) -> None:
    for i, row in enumerate(copper):
        age = t - row[0].time
        finish = t - row[-1].time - row[-1].duration
        if age < -469 or finish > 1380:
            continue
        walk = f"{name}/{i}"
        tips = tuple(_inlay(note.tip * 0.675, -0.04) for note in row)
        trace = ease(1380, 250, finish) * ease(246024, 245604, t)
        if age < 0:
            pen.point(f"{walk}/pickup", tips[0], 2.46, ease(-469, 0, age) * 0.55, 29)
        for j, note in enumerate(row):
            elapsed = t - note.time
            if elapsed < 0:
                break
            u = _clamp(elapsed / note.duration)
            a, b = tips[j], tips[(j + 1) % 5]
            head = mix(a, b, u * 0.8 + ease(0, 1, u) * 0.2)
            fire = _flash(elapsed, 285)
            edge = f"{walk}/{j}"
            pen.line(
                f"{edge}/trace",
                a,
                head,
                1.74,
                trace * (0.73 + 0.21 * fire + 0.23 * _flash(finish, 162)),
            )
            pen.star(f"{edge}/tip", a, 3.34, trace * (0.40 + 0.6 * fire))
            pen.point(f"{edge}/head", head, 2.06, trace * _flash(elapsed, 340), 18)


def threshold(
    pen: Pen,
    t: float,
    openness: float,
    out: float,
    *,
    score: GateScore = DUALITY,
    prefix: str = "gate",
) -> None:
    """Draw the stair, rings, inscriptions and fissure through the given Pen.

    Use ease(232627, 241502, t) for openness. The outside view uses its turn
    amount for out, and the aperture-side view uses zero. Prefix scopes IDs.
    """
    if t < 225127:
        return
    s = (t - 232627) * 0.001
    rise = ease(225127, 233000, t)
    for k in range(22):
        v = ease(0, 0.48, rise - k * 0.025)
        if not v:
            break
        step = (-1.04, v * ((k - 10) * 0.12) - 0.12 - (1 - v) * 2, 8 + 0.54 * k)
        beat = _flash(t - (232627 + int(k * 1.5) * 234.375), 290)
        light = 0.62 + 0.22 * cos(k * 0.8 - s * 3.35) + 0.25 * beat
        _tread(
            pen,
            f"{prefix}/stair/{k}",
            step,
            0.63 if k == 21 else 0.50,
            light * v * (1 - out * 0.78),
        )

    bright, clear = openness * (1 - 0.48 * out), 1 - 0.19 * out
    carve = ease(245255, 245752, t)
    hold = ease(232920, 236627, t) * ease(249502, 247627, t)
    if hold:
        lamp = mix((0, 1.66, 18.84), GATE_CENTRE, ease(232627, 241002, t))
        attack = bisect_right(score.attacks, t)
        pulse = _flash(t - score.attacks[attack - 1], 137) if attack else 0.0
        catchlight = _flash(t - 246923, 140)
        radius = (4.35 + 1.9 * pulse) * (1 - 0.54 * carve) + catchlight * 3
        pen.star(f"{prefix}/lantern", lamp, radius, hold)

    ring_light = bright * 0.42 * (1 - 0.73 * carve)
    if ring_light * pen.alpha >= DARK:
        for j in range(3):
            angle = s * 0.16 + j * tau / 3
            fold = (1 - carve) * (0.45 + 0.34 * j) * sin(angle)
            x = yaw(scale(_RIGHT, 0.99), fold)
            y = pitch(scale(_UP, 0.99), 0.56 * cos(angle) * (1 - carve))
            points = tuple(
                add(add(GATE_CENTRE, x, cos(tau * k / 128)), y, sin(tau * k / 128))
                for k in range(129)
            )
            pen.path(f"{prefix}/ring/{j}", points, 1.48, ring_light)

    _answer(pen, f"{prefix}/answer", t, score.pickup)
    _hands(pen, f"{prefix}/copper", t, score.copper)
    for k, at in enumerate(_TRIANGLE):
        a = add(add(GATE_CENTRE, _RIGHT, cos(k * tau / 3)), _UP, sin(k * tau / 3))
        b = add(add(GATE_CENTRE, _RIGHT, cos((k + 1) * tau / 3)), _UP, sin((k + 1) * tau / 3))
        pen.line(f"{prefix}/triangle/{k}", a, b, 1.9, 0.65 * _flash(t - at, 380))
    for i in range(5):
        power = _flash(t - _CROSSING_TIMES[_CROSSING_ORDER.index(i)], 700)
        pen.star(
            f"{prefix}/anchor/{i}",
            anchor(i),
            2.0 + power * 2.8,
            ease(245604, 246806, t)
            * bright
            * (0.52 * (1 - carve) + 0.85 * power + 0.24 * (1 - clear)),
        )
    for i, section in enumerate(score.rose):
        _cut_glass(pen, f"{prefix}/rose/{i}", section, t, 0.98 * clear)
    _fissure(pen, f"{prefix}/bevel", t, 1 - out * 0.68, score)
    for i, (at, spoke) in enumerate(zip(_CROSSING_TIMES, _CROSSING_ORDER, strict=True)):
        age = t - at
        if age < 0:
            break
        a, b = anchor(spoke), anchor(_CROSSING_ORDER[(i + 1) % 5])
        head = mix(a, b, ease(0, 110, age))
        pen.line(f"{prefix}/crossing/{i}/line", a, head, 2.55, (1 - 0.23 * out) * bright)
        pen.point(f"{prefix}/crossing/{i}/head", head, 2.14, _flash(age, 196), 14)


def _arc(source: Point3, target: Point3, reach: float, direction: float, u: float) -> Point3:
    height = sin(pi * u)
    return add(mix(source, target, u), xz(9 * reach * height, direction + u * pi, 6 * height))


def send(pen: Pen, t: float, *, prefix: str = "gate") -> None:
    """Send twelve arcs above the disk from the stair anchors."""
    arcs = zip(_LONG_NOTES[::2], _LONG_NOTES[1::2], _OUTREACH, _PERIMETER_ORDER, strict=True)
    for i, (a, b, outreach, spoke) in enumerate(arcs):
        age = t - a
        if age < 0:
            break
        if age > 19000:
            continue
        climb, leave = ease(a, b, t), ease(b, b + 1875, t)
        r = outreach / _OUTREACH[0]
        source = anchor(spoke)
        direction = pi / 2 - tau * spoke / 5
        target = xz(15 + 6 * r, direction, 11 + 9 * r)

        name = f"{prefix}/send/{i}"
        v = (climb + leave) * 0.5
        fade = 1 - ease(3100, 7100, age)
        if fade * 0.92 * pen.alpha >= DARK:
            points = tuple(_arc(source, target, r, direction, v * (j / 64)) for j in range(65))
            pen.path(f"{name}/filament", points, 4.5, fade * 0.92)
        pen.star(
            f"{name}/head",
            _arc(source, target, r, direction, v),
            8 + 4 * _flash(t - b, 600),
            1 - ease(3800, 19000, age),
        )
        pen.star(f"{name}/source", source, 5, _flash(age, 650))
        for j in range(1, 17):
            pen.point(
                f"{name}/wake/{j}",
                _arc(source, target, r, direction, v * (1 - j * 0.022)),
                2.25,
                fade * (1 - j / 17),
                9,
            )


def glint(pen: Pen, t: float) -> None:
    """Hold the smaller star on the near glass as the disk fills the view."""
    light = ease(247720, 248530, t) * ease(250660, 249470, t)
    if light <= 0:
        return
    for j, spoke in enumerate(_CROSSING_ORDER):
        a, b = anchor(spoke), anchor(_CROSSING_ORDER[(j + 1) % 5])
        pen.line(f"glass/edge/{j}", a, b, 1.16, 0.48 * light)
        pen.point(f"glass/tip/{j}", a, 2.2, light, 6)
    pen.flush()
