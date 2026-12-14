"""Japanese lyric tokenization, pronunciation and whole-song timing."""

from __future__ import annotations

import re
import unicodedata as u
from contextlib import suppress
from functools import cache
from typing import TYPE_CHECKING

import numpy as np
from records import SAMPLE_RATE, AlignmentError, Cue, Part, Vocab
from releases import apply_vocal_releases
from search import check_pronunciation, japanese_cues

if TYPE_CHECKING:
    from sudachipy import Tokenizer


@cache
def _tokenizer() -> Tokenizer:
    try:
        from sudachipy import dictionary

        return dictionary.Dictionary(dict="small").tokenizer()
    except (ImportError, OSError, RuntimeError) as error:
        raise AlignmentError("Install SudachiPy and its small Japanese dictionary") from error


_SYLLABLES = {}
for chars, phones in [
    ("アイウエオ", "a i u e o"),
    ("カキクケコ", "ka ki ku ke ko"),
    ("サシスセソ", "sa shi su se so"),
    ("タチツテト", "ta chi tsu te to"),
    ("ナニヌネノ", "na ni nu ne no"),
    ("ハヒフヘホ", "ha hi fu he ho"),
    ("マミムメモ", "ma mi mu me mo"),
    ("ラリルレロ", "ra ri ru re ro"),
    ("ワヲンッ", "wa o N cl"),
    ("ガギグゲゴ", "ga gi gu ge go"),
    ("ザジズゼゾ", "za ji zu ze zo"),
    ("ダヂヅデド", "da ji zu de do"),
    ("バビブベボ", "ba bi bu be bo"),
    ("パピプペポ", "pa pi pu pe po"),
    ("ヤユヨ", "ya yu yo"),
]:
    _SYLLABLES.update(zip(chars, phones.split(), strict=True))
for prefix, stem in zip(
    "キシチニヒミリギジビピ",
    ["ky", "sh", "ch", "ny", "hy", "my", "ry", "gy", "j", "by", "py"],
    strict=True,
):
    for small, vowel in zip("ャュョ", "auo", strict=True):
        _SYLLABLES[prefix + small] = stem + vowel


def _kana(s: str) -> str:
    s = u.normalize("NFKC", s)
    return "".join(
        "ワ"
        if x.surface() == "は" and x.part_of_speech()[0] == "助詞"
        else "エ"
        if x.surface() == "へ" and x.part_of_speech()[0] == "助詞"
        else x.reading_form()
        for x in _tokenizer().tokenize(s)
        if x.surface().strip() and u.category(x.surface()[0])[0] not in "PS"
    )


def _phones(k: str) -> list[str]:
    ids = []
    while k:
        if k[:2] in _SYLLABLES and len(k) > 1:
            ids.append(_SYLLABLES[k[:2]])
            k = k[2:]
        else:
            ids.append(ids[-1][-1] if k[0] == "ー" else _SYLLABLES[k[0]])
            k = k[1:]
    return ids


def pronounce(word: str, vocab: Vocab, line: int, *, skip_empty: bool = False) -> list[str]:
    """Convert a written cue to the acoustic model's syllables."""
    kana = _kana(word)
    if skip_empty and not kana:
        return []
    sounds: list[str] = []
    with suppress(IndexError, KeyError):
        sounds = _phones(kana)
    check_pronunciation(sounds, vocab, line)
    return sounds


HEADER = re.compile(
    r"(?i)(?:intro|verse|pre[ -]?chorus|chorus|bridge|outro|interlude|refrain|hook|solo)(?:\s+\d+)?(?:\s+loop)?"
)


