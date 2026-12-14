"""Whole-song predictions for English and Brazilian Portuguese."""

import re
import unicodedata
from itertools import pairwise

import numpy as np
from chorus import repeat
from records import AlignmentError, Cue, Part, Vocab
from releases import releases
from reprise import detect
from search import check_pronunciation, latin_cues

HEADER = re.compile(r"\[.*\]")


def normalize(word: str) -> str:
    """Retain letters and internal apostrophes while preserving accents."""
    text = unicodedata.normalize("NFC", word.lower().replace("\u2019", "'"))
    return "".join(char for char in text if char.isalpha() or char == "'").strip("'")


def _predict(rows: list[str], logits: np.ndarray, vocab: Vocab) -> list[Cue]:
    parts: list[Part] = []
    for i, line in enumerate(rows):
        for word in line.split():
            letters = normalize(word)
            if letters:
                check_pronunciation(letters, vocab, i)
                parts.append((i, word, letters))
    if len({i for i, _, _ in parts}) != len(rows):
        raise AlignmentError("Each lyric line must have sung text. Remove punctuation-only lines.")
    cues = latin_cues(logits, parts, vocab)
    suggestions, suspect = repeat(cues)
    for i, (cue, onset) in enumerate(zip(cues, suggestions, strict=True)):
        cue["repeat_disagreement"] = i in suspect
        cue["release_ms"] += int(onset) - cue["onset_ms"]
        cue["onset_ms"] = int(onset)
    for cue, following in pairwise(cues):
        if cue["onset_ms"] >= following["onset_ms"]:
            raise AlignmentError(
                "Predicted cues overlap. Check that the lyrics follow the recording."
            )
        cue["release_ms"] = min(cue["release_ms"], following["onset_ms"])
    return cues


def predict(text: str, logits: np.ndarray, vocab: Vocab, recover: bool) -> tuple[list[Cue], int]:
    """Align the written lines and optionally insert acoustically confirmed repeats."""
    lines = [
        line for row in text.splitlines() if (line := row.strip()) and not HEADER.fullmatch(line)
    ]
    cues = _predict(lines, logits, vocab)
    match = detect(cues, logits, vocab) if recover else None
    if match:
        before, first, count = match["before"], match["first"], match["count"]
        candidate = lines[:before] + lines[first : first + count] + lines[before:]
        trial = _predict(candidate, logits, vocab)
        onsets = [
            cue["onset_ms"]
            for i, cue in enumerate(trial)
            if not i or trial[i - 1]["line"] != cue["line"]
        ]
        if all(
            abs(onsets[before + i] - onsets[first + i] - match["delay_ms"]) <= 350
            for i in range(count)
        ) and sum(cue["spread_ms"] >= 1500 for cue in trial) < sum(
            cue["spread_ms"] >= 1500 for cue in cues
        ):
            lines, cues = candidate, trial
            for cue in cues:
                if before <= cue["line"] < before + count:
                    cue["inferred_repeat"] = True
    return cues, len(lines)


def extend_sustains(cues: list[Cue], wave: np.ndarray) -> None:
    """Extend only endings with more than 250 ms of additional vocal evidence."""
    starts = [cue["onset_ms"] for cue in cues]
    final = [max(cue["onset_ms"], cue["release_ms"] - 180) for cue in cues]
    for cue, ending in zip(cues, releases(wave, starts, final, drop=9), strict=True):
        if ending - cue["release_ms"] > 250:
            cue["release_ms"] = ending
