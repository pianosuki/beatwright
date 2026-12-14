"""Synthesize a stereo felt piano and low bowed pedal with no recorded samples."""

from __future__ import annotations

import math
import sys
import wave
from array import array
from bisect import bisect_right
from functools import lru_cache
from pathlib import Path

from PIL import Image
from template.scenes.score import BAR_BEATS, BEATS, BPM, MELODY, PEDAL, ROOTS

RATE = 44100
BEAT = RATE * 60 / BPM
LENGTH = round(BEATS * BEAT)
# Use the full arrangement's mix peak to match its opening PCM without
# synthesizing the rest. Keep that gain across edits unless the excerpt peaks higher.
REFERENCE_PEAK = 4.467483763433579


def _room(dry: list[float], other: list[float], offset: int) -> list[float]:
    """Decorrelate early reflections and diffuse them into short, damped tails."""
    wet = [0.0] * len(dry)
    for delay in (1367, 1867, 2339, 3011):
        echo = [0.0] * (delay + offset)
        j = 0
        low = 0.0
        for i, x in enumerate(dry):
            low += 0.38 * (echo[j] - low)
            wet[i] += 0.106 * low
            echo[j] = 0.67 * x + 0.33 * other[i] + low * 0.67
            j += 1
            if j == len(echo):
                j = 0
    return [x + y for x, y in zip(dry, wet, strict=True)]


@lru_cache(maxsize=64)
def _key(note: int, limit: int) -> array[float]:
    """Two strings per key. The stiff upper partials die away before the fundamental."""
    hz = 440 * 2 ** ((note - 69) / 12)
    dt = 1 / RATE
    result = array("f")
    stiffness = 0.000125 * (hz / 400) ** 0.8
    for k, amp in enumerate((1.0, 0.49, 0.238, 0.178, 0.099, 0.063, 0.026, 0.021, 0.014), 1):
        frequency = hz * k * math.sqrt(1 + stiffness * (k * k - 1))
        # A damped sine obeys a two-sample recurrence.
        loss = (0.72 + (hz / 425) ** 0.88) * (1 + 0.25 * (k - 1) ** 1.55)
        fall = math.exp(-dt * loss)
        phase = 0.22 * k * k
        n = min(limit, round(RATE * math.log(1000 * amp) / loss))
        if not result:
            result = array("f", [0.0]) * n
        for ratio, energy in ((0.99946, 0.47), (1.00041, 0.53)):
            angle = math.tau * frequency * dt * ratio
            alpha = 2 * fall * math.cos(angle)
            beta = fall * fall
            previous = energy * amp * math.sin(phase - angle) / fall
            value = energy * amp * math.sin(phase)
            for j in range(n):
                result[j] += value
                previous, value = value, alpha * value - beta * previous
    return result


def synthesize(path: Path, *, opening_bar: bool = False) -> None:
    """Write the stereo score or its opening bar as 44.1 kHz PCM."""
    length = round(BAR_BEATS * BEAT) if opening_bar else LENGTH
    key_limit = min(length, round(3.8 * RATE))
    left = [0.0] * length
    right = [0.0] * length
    for beat, note, strength in MELODY:
        first = round(float(beat) * BEAT)
        if first >= length:
            break
        wavelet = _key(note, key_limit)
        lift = round(PEDAL[bisect_right(PEDAL, beat)] * BEAT)
        hold = max(round(0.38 * RATE), lift - first)
        release = round(0.30 * RATE)
        pan = min(0.46, max(-0.46, (note - 63) * 0.019))
        level = strength * (1 + 0.004 * (note - 62))
        for j in range(min(len(wavelet), length - first, hold + release)):
            env = j / 270 if j < 270 else (hold + release - j) / release if j > hold else 1.0
            sample = level * env * wavelet[j]
            left[first + j] += sample * (1 - pan)
            right[first + j] += sample * (1 + pan)

    for i, (onset, note) in enumerate(ROOTS):
        first = round(onset * BEAT)
        if first >= length:
            break
        last = round((ROOTS[i + 1][0] if i + 1 < len(ROOTS) else BEATS) * BEAT)
        hz = 440 * 2 ** ((note - 69) / 12)
        for j in range(first, min(length, last + RATE // 2)):
            t = (j - first) / RATE
            phi = math.tau * hz * t
            env = min(1, t * 2.2, 1 + (last - j) * 2 / RATE)
            pedal = (
                0.178
                * env
                * (math.sin(phi) + 0.51 * math.sin(2 * phi + 0.4) + 0.16 * math.sin(3 * phi + 0.8))
            )
            left[j] += pedal
            right[j] += pedal
    a = _room(left, right, 0)
    b = _room(right, left, 112)
    peak = max(max(map(abs, a)), max(map(abs, b)))
    scale = 26500 / (max(REFERENCE_PEAK, peak) if opening_bar else peak)
    stereo = array("h")
    for i, (x, y) in enumerate(zip(a, b, strict=True)):
        fade = min(1.0, (LENGTH - i - 1) / (0.78 * RATE))
        gain = scale * fade * fade * (3 - 2 * fade)
        stereo.extend((round(gain * x), round(gain * y)))
    if sys.byteorder != "little":
        stereo.byteswap()
    with wave.open(str(path), "wb") as output:
        output.setparams((2, 2, RATE, length, "NONE", "not compressed"))
        output.writeframes(stereo.tobytes())


def prepare_media(directory: Path) -> None:
    """Write the synthesized music and white sprite pixel inside a new project."""
    directory.mkdir(parents=True, exist_ok=True)
    synthesize(directory / "score.wav")
    Image.new("RGBA", (1, 1), "white").save(directory / "pixel.png")


if __name__ == "__main__":
    prepare_media(Path("build/score-sync-media"))
