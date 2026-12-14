"""Compare timing between performances of the same lyric line."""

from collections import defaultdict

import numpy as np
from records import Cue


def repeat(cues: list[Cue]) -> tuple[np.ndarray, set[int]]:
    """Suggest consensus timings for outliers and identify other variations."""
    byline: dict[int, list[int]] = defaultdict(list)
    for i, c in enumerate(cues):
        byline[c["line"]].append(i)
    groups: dict[tuple[str, ...], list[list[int]]] = defaultdict(list)
    for ix in byline.values():
        groups[tuple(cues[j]["text"].lower() for j in ix)].append(ix)
    pred = np.array([c["onset_ms"] for c in cues])
    proposed = pred.copy()
    suspect = set()
    for seq, group in groups.items():
        if len(seq) < 4 or len(group) < 2:
            continue
        a = pred[group]
        rel = a - np.median(a, axis=1, keepdims=True)
        med = np.median(rel, axis=0)
        delta = a - (med + np.median(a - med, axis=1, keepdims=True))
        if np.median(np.abs(delta)) > 55:
            continue
        for line, idx in enumerate(group):
            for j, word in enumerate(idx):
                row = np.delete(delta[:, j], line)
                if abs(delta[line, j]) >= 80:
                    suspect.add(word)
                if (
                    len(group) >= 3
                    and abs(delta[line, j]) >= 180
                    and np.median(abs(row)) <= 50
                    and np.median(abs(delta[line])) < 55
                ):
                    proposed[word] = round(pred[word] - delta[line, j])
    if not all(np.diff(proposed) > 0):
        return pred, suspect
    return proposed, suspect
