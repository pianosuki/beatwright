"""Verify the optimization brief's files and pixels independently and exercise its failures."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from PIL import Image

from beatwright.targets.osu.brief import read_brief
from beatwright.targets.osu.experiment import experiment
from beatwright.targets.osu.preview import SpritePreview
from beatwright.targets.osu.set_budget import measure_set

if TYPE_CHECKING:
    from beatwright.model import JsonObject
    from beatwright.targets.osu.samples import FrameSample


def _trial(root: Path) -> tuple[Path, Path, Path, Path, Path]:
    stage = root / "set"
    stage.mkdir()
    (stage / "test.osu").write_bytes(b"[Events]\n")
    base, proposal = root / "base", root / "proposal"
    for folder, level in [(base, 60), (proposal, 64)]:
        (folder / "sb").mkdir(parents=True)
        Image.new("RGB", (16, 16), (level, 0, 0)).save(folder / "sb/test.png")
        (folder / "test.osb").write_bytes(
            b'[Events]\nSprite,Background,Centre,"sb/test.png",320,240\n F,0,10,20,1\n'
        )
    pin = measure_set(stage, delivery=base)["content_sha256"]
    brief = root / "brief.json"
    brief.write_text(
        json.dumps(
            {
                "version": 1,
                "reference_sha256": pin,
                "change": "Brighten one pulse <script>alert(42)</script>",
                "clients": ["stable"],
                "width": 640,
                "limits": {"raw_bytes": {"max": 100000, "kind": "hard", "source": "test"}},
                "cues": [
                    {"id": "attack", "window_ms": [9, 21, 11], "threshold": 3, "max_pixels": 0},
                    {
                        "id": "second <attack>",
                        "times_ms": [10, 20],
                        "threshold": 4,
                        "max_pixels": 0,
                    },
                ],
            }
        )
    )
    return stage, base, proposal, brief, root / "review"


def test_checks_png_content_and_overlapping_cues(tmp_path: Path) -> None:
    args = _trial(tmp_path)
    result = experiment(*args)
    assert result["verdict"] == "reject"
    assert result["baseline_sha256"] != result["candidate_sha256"]
    assert result["failed_cues"] == ["attack"]
    assert result["cues"][0]["failed_ms"] == [20]
    assert result["cues"][1]["failed_ms"] == []
    assert result["metrics"]["commands"]["delta"] == 0
    report = json.loads(Path(result["report"]).read_text())
    assert report["playback"]["complete"] is False
    assert [f["time_ms"] for f in report["frames"]] == [9, 10, 20, 21]
    assert report["frames"][0]["box"] is None
    frame = report["frames"][1]
    assert frame["changed_pixels"] == 12**2
    assert frame["max_channel_delta"] == 4
    with Image.open(args[-1] / frame["difference"]["path"]) as delta:
        assert delta.getextrema() == (0, 4)
        assert hashlib.sha256(delta.tobytes()).hexdigest() == frame["difference"]["pixel_sha256"]
    page = Path(result["path"]).read_text()
    assert "<script>" not in page and "&lt;attack&gt;" in page
    assert all((args[-1] / f"{ms}-baseline.png").is_file() for ms in (9, 10, 20, 21))
    with pytest.raises(FileExistsError):
        experiment(*args)


def test_budget_and_client_verdicts_stay_independent(tmp_path: Path) -> None:
    stage, base, candidate, brief, output = _trial(tmp_path)
    data = json.loads(brief.read_text())
    data["cues"] = [{"id": "look", "times_ms": [10]}]
    limit = data["limits"]["raw_bytes"]
    limit["max"] = 2
    for index, (kind, clients, expected) in enumerate(
        [
            ("hard", ["stable"], "reject"),
            ("advisory", ["stable"], "needs_playback"),
            ("advisory", [], "review"),
        ]
    ):
        limit["kind"] = kind
        data["clients"] = clients
        brief.write_text(json.dumps(data))
        result = experiment(stage, base, candidate, brief, output / str(index))
        assert result["verdict"] == expected
        assert result["metrics"]["raw_bytes"]["limit"]["margin"] < 0
        assert result["advisory_overruns"] == (["raw_bytes"] if index else [])


@pytest.mark.parametrize(
    "relative", ["base/sb/test.png", "base/test.osb", "set/test.osu", "set/extra.mp3"]
)
def test_changed_reference_never_publishes_evidence(tmp_path: Path, relative: str) -> None:
    args = _trial(tmp_path)
    (tmp_path / relative).write_bytes(b"different")
    with pytest.raises(ValueError, match="Baseline set changed"):
        experiment(*args)
    assert not args[-1].exists()


def test_art_changed_mid_capture_invalidates_the_whole_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _trial(tmp_path)
    draw = SpritePreview.draw

    def change(self: SpritePreview, frame: FrameSample, *, width: int = 1280) -> Image.Image:
        result = draw(self, frame, width=width)
        (args[1] / "sb/extra.png").write_bytes(b"changed")
        return result

    monkeypatch.setattr(SpritePreview, "draw", change)
    with pytest.raises(ValueError, match="changed during"):
        experiment(*args)
    assert not args[-1].exists()
    assert not list(tmp_path.glob(".experiment-*"))


def test_output_and_package_directories_are_separate(tmp_path: Path) -> None:
    stage, base, candidate, brief, output = _trial(tmp_path)
    with pytest.raises(ValueError, match="outside"):
        experiment(stage, base, candidate, brief, base / "images")
    with pytest.raises(ValueError, match="separate"):
        experiment(stage, base, base, brief, output)
    with pytest.raises(ValueError, match="separate"):
        experiment(stage, base, base / "sb", brief, output)


@pytest.mark.parametrize(
    "change",
    [
        {"version": True},
        {"width": 301},
        {"unknown": 0},
        {"clients": ["a", "a"]},
        {"cues": [{"id": "a", "times_ms": [10, 10]}]},
        {"cues": [{"id": "a", "times_ms": [0], "window_ms": [0, 10, 5]}]},
        {"cues": [{"id": "a", "window_ms": [0, 100000, 1]}]},
        {"cues": [{"id": "a", "window_ms": [0, 4, 0]}]},
        {"cues": [{"id": "a", "times_ms": [0], "max_pixels": -1}]},
        {"cues": [{"id": "a", "times_ms": [0], "threshold": 256}]},
        {"cues": [{"id": "a", "times_ms": [0]}, {"id": "a", "times_ms": [1]}]},
        {"limits": {"commands": {"max": 9, "kind": "hard", "source": ""}}},
        {"limits": {"commands": {"max": True, "kind": "hard", "source": "test"}}},
    ],
)
def test_brief_rejects_unbounded_or_ambiguous_requests(tmp_path: Path, change: JsonObject) -> None:
    *_, brief, _ = _trial(tmp_path)
    brief.write_text(json.dumps({**json.loads(brief.read_text()), **change}))
    with pytest.raises(ValueError):
        read_brief(brief)


def test_invalid_json_fails_before_collecting_data(tmp_path: Path) -> None:
    brief = tmp_path / "plan"
    for raw in ('{"version":1,"version":1}', '{"version":NaN}', " " * 65537):
        brief.write_text(raw)
        with pytest.raises(ValueError):
            read_brief(brief)
