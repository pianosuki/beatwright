"""Synthesize eight seconds of 128 BPM percussion for the bundled demo loop."""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "src" / "beatwright" / "demo" / "loop.wav"
RATE = 44_100
BPM = 128
SECONDS = 8
BEAT = 60 / BPM


def envelope(position: float, length: float, attack: float = 0.004) -> float:
    """Return a short attack and exponential decay."""
    if position < 0 or position > length:
        return 0.0
    rise = min(1.0, position / attack) if attack else 1.0
    return rise * math.exp(-6.0 * position / length)


def main() -> None:
    """Write a mono 16-bit loop with a kick on each beat and a hat offbeat."""
    frames = bytearray()
    for index in range(RATE * SECONDS):
        time = index / RATE
        beat = time % BEAT
        phase = time % (BEAT / 2)
        kick = (
            0.7
            * envelope(beat, 0.28)
            * math.sin(2 * math.pi * (48 + 60 * math.exp(-30 * beat)) * beat)
        )
        hat = 0.18 * envelope(phase, 0.06, attack=0.001) * math.sin(2 * math.pi * 6_400 * phase)
        sample = max(-1.0, min(1.0, kick + hat))
        frames += struct.pack("<h", int(sample * 32_000))
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(OUTPUT), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(RATE)
        stream.writeframes(frames)
    print(OUTPUT)


if __name__ == "__main__":
    main()
