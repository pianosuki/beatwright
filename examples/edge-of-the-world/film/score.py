"""Read Duality's rhythm and express each figure in relative coordinates."""

from __future__ import annotations

from dataclasses import dataclass
from math import atan2, cos, pi, sin, tau
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from beatwright.imports.rhythm import Rhythm

type Note = tuple[int, float, float]


@dataclass(frozen=True, slots=True)
class Score:
    """Pool attacks in ms, then each spark's birth in ms and launch vector."""

    pool: tuple[int, ...]
    heads: tuple[Note, ...]


def _vector(p: tuple[float, float]) -> complex:
    return complex(p[0] - 256, 192 - p[1])


def river_score(rhythm: Rhythm) -> Score:
    """Take the corners of eight squares and answer each with four slider vectors."""
    pools = tuple(obj.time for obj in rhythm.active(48877, 63877))
    heads = rhythm.active(63877, 78877)
    if len(pools) != 8 or len(heads) != 64 or any(obj.kind != "slider" for obj in heads):
        raise ValueError("Expected eight pool attacks and 64 river sliders in Duality")
    if len(set(pools)) != 8 or len({obj.time for obj in heads}) != 64:
        raise ValueError("Each pool attack and river slider needs a distinct start time")
    result = []
    for i in range(0, 64, 8):
        phrase = heads[i : i + 8]
        corners = [_vector(obj.points[0]) for obj in phrase[:4]]
        centre = sum(corners) / 4
        for j, obj in enumerate(phrase):
            displacement = (
                corners[j] - centre if j < 4 else _vector(obj.points[-1]) - _vector(obj.points[0])
            )
            ray = displacement / 32
            result.append((obj.time, ray.real, ray.imag))
    return Score(pools, tuple(result))


# These relative vectors let the scene play without installing the beatmap.
DUALITY = Score(
    (48877, 50752, 52627, 54502, 56377, 58252, 60127, 62002),
    (
        (63877, 0.53125, -0.40625),
        (64111, -0.40625, -0.53125),
        (64345, -0.53125, 0.40625),
        (64580, 0.40625, 0.53125),
        (64814, 0.7442083785859328, 1.3023646625253829),
        (65048, -0.6201736677478085, 1.0853039185586653),
        (65283, -0.9999999916181004, 0.0),
        (65517, -0.3802650801304335, -0.6464506362217355),
        (65752, -0.53125, 0.40625),
        (65986, 0.40625, 0.53125),
        (66220, 0.53125, -0.40625),
        (66455, -0.40625, -0.53125),
        (66689, -0.7442083785859328, -1.3023646625253824),
        (66923, 0.6201736677478085, -1.0853039185586653),
        (67158, 0.9999999916181004, 0.0),
        (67392, 0.3802650801304326, 0.6464506362217364),
        (67627, 0.40625, 0.53125),
        (67861, 0.53125, -0.40625),
        (68095, -0.40625, -0.53125),
        (68330, -0.53125, 0.40625),
        (68564, -1.2967607295829726, 0.7539306567342869),
        (68798, -0.31046918523230893, 1.2108298224060015),
        (69033, 0.26311740358668523, 0.964763813151178),
        (69267, 0.6431196692673895, 0.3858718015604339),
        (69502, -0.40625, -0.53125),
        (69736, -0.53125, 0.40625),
        (69970, 0.40625, 0.53125),
        (70205, 0.53125, -0.40625),
        (70439, 1.2967607295829726, -0.7539306567342869),
        (70673, 0.31046918523230804, -1.2108298224060015),
        (70908, -0.26311740358668523, -0.964763813151178),
        (71142, -0.6431196692673904, -0.3858718015604339),
        (71377, 0.171875, -0.296875),
        (71611, 0.296875, 0.171875),
        (71845, -0.171875, 0.296875),
        (72080, -0.296875, -0.171875),
        (72314, 1.4999999416507848, 0.0),
        (72548, 1.0806339742974753, 0.6282755664520199),
        (72783, 0.49613893419824606, 0.8682431348469324),
        (73017, 0.0, 0.7499999708253942),
        (73252, -0.171875, -0.296875),
        (73486, -0.296875, 0.171875),
        (73720, 0.171875, 0.296875),
        (73955, 0.296875, -0.171875),
        (74189, -1.4999999416507848, 0.0),
        (74423, -1.0806339742974753, 0.6282755664520199),
        (74658, -0.49613893419824695, 0.8682431348469324),
        (74892, 0.0, 0.7499999708253942),
        (75127, 0.171875, -0.296875),
        (75361, 0.296875, 0.171875),
        (75595, -0.171875, 0.296875),
        (75830, -0.296875, -0.171875),
        (76064, 1.4478395015597139, 0.39212319833908893),
        (76298, 1.2082019372001938, 0.3205433710939287),
        (76533, 0.9665615497601561, 0.256434696875143),
        (76767, 0.7246761765114105, 0.19324698040304256),
        (77002, -0.171875, -0.296875),
        (77236, -0.296875, 0.171875),
        (77470, 0.171875, 0.296875),
        (77705, 0.296875, -0.171875),
        (77939, -1.442285865357066, 0.41208167581630484),
        (78173, -1.201904924476782, 0.3434014069933662),
        (78408, -0.9615239395814257, 0.2747211255946933),
        (78642, -0.7190985565587331, 0.2130662389803657),
    ),
)


