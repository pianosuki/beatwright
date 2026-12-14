"""Reestimate a passage within the original absolute time bounds."""

import unicodedata
from pathlib import Path

import numpy as np
from acoustic_models import load_logits, load_vocab
from audio import vocal_slice
from japanese import pronounce
from latin import normalize
from proposal import proposal
from records import (
    FRAME_MS,
    MAX_AUDIO_MS,
    MAX_TEXT,
    ONSET_OFFSET_MS,
    AlignmentError,
    Cue,
    Part,
    Proposal,
    Vocab,
)
from releases import apply_vocal_releases
from search import check_pronunciation, japanese_cues, latin_cues

MAX_RANGE_MS = 60_000
MAX_LINES = 100
MAX_SEARCH_CELLS = 3_000_000


def validate_lines(lines: object, start_ms: int, end_ms: int) -> list[list[str]]:
    """Validate the passage limits and retain the host's explicit cue boundaries."""
    if not 0 <= start_ms < end_ms <= MAX_AUDIO_MS:
        raise AlignmentError("Choose increasing range bounds within the first eight minutes")
    if end_ms - start_ms > MAX_RANGE_MS:
        raise AlignmentError("Choose a passage no longer than 60 seconds")
    if not isinstance(lines, list) or not 0 < len(lines) <= MAX_LINES:
        raise AlignmentError("Supply 1 to 100 sung lines")
    if any(not isinstance(line, str) for line in lines):
        raise AlignmentError("Supply each sung line as a string")
    if sum(map(len, lines)) > MAX_TEXT:
        raise AlignmentError("Use text of at most 5000 characters")
    words = []
    for number, line in enumerate(lines, 1):
        row = line.split()
        if not row or line.splitlines() != [line]:
            raise AlignmentError(f"Line {number} must be a single nonempty sung line")
        if any(c != "\t" and unicodedata.category(c) in {"Cc", "Cs"} for c in line):
            raise AlignmentError(f"Remove invalid characters from line {number}")
        words.append(row)
    return words


def frame_slice(start_ms: int, end_ms: int, frames: int) -> slice:
    """Select frames whose nominal onset is within the half-open interval."""
    if end_ms > frames * FRAME_MS:
        raise AlignmentError("Choose an end within the cached audio")
    first = (start_ms - ONSET_OFFSET_MS + FRAME_MS - 1) // FRAME_MS
    stop = (end_ms - ONSET_OFFSET_MS + FRAME_MS - 1) // FRAME_MS
    if first >= stop:
        raise AlignmentError("The range contains no acoustic frames. Choose a longer interval.")
    return slice(first, stop)


def _pronunciations(rows: list[list[str]], vocab: Vocab, japanese: bool) -> list[Part]:
    parts: list[Part] = []
    for i, row in enumerate(rows):
        for word in row:
            sounds = pronounce(word, vocab, i) if japanese else normalize(word)
            if not japanese:
                check_pronunciation(sounds, vocab, i)
            parts.append((i, word, sounds))
    return parts


def _finish(
    cues: list[Cue],
    origin: int,
    start_ms: int,
    end_ms: int,
) -> None:
    previous_end = start_ms
    for index, cue in enumerate(cues):
        onset = origin + cue["onset_ms"]
        limit = origin + cues[index + 1]["onset_ms"] if index + 1 < len(cues) else end_ms
        # The acoustic path must fit. Only the release tail can end at a boundary.
        last = origin + cue["last_sound_ms"]
        release = min(origin + cue["release_ms"], limit, end_ms)
        if not previous_end <= onset <= last < release <= end_ms:
            raise AlignmentError(
                "Cues overlap or fall outside the range. Check the lyrics and bounds."
            )
        cue["onset_ms"] = onset
        cue["release_ms"] = release
        if "estimates" in cue:
            cue["estimates"] = [origin + estimate for estimate in cue["estimates"]]
        previous_end = release


def realign(
    model_root: Path,
    cache: Path,
    language: str,
    digest: str,
    rows: list[list[str]],
    start_ms: int,
    end_ms: int,
) -> Proposal:
    """Return a raw proposal using the supplied precomputed features."""
    japanese = language == "ja"
    vocab = load_vocab(model_root, japanese)
    logits = load_logits(cache / ("rom.npy" if japanese else "bert8.npy"), len(vocab))
    section = frame_slice(start_ms, end_ms, len(logits))
    origin = section.start * FRAME_MS
    window = logits[section]
    if not np.isfinite(window).all():
        raise AlignmentError(
            "Regenerate the acoustic features. The range has nonfinite cached logits."
        )
    parts = _pronunciations(rows, vocab, japanese)
    if japanese:
        mix = load_logits(cache / "mix.npy", len(vocab))
        if mix.shape != logits.shape or not np.isfinite(mix[section]).all():
            raise AlignmentError(
                "Regenerate the acoustic features. The cached mix logits are inconsistent."
            )
        wave = vocal_slice(cache / "voice.wav", origin, end_ms, len(logits))
        cues = japanese_cues(window, mix[section], parts, vocab, max_cells=MAX_SEARCH_CELLS)
        apply_vocal_releases(cues, wave)
    else:
        cues = latin_cues(window, parts, vocab, max_cells=MAX_SEARCH_CELLS)
        for cue in cues:
            cue["release_ms"] = max(cue["last_sound_ms"] + FRAME_MS, cue["release_ms"])
    _finish(cues, origin, start_ms, end_ms)
    return proposal(cues, len(rows), language, digest)
