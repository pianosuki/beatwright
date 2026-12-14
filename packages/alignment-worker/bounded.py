"""CTC path search with a configurable penalty within lines."""

import numpy as np
from records import FRAME_MS, ONSET_OFFSET_MS, AlignmentError, Vocab


def align(
    logits: np.ndarray,
    words: list[str | list[str]],
    vocab: Vocab,
    *,
    lines: list[int],
    decay: float = 0.0,
) -> list[tuple[int, int]]:
    """Return the first and exclusive last acoustic time for each word."""
    # Blank, label, blank, ... . Skipping a blank between equal labels is invalid.
    labels = [0]
    spans = []
    for i, word in enumerate(words):
        if i:
            labels.extend([vocab["|"], 0])
        start = len(labels)
        for sound in word:
            labels.extend([vocab[sound], 0])
        spans.append((start, len(labels) - 2))
    ids = np.array(labels)
    penalty = np.full(len(ids), decay, dtype=np.float32)
    penalty[0] = penalty[-1] = 0
    for index, (_, end) in enumerate(spans[:-1]):
        if lines[index] != lines[index + 1]:
            penalty[end + 1 : spans[index + 1][0]] = 0
    scores = np.full(len(ids), -np.inf, dtype=np.float32)
    scores[0] = 0
    history = np.empty((len(logits), len(scores)), np.uint8)
    jumps = np.zeros(len(scores), bool)
    jumps[2:] = (ids[2:] != 0) & (ids[2:] != ids[:-2])
    for i, row in enumerate(logits):
        advance = np.empty_like(scores)
        advance[0] = -np.inf
        advance[1:] = scores[:-1]
        skip = np.empty_like(scores)
        skip[2:] = scores[:-2]
        skip[~jumps] = -np.inf
        step = np.maximum(advance, skip)
        history[i] = (step > scores) * (1 + (skip > advance).astype("uint8"))
        scores = np.maximum(step, scores) + row[ids] - penalty
    state = len(scores) - 2 + int(scores[-1] > scores[-2])
    if not np.isfinite(scores[state]):
        raise AlignmentError("The audio range is too short for the supplied lyrics")
    path = np.empty(len(logits), int)
    for i in reversed(range(len(logits))):
        path[i] = state
        state -= int(history[i, state])
    assert state == 0
    starts = path.searchsorted(np.arange(len(scores)))
    ends = path.searchsorted(np.arange(len(scores)), side="right")
    return [
        (int(starts[a]) * FRAME_MS + ONSET_OFFSET_MS, int(ends[b]) * FRAME_MS + ONSET_OFFSET_MS)
        for a, b in spans
    ]
