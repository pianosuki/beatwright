"""Estimate how long the last sound lasts using the separated vocal."""

import numpy as np
from records import FRAME_MS, FRAME_SAMPLES, SAMPLES_PER_MS, AlignmentError, Cue


def releases(
    wave: np.ndarray, starts: list[int], final_sounds: list[int], drop: float = 12
) -> list[int]:
    """Track vocal energy after the final acoustic label until the next onset."""
    n = len(wave) // FRAME_SAMPLES
    if n < 3:
        raise AlignmentError("Choose a longer interval for vocal energy analysis")
    energy = (wave[: n * FRAME_SAMPLES].reshape(n, FRAME_SAMPLES) ** 2).mean(1)
    level = 10 * np.log10(1e-12 + np.convolve(energy, [0.25, 0.5, 0.25], mode="same"))
    floor = np.percentile(level, 80) - 28
    result = []
    for last, limit in zip(final_sounds, [*starts[1:], len(wave) // SAMPLES_PER_MS], strict=True):
        if last >= limit:
            raise AlignmentError(
                "A sung cue extends beyond the available audio or next cue. Check the text and bounds."
            )
        begin = last // FRAME_MS
        # Let a sustained vowel decay gradually. Ignore brief dips and breaths
        # shorter than three 20 ms frames.
        section = level[begin : min(begin + 300, (limit + FRAME_MS - 1) // FRAME_MS)]
        decay = np.arange(len(section)) * 0.02
        peak = np.maximum.accumulate(section + decay) - decay
        quiet = (section < peak - drop) | (section < floor)
        quiet[:6] = False
        stops = np.flatnonzero(quiet[:-2] & quiet[1:-1] & quiet[2:])
        k = int(stops[0]) if len(stops) else len(section)
        result.append(max(last + 1, min((begin + k) * FRAME_MS, limit)))
    return result


def apply_vocal_releases(cues: list[Cue], wave: np.ndarray) -> None:
    """Set each cue's release from vocal activity."""
    starts = [cue["onset_ms"] for cue in cues]
    final = [cue["last_sound_ms"] for cue in cues]
    for cue, ending in zip(cues, releases(wave, starts, final), strict=True):
        cue["release_ms"] = ending