@dataclass(frozen=True, slots=True)
class Arm:
    """One radial slider expressed in its own ring, with the duration of one attack."""

    time: int
    duration: float
    angle: float
    speed: float
    length: float
    inward: bool


def launch_score(rhythm: Rhythm, *, second: bool = False) -> tuple[Arm, ...]:
    """Recover the radial pattern and snap the editor rounding to the nearest spoke."""
    start, end, count = (183877, 185752, 5) if second else (105127, 108877, 12)
    notes = rhythm.active(start, end)
    if len(notes) != count:
        raise ValueError(f"Expected {count} radial sliders starting at {start} ms")
    steps, phase, seat = (5, pi / 2, 110) if second else (6, -5 * pi / 6, 88)
    arms = []
    for note in notes:
        if note.kind != "slider" or note.spans != 1 or note.sv is None or note.length <= 0:
            raise ValueError(f"Expected a single radial slider at {note.time} ms")
        a, b = _vector(note.points[0]), _vector(note.points[-1])
        inward = abs(b) < abs(a)
        near, far = (b, a) if inward else (a, b)
        index = round((atan2(far.imag, far.real) - phase) * steps / tau)
        angle = phase + index * tau / steps
        rotation = complex(cos(angle), sin(angle))
        if abs(far / rotation - abs(far)) > 2.2 or abs(near / rotation - seat) > 2.6:
            raise ValueError(f"Slider at {note.time} ms misses its launch spoke")
        # Keep the precision of the film's original motion sheet.
        arms.append(
            Arm(
                note.time,
                round(note.end - note.time, 7),
                round(angle, 10),
                round(note.sv, 6),
                round(note.length / 32, 6),
                inward,
            )
        )
    return tuple(arms)


FIRST_GATE = (
    Arm(105127, 234.3749980, -2.6179938780, 0.4, 1.0, False),
    Arm(105478, 234.3749980, 0.5235987756, 0.4, 1.0, False),
    Arm(105830, 234.3749980, 2.6179938780, 0.8, 2.0, False),
    Arm(106181, 234.3749980, -0.5235987756, 0.8, 2.0, False),
    Arm(106533, 234.3749909, 1.5707963268, 1.2, 3.0, False),
    Arm(106884, 234.3749909, -1.5707963268, 1.2, 3.0, False),
    Arm(107236, 234.3749980, 0.5235987756, 1.6, 4.0, False),
    Arm(107587, 234.3749980, -2.6179938780, 1.6, 4.0, False),
    Arm(107939, 117.1874990, -0.5235987756, 1.6, 2.0, True),
    Arm(108173, 117.1874990, 2.6179938780, 2.0, 2.5, True),
    Arm(108408, 117.1874954, 0.5235987756, 2.4, 3.0, True),
    Arm(108642, 117.1874954, -2.6179938780, 2.8, 3.5, True),
)
SECOND_GATE = (
    Arm(183877, 234.3749980, 1.5707963268, 0.4, 1.0, True),
    Arm(184228, 234.3749980, 2.8274333882, 0.8, 2.0, True),
    Arm(184580, 234.3749909, -2.1991148575, 1.2, 3.0, True),
    Arm(184931, 234.3749980, -0.9424777961, 1.6, 4.0, True),
    Arm(185283, 234.3749980, 0.3141592654, 2.0, 5.0, True),
)
