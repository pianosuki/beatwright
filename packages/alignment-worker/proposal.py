"""Select review points without changing a single predicted time."""

from collections.abc import Iterator, Sequence
from itertools import groupby

import numpy as np
from records import AlignmentError, Cue, Proposal, ProposalCue


def rhythm_flags(times: Sequence[int] | np.ndarray) -> Iterator[int]:
    """Yield the indices of words that depart from the local pulse."""
    if len(times) < 13:
        return
    # Fit the pulse without the word we are checking. Use at most twelve
    # neighbors on each side and don't bridge a long instrumental passage.
    onsets = np.asarray(times, dtype=np.int64)
    periods = np.arange(160, 601)
    phase = np.exp(np.outer(onsets - onsets[0], 2j * np.pi / periods))
    for i, t in enumerate(onsets):
        left = max(i - 12, onsets.searchsorted(t - 12_000))
        right = min(i + 13, onsets.searchsorted(t + 12_000))
        count = right - left - 1
        if count < 12:
            continue
        local = (phase[left:right].sum(0) - phase[i]) / count
        j = np.argmax(abs(local))
        strength = abs(local[j])
        residual = abs(np.angle(local[j] * phase[i, j].conj())) * periods[j] / (2 * np.pi)
        if strength >= 0.5 and residual * strength >= 50:
            yield i


def _dissent(cue: Cue) -> tuple[int, int, int] | None:
    # Collapse only sustained disagreement from the same outlier path.
    votes = cue.get("estimates", [])
    if len(votes) != 3 or cue["spread_ms"] < 150:
        return None
    ranked = sorted(range(3), key=votes.__getitem__)
    low, mid, high = ranked
    if votes[mid] - votes[low] <= 40:
        return cue["line"], high, 1
    if votes[high] - votes[mid] <= 40:
        return cue["line"], low, -1
    return None


def structure_checks(cues: list[Cue]) -> list[int]:
    """Return the first cue of lines where the lyric order deserves a listen."""
    first = set()
    previous: list[int] = []
    for _, group in groupby(range(len(cues)), lambda i: cues[i]["line"]):
        current = list(group)
        if sum(cues[i]["spread_ms"] >= 1500 for i in current) >= 2:
            first.add(current[0])
        if (
            len(current) >= 4
            and len(previous) == len(current)
            and [cues[i]["text"].casefold() for i in previous]
            == [cues[i]["text"].casefold() for i in current]
        ):
            a, b = [
                cues[row[-1]]["onset_ms"] - cues[row[0]]["onset_ms"] for row in (previous, current)
            ]
            if max(a, b) > 1.5 * min(a, b) and abs(a - b) > 750:
                first.add(previous[0])
        previous = current
    return sorted(first)


def reasons(cues: list[Cue], language: str) -> list[list[str]]:
    """Choose review flags from the acoustic and structural evidence."""
    flags: list[list[str]] = [[] for _ in cues]
    for i, cue in enumerate(cues):
        if cue["spread_ms"] >= (100 if language == "ja" else 150):
            flags[i].append("timing_disagreement")
        if cue.get("repeat_disagreement"):
            flags[i].append("repeat_variation")
    for key, indices in groupby(range(len(cues)), lambda i: _dissent(cues[i])):
        group = list(indices)
        if key and len(group) >= 3:
            for i in group:
                flags[i].remove("timing_disagreement")
            flags[group[0]].append("phrase_disagreement")
    if language != "ja":
        for i in rhythm_flags([cue["onset_ms"] for cue in cues]):
            flags[i].append("rhythm_deviation")
    for i, cue in enumerate(cues):
        if cue.get("inferred_repeat") and (i == 0 or cues[i - 1]["line"] != cue["line"]):
            flags[i].append("inferred_repeat")
    for i in structure_checks(cues):
        flags[i].append("check_lyrics")
    return flags


def proposal(cues: list[Cue], rows: int, language: str, digest: str) -> Proposal:
    """Build the raw proposal and preserve each cue's original spelling."""
    phrases: list[list[ProposalCue]] = [[] for _ in range(rows)]
    for cue, flags in zip(cues, reasons(cues, language), strict=True):
        phrases[cue["line"]].append(
            {
                "text": cue["text"],
                "onset_ms": cue["onset_ms"],
                "release_ms": cue["release_ms"],
                "flags": flags,
            }
        )
    if not phrases or any(not row for row in phrases):
        raise AlignmentError("Each lyric line must have sung text. Remove punctuation-only lines.")
    return {
        "schema_version": 1,
        "alignment": {"language": language, "audio_sha256": digest},
        "phrases": phrases,
    }
