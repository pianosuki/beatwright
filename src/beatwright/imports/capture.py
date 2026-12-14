"""Rhythm adapters and source records for imported phrases."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Self

from beatwright.author.rhythm import Attack, Phrase, Subdivision
from beatwright.model import JsonObject


def fingerprint(data: JsonObject) -> str:
    """Identify the content of a JSON object independently of its formatting."""
    return sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class Capture:
    """An unedited phrase with its source digest and reader identity."""

    phrase: Phrase
    authored_ruleset: str
    requested_ruleset: str
    adapter_version: str
    source_format: str
    member: str | None = None

    def __post_init__(self: Self) -> None:
        """Reject untracked sources and implicit ruleset conversion."""
        if self.phrase.source_sha256 is None:
            raise ValueError("A capture requires a source SHA-256")
        if (
            self.phrase.ruleset != self.authored_ruleset
            or self.requested_ruleset != self.authored_ruleset
        ):
            raise ValueError("A capture requires matching authored and requested rulesets")
        for name in (
            self.adapter_version,
            self.source_format,
            *(() if self.member is None else (self.member,)),
        ):
            if not isinstance(name, str) or not name.strip():
                raise ValueError(
                    "Expected a source format, adapter version and valid archive member"
                )

    def metadata(self: Self) -> JsonObject:
        """Return the reader metadata and a digest of the captured phrase."""
        return self._metadata(self.phrase.to_data())

    def _metadata(self: Self, phrase: JsonObject) -> JsonObject:
        return {
            "schema_version": 1,
            "authored_ruleset": self.authored_ruleset,
            "requested_ruleset": self.requested_ruleset,
            "adapter_version": self.adapter_version,
            "source_format": self.source_format,
            "member": self.member,
            "phrase_sha256": fingerprint(phrase),
        }

    def to_data(self: Self) -> JsonObject:
        """Keep the editable v1 phrase separate from its provenance."""
        phrase = self.phrase.to_data()
        record = {**self._metadata(phrase), "phrase": phrase}
        return {**record, "capture_sha256": fingerprint(record)}

    @classmethod
    def from_data(cls: type[Self], data: object) -> Self:
        """Reject a damaged or edited baseline before comparing it with a new map."""
        if (
            not isinstance(data, dict)
            or type(data.get("schema_version")) is not int
            or data["schema_version"] != 1
        ):
            raise ValueError("Unknown rhythm capture schema_version")
        try:
            capture = cls(
                Phrase.from_data(data["phrase"]),
                data["authored_ruleset"],
                data["requested_ruleset"],
                data["adapter_version"],
                data["source_format"],
                data.get("member"),
            )
        except KeyError as error:
            raise ValueError(f"Incomplete rhythm capture, missing {error}") from error
        if data != capture.to_data():
            raise ValueError(
                "The original rhythm capture has changed. Restore it before refreshing."
            )
        return capture


@dataclass(frozen=True, slots=True)
class Events:
    """An adapter's onsets and optional generated cues on the full song clock."""

    attacks: Iterable[Attack]
    subdivisions: Iterable[Subdivision] = ()
    columns: int | None = None


