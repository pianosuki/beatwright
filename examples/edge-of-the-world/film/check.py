"""Compare the installed renderer with the reference before changing the shot."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING

from beatwright.imports.rhythm import read_rhythm

from .accent import exposure
from .fault import DEFAULT_GESTURES, read_gestures
from .first import FIRST, read_first
from .gate import DUALITY as DOOR
from .gate import gate_score
from .score import DUALITY, FIRST_GATE, launch_score, river_score
from .second import PEAK, read_peak
from .shot import Film, dust
from .signature import _mask_pixels

if TYPE_CHECKING:
    from beatwright.imports.rhythm import Rhythm


def reference_shot(rhythm: Rhythm | None) -> Film:
    """Check every mapped phrase used by the reference film and storyboard."""
    if rhythm is None:
        return Film()
    shot = Film(
        score=river_score(rhythm),
        arms=launch_score(rhythm),
        first=read_first(rhythm),
        peak=read_peak(rhythm),
        gestures=read_gestures(rhythm),
        gate=gate_score(rhythm),
    )
    checks = (
        (shot.score == DUALITY, "pool attacks or river figures"),
        (shot.gate == DOOR, "portal strokes"),
        (shot.gestures == DEFAULT_GESTURES, "fracture paths"),
        (shot.peak == PEAK, "second peak figures or hitsounds"),
        (shot.first == FIRST, "bridge charges or figures"),
        (shot.arms == FIRST_GATE, "launch pattern"),
    )
    for same, phrase in checks:
        if not same:
            raise ValueError(f"The selected map has different {phrase}")
    return shot


def main() -> None:
    """Check the inputs, active rhythm and a set of independently rendered frames."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--map", type=Path, help="also compare the rhythm with the Duality difficulty"
    )
    parser.add_argument(
        "--uhd", action="store_true", help="check the independent 3840 by 2160 samples"
    )
    parser.add_argument("--rust", action="store_true", help="use the optional Rust painters")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    manifest = json.loads((root / "inputs.json").read_text(encoding="utf-8"))
    sky = dust()
    if hashlib.sha256(sky.pixels).hexdigest() != manifest["sky"]["gray8_sha256"]:
        parser.error("The decoded sky differs from the original texture")
    if hashlib.sha256(_mask_pixels()).hexdigest() != manifest["signature"]["gray8_sha256"]:
        parser.error("The signature does not match its source mask")
    if hashlib.sha256(_mask_pixels(True)).hexdigest() != manifest["signature_3x"]["gray8_sha256"]:
        parser.error("The UHD signature does not match its source mask")
    try:
        shot = replace(reference_shot(read_rhythm(args.map) if args.map else None), uhd=args.uhd)
        if args.rust:
            shot = shot.accelerated()
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    width, height = (3840, 2160) if args.uhd else (1280, 720)
    checks = (
        manifest["uhd"]["samples"]
        if args.uhd
        else {
            time: expected
            for entry in manifest.values()
            for time, expected in entry.get("frame_sha256", {}).items()
        }
    )
    for time, expected in checks.items():
        ms = int(time)
        pixels = shot.page(ms, ms + 1).render(
            ms, width=width, exposure=exposure(Fraction(ms), bt709=args.uhd), format="yuv420p"
        )
        actual = hashlib.sha256(pixels).hexdigest()
        if actual != expected:
            parser.error(f"Frame at {time} ms differs from the reference ({actual})")
    print(f"{len(checks)} frames matched at {width} by {height}")
    if args.map:
        score, first, arms, peak = shot.score, shot.first, shot.arms, shot.peak
        print(
            f"{len(score.pool)} pool attacks, {len(score.heads)} sparks, {len(first.charges)} bridge attacks, {len(arms) + len(peak.arms)} arms and {len(peak.plucks)} plucks matched Duality"
        )


if __name__ == "__main__":
    main()
