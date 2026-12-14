"""Public discovery, editing and recovery paths used from an installed CLI."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest

from beatwright.capabilities import read_guide
from beatwright.imports.beatmap import init_from_osu, list_difficulties
from beatwright.model import JsonObject
from beatwright.project import init_project

pytestmark = pytest.mark.integration


def _cli(*args: str | Path, status: int = 0) -> JsonObject:
    result = subprocess.run(
        [sys.executable, "-m", "beatwright.cli", *map(str, args), "--json"],
        text=True,
        capture_output=True,
        timeout=90,
    )
    assert result.returncode == status, (args, result.stdout[:500], result.stderr)
    success = status in (0, 3)
    if not success:
        assert not result.stdout
    envelope = json.loads(result.stdout if success else result.stderr)
    assert envelope["schema_version"] == 1 and envelope["ok"] is success
    return envelope["data" if success else "error"]


def test_offline_guides_and_scoped_discovery() -> None:
    topics = _cli("guide")["topics"]
    assert {"agent", "map-rhythm", "contract", "python"} <= {item["topic"] for item in topics}
    for item in topics:
        topic = item["topic"]
        full = read_guide(topic, None, list_only=False)["markdown"]
        sections = read_guide(topic, None, list_only=True)["sections"]
        assert full.startswith("# ") and sections
        for section in sections:
            part = read_guide(topic, section["section"], list_only=False)["markdown"]
            assert part.startswith("## " + section["title"]) and part.rstrip() in full
    assert (
        "project snap"
        in _cli("guide", "agent", "--section", "change-an-existing-project")["markdown"]
    )
    assert "guide agent --list" in _cli("guide", "agent", "--section", "oops", status=1)["message"]
    assert _cli("guide", "../project", status=1)["code"] == "invalid_input"
    choice = _cli("capabilities", "project", "snap")
    assert choice["path"] == ["project", "snap"] and "commands" not in choice
    assert choice["command"]["arguments"][1]["metavar"] == "DIVISOR"
    assert _cli("capabilities", "check", "unknown", status=1)["code"] == "invalid_input"


def test_argument_failures_follow_the_json_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    for args in (
        ("project", "snap", "p", "four"),
        ("guide", "agent", "--list", "--section", "x"),
        ("build", "osu", "p", "--output", "somewhere", "--package", "--package-to", "out.osz"),
    ):
        error = _cli(*args, status=2)
        assert error["code"] == "invalid_input" and "--help" in error["hint"]
    monkeypatch.setenv("BEATWRIGHT_FORMAT", "json")
    bad = subprocess.run(
        [sys.executable, "-m", "beatwright.cli", "inspect"],
        text=True,
        capture_output=True,
        timeout=90,
    )
    assert bad.returncode == 2 and not bad.stdout
    assert json.loads(bad.stderr)["error"]["code"] == "invalid_input"


def test_settings_aliases_keep_json_and_detect_stale_writes(tmp_path: Path) -> None:
    project = tmp_path / "project"
    init_project(project, "Draft")
    changed = _cli("project", "snap", project, "4", "--revision", "0")
    assert changed["revision"] == 1 and changed["snap_divisor"] == 4
    assert (
        _cli("project", "name", project, "Final take", "--revision", "0", status=4)["code"]
        == "stale_revision"
    )
    state = _cli("inspect", project)["project"]
    assert state["revision"] == 1 and state["name"] == "Draft"
    new = _cli("project", "name", project, "Final take", "--revision", "1")
    assert new["name"] == "Final take" and new["snap_divisor"] == 4
    legacy = _cli("project", "snap", project, '{"snap_divisor": 8}', "--revision", "2")
    assert legacy["revision"] == 3 and legacy["snap_divisor"] == 8


def test_list_and_select_same_difficulty_before_creating_project(tmp_path: Path) -> None:
    source = tmp_path / "Practice set.osz"
    header = "osu file format v14\n[General]\nMode:3\n[Difficulty]\nCircleSize:4\n[TimingPoints]\n0,500,4,1,0,100,1,0\n[HitObjects]\n"
    member = "chords/Hard [4].osu"
    with ZipFile(source, "w") as archive:
        archive.writestr(member, header + "64,192,1000.25,1,0\n64,192,1250,1,0\n")
        archive.writestr("00.osu", header)
    assert _cli("library", "difficulties", source) == {
        "members": ["00.osu", member],
        "default": "00.osu",
        "archived": True,
    }
    report = _cli(
        "rhythm", source, "--difficulty", member, "--start-ms", "1000", "--end-ms", "1250"
    )
    assert report["pulses"] == {
        "count": 1,
        "fractional": 1,
        "first_ms": 1000.25,
        "last_ms": 1000.25,
        "last_fade_room_ms": 249.75,
    }
    chart = tmp_path / "loose.osu"
    chart.write_text(header)
    assert list_difficulties(chart) == {
        "members": [chart.name],
        "default": chart.name,
        "archived": False,
    }
    with pytest.raises(ValueError, match="outside the source mapset"):
        init_from_osu(tmp_path / "bad", chart)
    assert not (tmp_path / "bad").exists()
    with ZipFile(source, "w") as archive:
        archive.writestr("../escape.osu", header)
    with pytest.raises(ValueError, match="escapes"):
        list_difficulties(source)


def test_measurement_reports_a_budget_verdict_without_publishing(tmp_path: Path) -> None:
    project = tmp_path / "project"
    _cli("init", project, "--name", "Draft")
    negative = _cli(
        "build", project, "--target", "osu", "--measure", "--budget-bytes", "1", status=3
    )
    assert negative["ready"] is False and negative["code"] == "budget_exceeded"
    measured = _cli("build", "osu", project, "--measure")
    assert measured["ready"] and "output" not in measured
    assert negative["budget_headroom_bytes"] == 1 - measured["projected_complete_map_bytes"] < 0
    target = tmp_path / "out"
    _cli("build", "osu", project, "--check", "--output", target, status=2)
    _cli("build", project, "--target", "osu", "--measure", "--output", target, status=2)
    assert not target.exists()


@pytest.mark.parametrize(
    ("topic", "chapter", "section"),
    [
        ("spatial", "motion", "set-the-detail-budget"),
        ("spatial", "paths", "render-connected-paths"),
        ("spatial", "projection", "project-world-paths-in-rust"),
        ("spatial", "lighting", "look-through-a-moving-window"),
        ("spatial", "sprites", "write-projected-sprites-directly"),
        ("spatial", "figures", "measure-a-star-without-copying-its-position"),
        ("map-rhythm", "rulesets", "bring-your-own-cue-reader"),
        ("workflow", "optimize", "optimize-a-working-osu-delivery"),
        ("workflow", "troubleshooting", "when-a-build-fails"),
    ],
)
def test_offline_chapters_keep_section_keys(topic: str, chapter: str, section: str) -> None:
    part = read_guide(topic, section, list_only=False)
    assert part["topic"] == topic and part["section"] == section
    assert part["markdown"] == read_guide(chapter, section, list_only=False)["markdown"]
    assert "\n# " not in part["markdown"]
