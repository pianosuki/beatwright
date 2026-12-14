"""Song-clock events for animation, independent of the map's coordinate system."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from itertools import groupby
from typing import Literal, Self

from beatwright.model import JsonObject

_MAX_MS = 2**31 - 1


def _time(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and -(2**31) <= value <= _MAX_MS
    )


@dataclass(frozen=True, slots=True)
class Subdivision:
    """A generated cue with a stable zero-based index within its source object.

    The parent may start or even finish before the current shot. This cue
    never counts as another attack.
    """

    parent_id: int
    index: int
    time_ms: float
    kind: str

    def to_data(self: Self) -> JsonObject:
        """Serialize a generated cue with its parent and original index."""
        return {
            "parent_id": self.parent_id,
            "index": self.index,
            "time_ms": self.time_ms,
            "kind": self.kind,
        }

    def __post_init__(self: Self) -> None:
        """Validate identities and timing from captured data."""
        if any(type(i) is not int or i < 0 for i in (self.parent_id, self.index)):
            raise ValueError("Expected nonnegative integer parent_id and index")
        if not _time(self.time_ms) or not isinstance(self.kind, str) or not self.kind:
            raise ValueError("Expected a subdivision time_ms and kind")


@dataclass(frozen=True, slots=True)
class Drum:
    """Taiko hit side, finish emphasis or a swell's required hit count."""

    side: Literal["centre", "rim"] | None = None
    strong: bool = False
    required_hits: int | None = None

    def __post_init__(self: Self) -> None:
        """A swell carries a count. It has no side or strong variant."""
        if self.side not in (None, "centre", "rim") or type(self.strong) is not bool:
            raise ValueError("Expected a drum side and a boolean strong flag")
        if self.required_hits is not None and (
            type(self.required_hits) is not int
            or not 1 <= self.required_hits <= _MAX_MS
            or self.strong
            or self.side is not None
        ):
            raise ValueError("Expected a positive required_hits count on a swell")

    @property
    def kind(self: Self) -> str:
        """Identify a single hit, a drum roll or a swell."""
        if self.side is not None:
            return "hit"
        return "roll" if self.required_hits is None else "swell"


@dataclass(frozen=True, slots=True)
class Attack:
    """One onset in the map. A span keeps its end time outside the selected window.

    Source IDs identify objects within one difficulty. A column is zero-based.
    Sound is the raw head mask. SV applies only to slider travel.
    """

    source_id: int
    time_ms: float
    kind: str
    sound: int = 0
    end_ms: float | None = None
    column: int | None = None
    sv: float | None = None
    drum: Drum | None = None

    def __post_init__(self: Self) -> None:
        """Reject bad timing or untyped fields before a scene uses them."""
        if type(self.source_id) is not int or self.source_id < 0:
            raise ValueError("Expected a nonnegative integer source_id")
        if not _time(self.time_ms) or not isinstance(self.kind, str) or not self.kind:
            raise ValueError("Expected an attack time_ms and kind")
        if self.end_ms is not None and (not _time(self.end_ms) or self.end_ms < self.time_ms):
            raise ValueError("A span must end at or after its attack")
        if self.column is not None and (type(self.column) is not int or self.column < 0):
            raise ValueError("Expected a zero-based column")
        if type(self.sound) is not int or self.sound < 0:
            raise ValueError("Expected a nonnegative sound mask")
        if self.sv is not None and (
            type(self.sv) not in (float, int) or not 0 < self.sv < float("inf")
        ):
            raise ValueError("Expected a positive finite sv")
        if self.drum is not None and (
            not isinstance(self.drum, Drum)
            or self.drum.kind != self.kind
            or (self.kind == "hit") != (self.end_ms is None)
            or self.column is not None
            or self.sv is not None
        ):
            raise ValueError("Drum details must match the attack kind and duration")

    def to_data(self: Self) -> JsonObject:
        """Serialize the onset, including the drum fields only when present."""
        note: JsonObject = {
            "source_id": self.source_id,
            "time_ms": self.time_ms,
            "kind": self.kind,
            "sound": self.sound,
            "end_ms": self.end_ms,
            "column": self.column,
            "sv": self.sv,
        }
        if self.drum is not None:
            note["drum"] = {
                "side": self.drum.side,
                "strong": self.drum.strong,
                "required_hits": self.drum.required_hits,
            }
        return note


