"""Draft an entire lyric sheet from cached acoustics."""

from pathlib import Path

import japanese
import latin
import numpy as np
from acoustic_models import load_logits, load_vocab
from audio import vocal_slice
from proposal import proposal
from records import AlignmentError, Proposal


def predict(
    model_root: Path,
    cache: Path,
    language: str,
    digest: str,
    text: str,
    duration_ms: int,
    *,
    sustains: bool,
    recover: bool,
) -> Proposal:
    """Return whole-song timings and flags in the raw proposal format."""
    ja = language == "ja"
    vocab = load_vocab(model_root, ja)
    logits = load_logits(cache / ("rom.npy" if ja else "bert8.npy"), len(vocab))
    if not np.isfinite(logits).all():
        raise AlignmentError(
            "Regenerate the acoustic features. The cached logits contain invalid values."
        )
    if ja:
        mix = load_logits(cache / "mix.npy", len(vocab))
        if mix.shape != logits.shape or not np.isfinite(mix).all():
            raise AlignmentError(
                "Regenerate the acoustic features. The cached mix logits are inconsistent."
            )
        wave = vocal_slice(cache / "voice.wav", 0, None, len(logits))
        cues, rows = japanese.predict(text, logits, mix, wave, vocab)
    else:
        cues, rows = latin.predict(text, logits, vocab, recover)
        if sustains:
            latin.extend_sustains(cues, vocal_slice(cache / "voice.wav", 0, None, len(logits)))
    previous_release = 0
    for cue in cues:
        onset = cue["onset_ms"]
        release = min(duration_ms, cue["release_ms"])
        if not onset < release:
            raise AlignmentError(
                "Predicted cues exceed the supplied duration. Check the recording and text."
            )
        if onset < previous_release:
            raise AlignmentError(
                "Predicted cues overlap. Check that the lyrics follow the recording."
            )
        cue["release_ms"] = release
        previous_release = release
    return proposal(cues, rows, language, digest)
