"""Suggest omitted lines when a repeated passage has a matching written ending."""

from collections.abc import Iterator
from itertools import groupby, pairwise
from statistics import median
from typing import TypedDict

import numpy as np
from records import FRAME_MS, Cue, Vocab


class Reprise(TypedDict):
    """A missing run of lines and the matching performance's delay."""

    before: int
    first: int
    count: int
    delay_ms: int


def _signatures(p: np.ndarray, vocab: Vocab) -> np.ndarray:
    # Compare the shape of the strongest letter predictions. Remove common
    # loudness changes and pool 100 ms to tolerate small differences in attacks.
    ids = [vocab[k] for k in "abcdefghijklmnopqrstuvwxyz'" if k in vocab]
    x = np.clip(p[:, ids] - p[:, :1] + 5, 0, 5)
    padded = np.pad(x, ((2, 2), (0, 0)))
    x = sum(padded[t : t + len(x)] for t in range(5))
    x -= x.mean(axis=1, keepdims=True)
    return x / (1 + np.linalg.norm(x, axis=1, keepdims=True))


def _matches(rows: list[list[Cue]], x: np.ndarray) -> Iterator[tuple[int, int, float]]:
    for i, (line, following) in enumerate(pairwise(rows)):
        at = line[0]["onset_ms"] // FRAME_MS
        left = max(0, at - 4)
        right = min(
            line[-1]["release_ms"] // FRAME_MS + 6, following[0]["onset_ms"] // FRAME_MS, at + 250
        )
        if right - left < 48 or right + 50 >= len(x):
            continue
        excerpt = x[left:right:4]
        size = len(x) - 4 * len(excerpt) + 1
        similarities = sum(
            x[k : k + size] @ row
            for k, row in zip(range(0, len(excerpt) * 4, 4), excerpt, strict=True)
        ) / len(excerpt)
        similarities[: right + 70] = -1
        j = int(np.argmax(similarities))
        if similarities[j] > 0.30:
            yield i, (j - left) * FRAME_MS, float(similarities[j])


def detect(cues: list[Cue], features: np.ndarray, vocab: Vocab) -> Reprise | None:
    """Find a repeat supported by acoustics and a matching written ending."""
    rows = [list(group) for _, group in groupby(cues, lambda c: c["line"])]
    if not any(sum(c["spread_ms"] >= 1500 for c in row) >= 2 for row in rows):
        return None
    # A repeated melody alone is weak evidence. At least two following lines
    # must have identical words and already sit at the predicted second take.
    words = [tuple(c["text"].casefold() for c in row) for row in rows]
    times = [row[0]["onset_ms"] for row in rows]
    sequence = []
    for i, delay, strength in _matches(rows, _signatures(features, vocab)):
        if sequence and (sequence[-1][0] + 1 != i or abs(delay - sequence[0][1]) > 60):
            sequence.clear()
        sequence.append((i, delay, strength))
        if len(sequence) < 4 or median(x[2] for x in sequence) < 0.35:
            continue
        start = sequence[0][0]
        lag = round(median(x[1] for x in sequence))
        anchor = i - 1
        if times[anchor] - times[start] < 4500:
            continue
        for j in range(i + 1, len(rows) - 1):
            if words[anchor : i + 1] != words[j : j + 2]:
                continue
            if any(abs(times[j + k] - times[anchor + k] - lag) > 250 for k in range(2)):
                continue
            # Only propose an entire missing run. If the sheet already has
            # some of these lines near the destination, leave it for review.
            if any(row in words[j - (anchor - start) : j] for row in words[start:anchor]):
                continue
            return {
                "before": j,
                "first": start,
                "count": anchor - start,
                "delay_ms": lag,
            }
    return None