@dataclass(frozen=True, slots=True)
class Phrase:
    """A half-open song window with separate attacks and earlier spans.

    A span ending exactly at the start contributes only a release. Queries
    return the original events with their full timing.
    """

    ruleset: str
    start_ms: int
    end_ms: int
    attacks: tuple[Attack, ...]
    carry_in: tuple[Attack, ...] = ()
    columns: int | None = None
    source_sha256: str | None = None
    subdivisions: tuple[Subdivision, ...] = ()

    def __post_init__(self: Self) -> None:
        """Check membership and order even for hand-edited snapshots."""
        if not isinstance(self.ruleset, str) or not self.ruleset.strip():
            raise ValueError("Expected a ruleset name")
        if (
            type(self.start_ms) is not int
            or type(self.end_ms) is not int
            or not (0 <= self.start_ms < self.end_ms <= _MAX_MS)
        ):
            raise ValueError("Expected 0 <= start_ms < end_ms <= 2147483647")
        if self.columns is not None and (type(self.columns) is not int or self.columns < 1):
            raise ValueError("Expected a positive column count")
        if self.ruleset == "mania" and (self.columns is None or self.columns > 18):
            raise ValueError("A native mania phrase needs 1 to 18 columns")
        if self.source_sha256 is not None and (
            not isinstance(self.source_sha256, str)
            or len(self.source_sha256) != 64
            or any(c not in "0123456789abcdef" for c in self.source_sha256)
        ):
            raise ValueError("Invalid source_sha256")
        if self.ruleset == "catch" and self.columns is not None:
            raise ValueError("Catch has no columns")
        seen: set[int] = set()
        parents: dict[int, str] = {}
        for carried, notes in ((True, self.carry_in), (False, self.attacks)):
            if not isinstance(notes, tuple):
                raise ValueError("Expected an immutable tuple of notes")
            previous = -float("inf")
            for note in notes:
                if not isinstance(note, Attack):
                    raise ValueError("Expected an Attack")
                if self.ruleset == "catch":
                    if (
                        note.kind not in ("fruit", "stream", "shower")
                        or (note.kind == "fruit") != (note.end_ms is None)
                        or (note.kind != "stream" and note.sv is not None)
                        or note.drum is not None
                    ):
                        raise ValueError("Expected a fruit or a timed stream or shower")
                    parents[note.source_id] = note.kind
                if self.ruleset == "taiko" and note.drum is None:
                    raise ValueError("Expected drum details on each taiko attack")
                if self.ruleset == "mania" and (
                    note.column is None
                    or note.kind not in ("tap", "hold")
                    or (note.kind == "hold") != (note.end_ms is not None)
                ):
                    raise ValueError(
                        "Expected a mania tap or hold with a column and an end for each hold"
                    )
                if note.source_id in seen or note.time_ms < previous:
                    raise ValueError("Expected unique source IDs and notes in song order")
                seen.add(note.source_id)
                previous = note.time_ms
                if carried:
                    if not (
                        note.time_ms < self.start_ms
                        and note.end_ms is not None
                        and note.end_ms >= self.start_ms
                    ):
                        raise ValueError("Expected an earlier span in carry_in")
                elif not self.start_ms <= note.time_ms < self.end_ms:
                    raise ValueError("Attack outside the phrase window")
                if note.column is not None and (
                    self.columns is None or note.column >= self.columns
                ):
                    raise ValueError("Attack column outside the declared columns")

        if not isinstance(self.subdivisions, tuple):
            raise ValueError("Expected an immutable tuple of subdivisions")
        last = -float("inf")
        indices: dict[int, int] = {}
        for cue in self.subdivisions:
            if not isinstance(cue, Subdivision) or not self.start_ms <= cue.time_ms < self.end_ms:
                raise ValueError("Expected a subdivision inside the phrase window")
            if self.ruleset == "taiko" and cue.kind != "roll_tick":
                raise ValueError("Expected a taiko roll_tick subdivision")
            if self.ruleset == "catch":
                if cue.kind not in (
                    "head_fruit",
                    "repeat_fruit",
                    "tail_fruit",
                    "droplet",
                    "tiny_droplet",
                    "banana",
                ):
                    raise ValueError("Unknown catch subdivision")
                parent = "shower" if cue.kind == "banana" else "stream"
                if parents.get(cue.parent_id, parent) != parent:
                    raise ValueError("Catch subdivision disagrees with its parent")
            if cue.time_ms < last or cue.index <= indices.get(cue.parent_id, -1):
                raise ValueError("Expected ordered subdivisions with increasing indices per parent")
            indices[cue.parent_id] = cue.index
            last = cue.time_ms

    @classmethod
    def select(
        cls: type[Self],
        ruleset: str,
        notes: Iterable[Attack],
        start_ms: int,
        end_ms: int,
        *,
        columns: int | None = None,
        source_sha256: str | None = None,
        subdivisions: Iterable[Subdivision] = (),
    ) -> Self:
        """Select an adapter's events, preserving input order for exact ties."""
        attacks, carried = [], []
        for note in notes:
            if start_ms <= note.time_ms < end_ms:
                attacks.append(note)
            elif note.end_ms is not None and note.time_ms < start_ms <= note.end_ms:
                carried.append(note)
        attacks.sort(key=lambda n: n.time_ms)
        carried.sort(key=lambda n: n.time_ms)
        children = sorted(
            (c for c in subdivisions if start_ms <= c.time_ms < end_ms),
            key=lambda c: (c.time_ms, c.parent_id, c.index),
        )
        return cls(
            ruleset,
            start_ms,
            end_ms,
            tuple(attacks),
            tuple(carried),
            columns,
            source_sha256,
            tuple(children),
        )

    def window(self: Self, start_ms: int, end_ms: int) -> Self:
        """Select a half-open window within this phrase, keeping spans that reach its start."""
        if start_ms < self.start_ms or end_ms > self.end_ms:
            raise ValueError("Window extends outside the captured phrase")
        return type(self).select(
            self.ruleset,
            self.carry_in + self.attacks,
            start_ms,
            end_ms,
            columns=self.columns,
            source_sha256=self.source_sha256,
            subdivisions=self.subdivisions,
        )

    @property
    def attack_times(self: Self) -> tuple[float, ...]:
        """Return distinct attack instants in song order, including chord onsets once."""
        return tuple(time for time, _ in groupby(self.attacks, key=lambda note: note.time_ms))

    def pulse_times(
        self: Self,
        *,
        rounding: Literal["exact", "nearest"] = "exact",
        collisions: Literal["error", "merge"] = "error",
    ) -> tuple[Fraction, ...]:
        """Return one pulse per distinct onset, optionally rounded to milliseconds.

        Nearest rounding sends half-millisecond ties forward. Rounded
        collisions raise ValueError unless collisions="merge". Rounding to
        the window end raises ValueError.
        """
        if rounding not in ("exact", "nearest") or collisions not in ("error", "merge"):
            raise ValueError("Use rounding='exact' or 'nearest' and collisions='error' or 'merge'")
        times = tuple(Fraction(str(time)) for time in self.attack_times)
        if rounding == "exact":
            return times
        rounded: list[Fraction] = []
        for time in times:
            instant = Fraction((time + Fraction(1, 2)) // 1)
            if instant >= self.end_ms:
                raise ValueError(
                    f"Attack at {time} ms rounds outside the window ending at {self.end_ms} ms"
                )
            if rounded and rounded[-1] == instant:
                if collisions == "error":
                    raise ValueError(
                        f"Distinct attacks round to {instant} ms. Review the notes before "
                        "choosing collisions='merge'."
                    )
                continue
            rounded.append(instant)
        return tuple(rounded)

    @property
    def chords(self: Self) -> tuple[tuple[Attack, ...], ...]:
        """Group two or more attacks only when their onset times match exactly."""
        groups = groupby(self.attacks, key=lambda n: n.time_ms)
        return tuple(notes for _, group in groups if len(notes := tuple(group)) > 1)

    @property
    def sustains(self: Self) -> tuple[Attack, ...]:
        """Return spans with positive overlap, ordered by onset."""
        return tuple(
            n
            for n in self.carry_in + self.attacks
            if n.end_ms is not None and n.end_ms > max(n.time_ms, self.start_ms)
        )

    @property
    def releases(self: Self) -> tuple[Attack, ...]:
        """Return spans ending in the half-open window, sorted by end time and source ID."""
        ends = (
            n
            for n in self.carry_in + self.attacks
            if n.end_ms is not None and n.end_ms < self.end_ms
        )
        return tuple(sorted(ends, key=lambda n: (n.end_ms or 0, n.source_id)))

    def to_data(self: Self) -> JsonObject:
        """Serialize a versioned phrase for project data or a tool response."""
        return {
            "schema_version": 1,
            "ruleset": self.ruleset,
            "source_sha256": self.source_sha256,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "columns": self.columns,
            "attacks": [n.to_data() for n in self.attacks],
            "carry_in": [n.to_data() for n in self.carry_in],
            **(
                {"subdivisions": [c.to_data() for c in self.subdivisions]}
                if self.subdivisions or self.ruleset in ("taiko", "catch")
                else {}
            ),
        }

    @classmethod
    def from_data(cls: type[Self], data: object) -> Self:
        """Read a captured JSON phrase, including older lists of attacks."""
        if not isinstance(data, Mapping):
            raise ValueError("Expected a phrase object")
        legacy = "schema_version" not in data and "ruleset" not in data
        if not legacy and (
            type(data.get("schema_version")) is not int or data.get("schema_version") != 1
        ):
            raise ValueError("Unknown phrase schema_version")

        def read(rows: object) -> tuple[Attack, ...]:
            if not isinstance(rows, (tuple, list)):
                raise ValueError("Expected an array of notes")
            notes = []
            for index, row in enumerate(rows):
                if not isinstance(row, Mapping):
                    raise ValueError("Expected a note object")
                fields = dict(row)
                if legacy:
                    fields.setdefault("source_id", index)
                if "drum" in fields:
                    fields["drum"] = Drum(**fields["drum"])
                notes.append(Attack(**fields))
            return tuple(notes)

        try:
            children = data.get("subdivisions", ())
            if not isinstance(children, (list, tuple)):
                raise ValueError("Expected an array of subdivisions")
            return cls(
                "osu" if legacy else data["ruleset"],
                data["start_ms"],
                data["end_ms"],
                read(data["attacks"]),
                read(data.get("carry_in", ())),
                data.get("columns"),
                data.get("source_sha256"),
                tuple(Subdivision(**row) for row in children),
            )
        except (KeyError, TypeError) as error:
            raise ValueError(f"Invalid phrase fields: {error}") from error
