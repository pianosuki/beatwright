"""The reviewed score regenerates the 1.0.0 lyric tables byte for byte.

The layout and the light sprites come from measurements of the shipped fonts.
These digests pin the lyric pipeline. Changes to word positions, sizes or
light bands fail here before any storyboard build.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import sys
from pathlib import Path

import pytest

TEMPLATE = Path(__file__).resolve().parents[1] / "examples" / "the-empress" / "template"
sys.path.insert(0, str(TEMPLATE))

from scenes import core, lyric_layout, lyric_lights, score
from scenes.motion import angle_curve, scalar_curve

WORDS_SHA256 = "14bf5a99fa24095f83b944f15fbdd2d1efc40ef3e330b5b104d9330639b2a2df"
LIGHTS_SHA256 = "6e5ce20cbc6030f8902c1364425773732c8badd48b8f82f610406c7e72862a60"
TEXTURES_SHA256 = "74f5af5e4faf84f80277d3c24e9c0f604e37c1a9c9e958c7f3e6ce6ff9c4f011"


def rows(name: str) -> list[dict[str, str]]:
    text = (TEMPLATE / "data" / name).read_text(encoding="utf-8")
    return list(csv.DictReader(io.StringIO(text)))


@pytest.fixture(scope="module")
def words() -> list[dict[str, object]]:
    return lyric_layout.word_table(
        rows("lyric_cues.csv"), rows("lyric_phrases.csv"), TEMPLATE / "fonts"
    )


def test_the_score_cross_references_resolve() -> None:
    score.validate()


def test_every_line_and_family_is_named() -> None:
    phrases = rows("lyric_phrases.csv")
    assert {phrase["line_id"] for phrase in phrases} == set(score.LINES)
    for line_id in score.LINES:
        assert score.LINES[line_id].family in score.FAMILIES
    for motion in score.MOTION.values():
        assert motion.builder in {
            "fire",
            "outro",
            "crown",
            "chorus1",
            "chorus2",
            "verse",
            "stressed",
            "bridge",
        }


def test_the_word_table_matches_the_baseline(words: list[dict[str, object]]) -> None:
    text = json.dumps(words, indent=1, sort_keys=True) + "\n"
    assert hashlib.sha256(text.encode()).hexdigest() == WORDS_SHA256


def test_the_light_table_and_textures_match_the_baseline(
    words: list[dict[str, object]], tmp_path: Path
) -> None:
    textures = tmp_path / "textures"
    records = lyric_lights.light_records(words, score.LINES, TEMPLATE / "fonts", textures)
    text = json.dumps(records, indent=1, sort_keys=True) + "\n"
    assert hashlib.sha256(text.encode()).hexdigest() == LIGHTS_SHA256
    digests = sorted(
        (path.name, hashlib.sha256(path.read_bytes()).hexdigest()) for path in textures.iterdir()
    )
    joined = "".join(f"{digest}  {name}\n" for name, digest in digests)
    assert hashlib.sha256(joined.encode()).hexdigest() == TEXTURES_SHA256


def test_pose_channels_share_samples_only_within_one_build() -> None:
    visits: list[float] = []

    def pose(time: float) -> tuple[float, float, float, float]:
        visits.append(time)
        return time, time * 0.25, 1.0, 0.01 * time

    expected = [0, 25, 30, 50, 75, 100]
    for _ in range(2):
        visits.clear()
        core._sample_curve(0, 100, pose, step_ms=25, anchors=(30,))
        assert visits == expected

    def scalar(time: int) -> float:
        visits.append(time)
        return float(time * time)

    for build in (angle_curve, scalar_curve):
        visits.clear()
        build(iter(expected), scalar)
        assert visits == expected