def _tokens(line: str, number: int) -> list[str]:
    words: list[str] = []
    last = ""
    gap = True
    for token in _tokenizer().tokenize(line):
        word = token.surface()
        pos = token.part_of_speech()[0]
        if not word:
            continue
        if not word.strip():
            gap = True
            continue
        if pos in ("補助記号", "記号"):
            if not words:
                raise AlignmentError(f"Check leading punctuation on lyric line {number}")
            words[-1] += word
            gap = True
            continue
        if not gap and (
            (pos == "助動詞" and last in {"動詞", "助動詞", "形容詞"})
            or (word in ("て", "で", "ば") and last in ("動詞", "形容詞"))
        ):
            words[-1] += word
        else:
            words.append(word)
        gap = False
        last = pos
    if "".join(words) != "".join(line.split()):
        raise AlignmentError(f"Check word boundaries on lyric line {number}")
    return words


def _occurrences(
    wave: np.ndarray, start: float, end: float, left: float, right: float
) -> list[tuple[float, float]]:
    first, stop = round(start * SAMPLE_RATE), round(end * SAMPLE_RATE)
    lower = max(0, round(left * SAMPLE_RATE))
    upper = min(len(wave), round(right * SAMPLE_RATE))
    length = stop - first
    if length < SAMPLE_RATE or upper - lower < length or lower > first:
        return []
    excerpt = wave[first:stop]
    query_length = len(excerpt)
    area = wave[lower:upper]
    size = 1 << (len(area) + query_length - 2).bit_length()
    correlation = np.fft.irfft(np.fft.rfft(area, size) * np.conj(np.fft.rfft(excerpt, size)))[
        : len(area) - query_length + 1
    ]
    power = np.cumsum(np.r_[0.0, area.astype(float) ** 2])
    correlation = correlation / np.sqrt(
        (power[query_length:] - power[:-query_length]) * (excerpt @ excerpt) + 1e-10
    )
    peaks = []
    for _ in range(16):
        index = int(correlation.argmax())
        if correlation[index] < 0.30:
            break
        peaks.append(((lower + index) / SAMPLE_RATE, float(correlation[index])))
        correlation[max(0, index - length) : index + length] = 0
    return sorted(peaks)


def _expand_outro(cues: list[Cue], rows: int, wave: np.ndarray) -> int:
    tail = [cue for cue in cues if cue["line"] == rows - 1]
    start = tail[0]["onset_ms"] / 1000
    last = tail[-1]["last_sound_ms"] / 1000 + 0.18
    bound = max((cue["release_ms"] for cue in cues if cue["line"] < rows - 1), default=0)
    peaks = _occurrences(wave, start, last, bound / 1000, len(wave) / SAMPLE_RATE)
    if len(peaks) < 3:
        return rows
    gaps = np.diff([seconds for seconds, _ in peaks])
    period = np.median(gaps)
    if np.max(np.abs(gaps - period)) >= 0.04 * period:
        return rows
    del cues[-len(tail) :]
    for i, (seconds, _) in enumerate(peaks):
        offset = round(1000 * (seconds - start))
        for cue in tail:
            repeated = cue.copy()
            repeated["line"] += i
            repeated["inferred_repeat"] = i > 0
            repeated["onset_ms"] += offset
            repeated["release_ms"] += offset
            repeated["last_sound_ms"] += offset
            cues.append(repeated)
    return rows + len(peaks) - 1


def predict(
    text: str, voice: np.ndarray, mix: np.ndarray, wave: np.ndarray, vocab: Vocab
) -> tuple[list[Cue], int]:
    """Tokenize and align Japanese lyrics, expanding a marked repeated outro."""
    rows = 0
    header: tuple[int, str] | None = None
    parts: list[Part] = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        if HEADER.fullmatch(line.strip("[]")):
            header = rows, line
            continue
        line_parts = [
            (rows, word, sounds)
            for word in _tokens(line, number)
            if (sounds := pronounce(word, vocab, rows, skip_empty=True))
        ]
        if not line_parts:
            raise AlignmentError(f"Supply sung text on lyric line {number}")
        parts.extend(line_parts)
        rows += 1
    cues = japanese_cues(voice, mix, parts, vocab)
    if header and header[0] == rows - 1 and header[1].strip("[]").lower().endswith(" loop"):
        rows = _expand_outro(cues, rows, wave)
    apply_vocal_releases(cues, wave)
    return cues, rows
