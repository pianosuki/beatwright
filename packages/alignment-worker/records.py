"""Records and time units shared by the alignment searches."""

from typing import NotRequired, TypedDict

FRAME_MS = 20
ONSET_OFFSET_MS = 12
SAMPLE_RATE = 16_000
SAMPLES_PER_MS = SAMPLE_RATE // 1000
FRAME_SAMPLES = FRAME_MS * SAMPLES_PER_MS
MAX_AUDIO_MS = 480_000
MAX_TEXT = 5_000

type Vocab = dict[str, int]
type Part = tuple[int, str, str | list[str]]


class AlignmentError(ValueError):
    """An actionable error whose message is safe to return to the host."""


class Cue(TypedDict):
    """A search result with the evidence used to select review flags."""

    line: int
    text: str
    onset_ms: int
    release_ms: int
    spread_ms: int
    last_sound_ms: NotRequired[int]
    estimates: NotRequired[list[int]]
    repeat_disagreement: NotRequired[bool]
    inferred_repeat: NotRequired[bool]


class ProposalCue(TypedDict):
    """A user-facing cue with raw millisecond timings."""

    text: str
    onset_ms: int
    release_ms: int
    flags: list[str]


class Provenance(TypedDict):
    """Identify the recording and language to which the proposal applies."""

    language: str
    audio_sha256: str


class Proposal(TypedDict):
    """The version 1 timing proposal returned to the host."""

    schema_version: int
    alignment: Provenance
    phrases: list[list[ProposalCue]]
