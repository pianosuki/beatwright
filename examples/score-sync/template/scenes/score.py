"""Debussy's Première Arabesque, bars 1 through 7 and a closing E major chord.

Adapted from Keith OHara's public-domain Mutopia edition (piece 1777),
based on Durand et Fils, 1904. The arrangement adds a low bowed pedal.
The MIDI pitches and touches drive both the sample-free piano synthesis and
the pool and dome motion. The score code is MIT-licensed.
"""

from fractions import Fraction

BPM = 96
BAR_BEATS = 4
BAR_MS = 60_000 * BAR_BEATS // BPM
BEATS = 32
DURATION_MS = 60_000 * BEATS // BPM
# Beat, concert MIDI key and touch. The two hands divide the first
# two gestures, then keep independent clocks in bars six and seven.
notes: list[tuple[Fraction, int, float]] = []


def play(start: int, rate: int, keys: tuple[int, ...], touch: float) -> None:
    """Place a run on the score. Zero means a rest."""
    for i, key in enumerate(keys):
        if key:
            weight = 0.80 + 0.19 * (1 - abs(2 * i / len(keys) - 1))
            notes.append((Fraction(start) + Fraction(i, rate), key, touch * weight))


# Opening triplets. The second note is E4 (MIDI 64).
play(0, 3, (61, 64, 69, 73, 76, 78, 80, 75, 71, 68, 63, 59), 0.90)
play(4, 3, (57, 61, 66, 69, 73, 75, 76, 71, 68, 64, 59, 56), 0.76)
play(8, 3, (54, 57, 61, 0, 66, 69, 52, 57, 61, 0, 66, 69), 0.65)
play(9, 1, (73, 78, 73), 1.04)
play(12, 3, (51, 57, 61, 0, 66, 69, 49, 57, 64, 0, 69, 73), 0.68)
play(13, 1, (73, 78, 81), 1.08)
play(16, 3, (47, 54, 57, 61, 63, 66, 69, 73, 75, 73, 71, 69), 0.79)
play(17, 3, (81, 0, 0, 0, 0, 0, 0, 80, 78), 0.99)
play(20, 2, (40, 47, 52, 56, 59, 56, 52, 47, 40, 49, 52, 56, 61, 56, 52, 47), 0.64)
play(21, 3, (76, 78, 73, 76, 71, 73, 68, 71, 66, 68, 64, 68), 0.95)
play(25, 1, (63, 0, 61, 59), 0.85)
play(28, 3, (40, 47, 52, 56, 59, 64), 0.52)
MELODY = tuple(sorted(notes))
ATTACKS = tuple(sorted({t for t, _, _ in notes}))
PEDAL = (0, 4, 8, 10, 12, 14, 16, 20, 24, 28, 32)
ROOTS = (
    (0, 45),
    (4, 42),
    (8, 42),
    (10, 40),
    (12, 39),
    (14, 37),
    (16, 35),
    (20, 28),
    (24, 28),
    (28, 28),
)
