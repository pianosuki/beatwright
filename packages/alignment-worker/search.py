"""Shared acoustic searches for whole songs and bounded passages."""

import statistics
from collections.abc import Sequence

import numpy as np
from bounded import align
from chain import acoustic, chain
from records import FRAME_MS, ONSET_OFFSET_MS, AlignmentError, Cue, Part, Vocab


def layout(
    parts: list[Part], vocab: Vocab, frames: int, minstep: int, max_cells: int | None
) -> tuple[list[int], np.ndarray, np.ndarray]:
    """Build the label sequence and identify line starts for the search."""
    if not parts:
        raise AlignmentError("Supply at least one sung cue")
    labels = [vocab[sound] for _, _, sounds in parts for sound in sounds]
    if (len(labels) - 1) * minstep >= frames:
        raise AlignmentError("The audio range is too short for the supplied lyrics")
    if max_cells is not None and len(labels) * frames > max_cells:
        raise AlignmentError("Use a shorter range or fewer lines to limit the alignment search")
    positions = np.cumsum([0] + [len(sounds) for _, _, sounds in parts[:-1]])
    starts = np.zeros(len(labels), dtype=bool)
    starts[
        positions[[i for i, part in enumerate(parts) if not i or part[0] != parts[i - 1][0]]]
    ] = True
    return labels, positions, starts


def latin_cues(
    logits: np.ndarray, parts: list[Part], vocab: Vocab, *, max_cells: int | None = None
) -> list[Cue]:
    """Take the median timing of two CTC searches and a letter peak search."""
    labels, positions, starts = layout(parts, vocab, len(logits), 1, max_cells)
    letters = logits[:, labels].T
    scores = letters - np.maximum(logits[:, 0], logits[:, vocab["|"]])
    scores -= 0.5 * (logits.max(axis=1) - letters)
    peaks = chain(scores, starts, 0.1, cap=28)
    words = [sounds for _, _, sounds in parts]
    rows = [row for row, _, _ in parts]
    raw = align(logits, words, vocab, lines=rows)
    compact = align(logits, words, vocab, lines=rows, decay=0.04)
    cues: list[Cue] = []
    for (line, word, sounds), pos, first, second in zip(
        parts, positions, raw, compact, strict=True
    ):
        estimates = [
            first[0],
            second[0],
            int(peaks[pos]) * FRAME_MS + ONSET_OFFSET_MS,
        ]
        onset = statistics.median(estimates)
        acoustic_end = statistics.median(
            [
                first[1],
                second[1],
                int(peaks[pos + len(sounds) - 1]) * FRAME_MS + ONSET_OFFSET_MS + FRAME_MS,
            ]
        )
        cues.append(
            {
                "line": line,
                "text": word,
                "onset_ms": onset,
                "last_sound_ms": acoustic_end - FRAME_MS,
                "release_ms": min(max(onset + 100, acoustic_end + 180), onset + 1500),
                "spread_ms": max(estimates) - min(estimates),
                "estimates": estimates,
            }
        )
    return cues


def japanese_cues(
    voice: np.ndarray,
    mix: np.ndarray,
    parts: list[Part],
    vocab: Vocab,
    *,
    max_cells: int | None = None,
) -> list[Cue]:
    """Align the vocal and mix scores, and estimate disagreement from alternate paths."""
    labels, positions, starts = layout(parts, vocab, len(voice), 3, max_cells)
    vocal_scores = acoustic(voice, labels)
    mix_scores = acoustic(mix, labels)
    scores = 0.7 * vocal_scores + 0.3 * mix_scores
    path = chain(scores, starts, 0.06, minstep=3)
    probes = [
        chain(table, starts, decay, minstep=step)
        for table, decay, step in [
            (vocal_scores, 0.06, 3),
            (mix_scores, 0.06, 3),
            (scores, 0.18, 2),
            (scores, 0.02, 5),
        ]
        # Bounded passages can omit a probe that cannot fit the available frames.
        if max_cells is None or (len(labels) - 1) * step < len(voice)
    ]
    drift = np.max(abs(path - np.array(probes)), axis=0) * FRAME_MS
    times = path * FRAME_MS + ONSET_OFFSET_MS
    cues: list[Cue] = []
    for i, ((line, word, sounds), pos) in enumerate(zip(parts, positions, strict=True)):
        last = int(times[pos + len(sounds) - 1])
        end = min(last + 420, int(times[positions[i + 1]])) if i + 1 < len(parts) else last + 420
        cues.append(
            {
                "line": line,
                "text": word,
                "onset_ms": int(times[pos]),
                "last_sound_ms": last,
                "release_ms": end,
                "spread_ms": int(drift[pos]),
            }
        )
    return cues


def check_pronunciation(sounds: Sequence[str], vocab: Vocab, line: int) -> None:
    """Reject unsupported cues without exposing their text in diagnostics."""
    if not sounds or any(sound not in vocab for sound in sounds):
        raise AlignmentError(f"Unsupported sung cue on line {line + 1}. Check its spelling.")
