"""Monotonic search over per-label acoustic scores."""

import numpy as np
from records import AlignmentError


def chain(
    scores: np.ndarray, starts: np.ndarray, decay: float = 0.1, cap: float = 24.0, minstep: int = 1
) -> np.ndarray:
    """Find the highest-scoring path given the spacing and gap penalties."""
    # Each sound gets one distinct frame. Within a phrase a long gap is unlikely.
    n, k = scores.shape
    ptr = np.empty((n, k), np.int32)
    ix = np.arange(k, dtype=np.int32)
    prev = scores[0].copy()

    def running(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        best = np.maximum.accumulate(x)
        return best, np.maximum.accumulate(np.where(x >= best, ix, 0))

    bias = np.arange(k) * decay
    for i in range(1, n):
        top, arg = running(prev)
        if not starts[i]:
            close, carg = running(prev + bias)
            old = close - bias < top - cap
            top = np.where(old, top - cap, close - bias)
            arg = np.where(old, arg, carg)
        prev = np.full(k, -np.inf)
        prev[minstep:] = top[:-minstep] + scores[i, minstep:]
        ptr[i, minstep:] = arg[:-minstep]
    end = np.argmax(prev)
    if not np.isfinite(prev[end]):
        raise AlignmentError("The audio range is too short for the supplied lyrics")
    path = np.empty(n, int)
    for i in range(n - 1, -1, -1):
        path[i] = end
        if i:
            end = ptr[i, end]
    return path


def acoustic(z: np.ndarray, labels: list[int]) -> np.ndarray:
    """Score Japanese labels relative to the top logit and the blank."""
    return z[:, labels].T - z.max(axis=1) + np.minimum(1, z[:, labels].T - z[:, 0])