@dataclass(frozen=True, slots=True)
class RhythmAdapter[Source]:
    """A named decoder passed directly by trusted Python code.

    Declare each onset kind, the subset with durations, and any generated
    cue kinds. The caller supplies source bytes or a parsed native chart.
    """

    ruleset: str
    version: str
    source_format: str
    decode: Callable[[Source], Events]
    attacks: tuple[str, ...]
    spans: tuple[str, ...] = ()
    subdivisions: tuple[str, ...] = ()
    columns: bool = False

    def __post_init__(self: Self) -> None:
        """Check the declaration before running a decoder."""
        if not callable(self.decode) or type(self.columns) is not bool:
            raise ValueError("Expected a callable decoder and a boolean columns flag")
        if not all(
            isinstance(s, str) and s.strip()
            for s in (self.ruleset, self.version, self.source_format)
        ):
            raise ValueError("Expected a ruleset, version and source format")
        for kinds in (self.attacks, self.spans, self.subdivisions):
            if (
                not isinstance(kinds, tuple)
                or not all(isinstance(k, str) and k.strip() for k in kinds)
                or len(set(kinds)) != len(kinds)
            ):
                raise ValueError("Expected a tuple of unique cue names")
        if not self.attacks or not set(self.spans) <= set(self.attacks):
            raise ValueError("Declare the attack kinds and include every span in them")

    def describe(self: Self) -> JsonObject:
        """Return portable capabilities without exposing a callable."""
        return {
            "ruleset": self.ruleset,
            "adapter_version": self.version,
            "source_format": self.source_format,
            "attacks": list(self.attacks),
            "spans": list(self.spans),
            "subdivisions": list(self.subdivisions),
            "columns": self.columns,
        }

    def select(
        self: Self,
        source: Source,
        start_ms: int,
        end_ms: int,
        *,
        source_sha256: str,
        requested_ruleset: str | None = None,
    ) -> Capture:
        """Validate the reader's output and select a half-open song window."""
        request = self.ruleset if requested_ruleset is None else requested_ruleset
        if request != self.ruleset:
            raise ValueError(
                f"Requested {request}, found {self.ruleset}. Select a native difficulty. Conversion is unavailable."
            )
        events = self.decode(source)
        if not isinstance(events, Events) or self.columns != (events.columns is not None):
            raise ValueError("Expected Events with the declared column layout")

        def heads() -> Iterable[Attack]:
            seen: set[int] = set()
            for note in events.attacks:
                if (
                    not isinstance(note, Attack)
                    or note.kind not in self.attacks
                    or (note.end_ms is not None) != (note.kind in self.spans)
                    or self.columns != (note.column is not None)
                    or note.source_id in seen
                ):
                    raise ValueError(f"Invalid or duplicate {self.ruleset} attack")
                seen.add(note.source_id)
                yield note

        def children() -> Iterable[Subdivision]:
            for child in events.subdivisions:
                if not isinstance(child, Subdivision) or child.kind not in self.subdivisions:
                    raise ValueError(f"Undeclared {self.ruleset} subdivision")
                yield child

        phrase = Phrase.select(
            self.ruleset,
            heads(),
            start_ms,
            end_ms,
            columns=events.columns,
            subdivisions=children(),
            source_sha256=source_sha256,
        )
        return Capture(phrase, self.ruleset, request, self.version, self.source_format)


def capture_bytes(
    adapter: RhythmAdapter[bytes], payload: bytes, start_ms: int, end_ms: int
) -> Capture:
    """Run the supplied reader on exactly the bytes identified by the capture."""
    if not isinstance(payload, bytes):
        raise ValueError("Expected immutable source bytes")
    return adapter.select(payload, start_ms, end_ms, source_sha256=sha256(payload).hexdigest())


def read_rhythm_record(path: Path) -> JsonObject:
    """Read a bounded JSON record and refuse ambiguous field names."""

    def unique(pairs: list[tuple[str, object]]) -> JsonObject:
        record: JsonObject = {}
        for key, value in pairs:
            if key in record:
                raise ValueError(f"Duplicate field {key} in {path}")
            record[key] = value
        return record

    limit = 64 * 1024 * 1024
    with path.open("rb") as file:
        data = file.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"Rhythm data exceeds {limit} bytes")
    try:
        document = json.loads(data, object_pairs_hook=unique)
    except RecursionError as error:
        raise ValueError("Rhythm record is nested too deeply") from error
    if not isinstance(document, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return document


def attack_checkpoints(path: Path) -> tuple[list[int], JsonObject]:
    """Round v1 phrase onsets to integer milliseconds and report the largest rounding error.

    Half-millisecond ties round to even. An empty attack list raises ValueError.
    """
    data = read_rhythm_record(path)
    if "schema_version" not in data:
        raise ValueError("Expected a v1 phrase for --attacks")
    phrase = Phrase.from_data(data)
    if not phrase.attacks:
        raise ValueError("No attacks in the phrase. Supply --checkpoints to check other times.")
    times = [round(n.time_ms) for n in phrase.attacks]
    return times, {
        "ruleset": phrase.ruleset,
        "phrase_sha256": fingerprint(data),
        "worst_rounding_ms": max(
            abs(n.time_ms - t) for n, t in zip(phrase.attacks, times, strict=True)
        ),
    }
