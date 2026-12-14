"""Compare starts, endings and review flags in two Beatwright timing JSON files for the same lyrics.

Run python tools/bench_lyrics.py reference.json candidate.json. Each input is
a single vocal part in performance order. Different word breaks are allowed.
Only score shared text boundaries, and report missing and extra ones separately.
Keep reference timings out of the alignment process.
"""

from __future__ import annotations

import argparse
import json
import statistics
import unicodedata
from pathlib import Path
from typing import NamedTuple


class Transcript(NamedTuple):
    """Positions count letters, combining marks and numbers in the sung text."""

    text: str
    onsets: dict[int, int]
    lines: set[int]
    releases: dict[int, int]
    flags: set[int]


def transcript(doc: object) -> Transcript:
    """Index onsets without conflating repeated occurrences of a word."""
    if (
        not isinstance(doc, dict)
        or type(doc.get("schema_version")) is not int
        or doc["schema_version"] != 1
        or not isinstance(doc.get("phrases"), list)
        or not doc["phrases"]
    ):
        raise ValueError("Expected a timing file with schema_version 1 and nonempty phrases")
    words: list[str] = []
    onsets: dict[int, int] = {}
    lines: set[int] = set()
    releases: dict[int, int] = {}
    flags: set[int] = set()
    offset = 0
    prior = None
    for line, phrase in enumerate(doc["phrases"], start=1):
        if not isinstance(phrase, list) or not phrase:
            raise ValueError(f"Empty or invalid phrase {line}")
        lines.add(offset)
        for index, cue in enumerate(phrase, start=1):
            where = f"phrase {line}, cue {index}"
            if not isinstance(cue, dict) or not isinstance(cue.get("text"), str):
                raise ValueError(f"Missing text at {where}")
            start = cue.get("onset_ms")
            end = cue.get("release_ms")
            if type(start) is not int or type(end) is not int or start >= end:
                raise ValueError(f"Invalid timing at {where}")
            if prior is not None and start <= prior:
                raise ValueError(f"Expected increasing onsets at {where}")
            prior = start
            normalized = unicodedata.normalize("NFC", cue["text"].casefold())
            word = "".join(c for c in normalized if unicodedata.category(c)[0] in "LMN")
            if not word:
                raise ValueError(f"No sung text at {where}")
            words.append(word)
            onsets[offset] = start
            reasons = cue.get("flags", [])
            if not isinstance(reasons, list) or any(
                not isinstance(reason, str) or not reason.strip() for reason in reasons
            ):
                raise ValueError(f"Invalid flags at {where}")
            if reasons:
                flags.add(offset)
            offset += len(word)
            releases[offset] = end
    return Transcript("".join(words), onsets, lines, releases, flags)


def compare(reference: Transcript, candidate: Transcript) -> dict[str, object]:
    """Measure onset errors in milliseconds and preserve the reference denominator."""
    if reference.text != candidate.text:
        raise ValueError("Different sung text. Check words and repeats before comparing timings.")
    shared = reference.onsets.keys() & candidate.onsets.keys()
    errors = {p: candidate.onsets[p] - reference.onsets[p] for p in shared}
    absolute = sorted(abs(value) for value in errors.values())
    # A split word shares its onset with the first piece and its release with the last.
    ends = reference.releases.keys() & candidate.releases.keys()
    releases = [candidate.releases[p] - reference.releases[p] for p in ends]
    flagged = shared & candidate.flags
    return {
        "reference_cues": len(reference.onsets),
        "matched": len(shared),
        "missing": len(reference.onsets) - len(shared),
        "extra": len(candidate.onsets) - len(shared),
        "median_signed_ms": statistics.median(errors.values()),
        "median_absolute_ms": statistics.median(absolute),
        "p90_absolute_ms": absolute[(9 * len(absolute) - 1) // 10],
        "within_100_ms": sum(value <= 100 for value in absolute),
        "within_200_ms": sum(value <= 200 for value in absolute),
        "over_500_ms": sum(value > 500 for value in absolute),
        "releases": {
            "matched": len(ends),
            "median_signed_ms": statistics.median(releases),
            "median_absolute_ms": statistics.median(map(abs, releases)),
            "within_100_ms": sum(abs(error) <= 100 for error in releases),
            "within_200_ms": sum(abs(error) <= 200 for error in releases),
            "over_500_ms": sum(abs(error) > 500 for error in releases),
        },
        "flags": {
            "total": len(candidate.flags),
            "unscored": len(candidate.flags - shared),
            "over_100_ms": sum(abs(errors[p]) > 100 for p in flagged),
            "over_200_ms": sum(abs(errors[p]) > 200 for p in flagged),
        },
        "reference_lines": len(reference.lines),
        "line_starts_within_100_ms": sum(
            p in errors and abs(errors[p]) <= 100 for p in reference.lines
        ),
        "review": [
            {"cue": i, "onset_ms": time, "error_ms": errors.get(p)}
            for i, (p, time) in enumerate(reference.onsets.items(), start=1)
            if p not in errors or abs(errors[p]) > 100
        ],
    }


def main() -> None:
    """Write the comparison to standard output."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    try:
        reference = transcript(json.loads(args.reference.read_text(encoding="utf-8-sig")))
        candidate = transcript(json.loads(args.candidate.read_text(encoding="utf-8-sig")))
        print(json.dumps(compare(reference, candidate), indent=2))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
