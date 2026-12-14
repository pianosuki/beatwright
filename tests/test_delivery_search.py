"""Check on-disk optimization receipts, boundaries and failure recovery."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from PIL import Image

from beatwright.targets.osu import optimize as module
from beatwright.targets.osu.optimize import optimize
from beatwright.targets.osu.preview import SpritePreview
from beatwright.targets.osu.reduction import attempts
from beatwright.targets.osu.set_budget import measure_set

if TYPE_CHECKING:
    from beatwright.model import JsonObject

_HEADER = "[Events]\r\n//Storyboard Layer 0 (Background)\r\n"
_SPRITE = 'Sprite,Background,Centre,"sb/a.png",320,240\r\n'
_MOVES = " M,0,0,10,320,240,324.3,240.4\r\n M,0,10,20,324.3,240.4,328,240\r\n"
_WHITE = " C,0,0,,255,255,255\r\n"
_TRAILER = (
    "//Storyboard Layer 1 (Fail)\r\n//Storyboard Layer 2 (Pass)\r\n"
    "//Storyboard Layer 3 (Foreground)\r\n//Storyboard Layer 4 (Overlay)\r\n"
    "//Storyboard Sound Samples\r\n"
)


def _case(root: Path) -> tuple[Path, Path, Path, Path]:
    stage, package, brief = root / "set", root / "base", root / "brief.json"
    stage.mkdir()
    (stage / "test.osu").write_bytes(b"[Events]\n")
    (package / "sb").mkdir(parents=True)
    Image.new("RGB", (16, 16), "white").save(package / "sb/a.png")
    board = package / "test.osb"
    board.write_bytes((_HEADER + (_SPRITE + _MOVES + _WHITE) * 2 + _TRAILER).encode())
    budget = measure_set(stage, delivery=package, project_save=True)
    request = {
        "version": 1,
        "width": 1280,
        "reference_sha256": budget["content_sha256"],
        "change": "Measure <script> and compare",
        "limits": {
            "raw_bytes": {"kind": "hard", "max": budget["raw"]["bytes"] - 1, "source": "trial"}
        },
        "clients": ["test"],
        "cues": [{"id": "corner", "window_ms": [0, 20, 2], "threshold": 1, "max_pixels": 0}],
    }
    brief.write_text(json.dumps(request))
    (root / "labels.json").write_text(
        json.dumps(
            {
                "version": 1,
                "storyboard_sha256": hashlib.sha256(board.read_bytes()).hexdigest(),
                "labels": ["room / <floor>", "room / ceiling"],
            }
        )
    )
    return stage, package, brief, root / "trials"


def _receipt(root: Path, row: JsonObject) -> JsonObject:
    data: JsonObject = json.loads((root / row["report"]).read_text())
    return data


def test_costs_and_rejections_use_the_written_files(tmp_path: Path) -> None:
    stage, package, brief, root = _case(tmp_path)
    source = (package / "test.osb").read_bytes()
    result = optimize(
        stage,
        package,
        brief,
        root,
        labels=tmp_path / "labels.json",
        only=("room / <floor>",),
        merge=(0.5, 0.4),
        rounding=(0.4,),
        project_save=True,
    )
    assert result["inspect_first"] == "exact"
    assert result["scope"]["locked_sprites"] == 1
    assert result["pending"] == []
    assert result["stopped"] is None
    exact, small, rounded, merged = result["candidates"]
    assert exact["verdict"] == "needs_playback"
    assert exact["metrics"]["commands"]["delta"] == -1
    assert small["same_as"] == "exact"
    assert merged["verdict"] == "reject" and merged["failed_cues"] == ["corner"]
    assert merged["max_error"] == 0.5
    assert rounded["max_error"] == 0.3
    assert merged["metrics"]["commands"]["delta"] == -2
    assert rounded["metrics"]["commands"]["delta"] == -1
    for row in result["candidates"]:
        delivery = root / row["package"]
        measured = measure_set(stage, delivery=delivery, project_save=True)
        assert measured["content_sha256"] == row["candidate_sha256"]
        assert (
            measured["save_projection"]["raw"]["bytes"]
            == row["metrics"]["projected_raw_bytes"]["candidate"]
        )
        stats = _receipt(root, row)["reduction"]
        assert len(stats["scenes"]) == 1
        assert stats["scenes"][0]["sprites"] == 2
        assert stats["features"][1]["bytes_saved"] == 0
        assert stats["features"][0]["bytes_saved"] == -row["metrics"]["raw_bytes"]["delta"]
        assert stats["other_bytes"] == len(_HEADER + _TRAILER)
        assert (
            (delivery / "test.osb")
            .read_bytes()
            .endswith((_SPRITE + _MOVES + _WHITE + _TRAILER).encode())
        )
        assert (root / row["review"]).is_file()
    assert (package / "test.osb").read_bytes() == source
    assert not (package / "labels.json").exists()
    html = (root / "index.html").read_text()
    assert "&lt;floor&gt;" in html and "<script>" not in html
    with pytest.raises(FileExistsError):
        optimize(stage, package, brief, root)


def test_exact_cues_and_explicit_intervals_protect_whole_moves(tmp_path: Path) -> None:
    args = _case(tmp_path)
    plan = json.loads(args[2].read_text())
    plan["cues"] = [{"id": "impact", "times_ms": [19], "max_pixels": 0}]
    args[2].write_text(json.dumps(plan))
    result = optimize(*args, intervals=((1, 4), (0, 2), (15, 18)), merge=(2,), rounding=(0.5,))
    assert result["scope"]["protected_ms"] == [[0, 4], [15, 19]]
    assert all(
        r["same_as"] == "baseline" and r["verdict"] == "reject" for r in result["candidates"]
    )
    assert result["inspect_first"] is None


def test_projection_budget_requires_a_model(tmp_path: Path) -> None:
    args = _case(tmp_path)
    plan = json.loads(args[2].read_text())
    plan["limits"]["projected_raw_bytes"] = {"max": 1, "kind": "hard", "source": "save test"}
    args[2].write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="project-save"):
        optimize(*args)
    result = optimize(*args, project_save=True)
    assert result["candidates"][0]["failed_limits"] == ["projected_raw_bytes"]


def test_keep_completed_trials_at_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = _case(tmp_path)
    clock = iter((0, 1, 9))
    monkeypatch.setattr(module, "monotonic", lambda: next(clock))
    result = optimize(*args, merge=(0.5,), max_seconds=2)
    assert result["stopped"] == "max_seconds"
    assert result["pending"] == [{"method": "merge", "tolerance": 0.5}]
    assert (args[-1] / "exact/report.json").exists()
    assert not (args[-1] / "merge-0.5").exists()


def test_validate_inputs_before_publishing(tmp_path: Path) -> None:
    args = _case(tmp_path)
    labels = tmp_path / "labels.json"
    with pytest.raises(ValueError, match="max_output_mib"):
        optimize(*args, max_output_mib=1)
    with pytest.raises(ValueError, match="outside"):
        optimize(*args[:3], args[1] / "inside")
    with pytest.raises(ValueError, match="Unknown feature"):
        optimize(*args, labels=labels, protect=("typographic error",))
    with pytest.raises(ValueError, match="ordered"):
        optimize(*args, intervals=((90, 40),))
    labels.write_text(json.dumps(dict(json.loads(labels.read_text()), storyboard_sha256="0" * 64)))
    with pytest.raises(ValueError, match="SHA-256"):
        optimize(*args, labels=labels)
    args[2].write_text(json.dumps(dict(json.loads(args[2].read_text()), reference_sha256="0" * 64)))
    with pytest.raises(ValueError, match="Baseline set changed"):
        optimize(*args)
    assert not args[-1].exists()
    assert not list(tmp_path.glob(".optimize-*"))


@pytest.mark.parametrize(
    "values",
    [(math.inf,), (float("nan"),), (-0.5,), (0,), (0.00001,), (17,), (1, 1), (1, 2, 3, 4, 5)],
)
def test_invalid_attempts(values: tuple[float, ...]) -> None:
    with pytest.raises(ValueError):
        attempts(values, ())


def test_all_intermediate_times_respect_requested_distance(tmp_path: Path) -> None:
    args = _case(tmp_path)
    result = optimize(*args, merge=(0.5,), rounding=(0.4,))
    times = tuple(range(21))
    before = SpritePreview(args[1]).sample(times)
    for row in result["candidates"]:
        after = SpritePreview(args[-1] / row["package"]).sample(times)
        maximum = max(
            math.hypot(p.x - q.x, p.y - q.y)
            for a, b in zip(before.frames, after.frames, strict=True)
            for p, q in zip(a.sprites, b.sprites, strict=True)
        )
        assert maximum == pytest.approx(row["max_error"], abs=1e-10)
        assert maximum <= row["tolerance"] + 1e-10


def test_exact_trial_rejects_rendered_roundoff(tmp_path: Path) -> None:
    stage, package, brief, output = _case(tmp_path)
    (package / "test.osb").write_bytes(
        (
            _HEADER + _SPRITE + " M,0,0,7,-6936,240,64,240\n M,0,7,25,64,240,18064,240\n"
            " V,0,0,25,1.3333333333333333,4\n" + _TRAILER
        ).encode()
    )
    Image.new("RGB", (1, 1), "white").save(package / "sb/a.png")
    plan = json.loads(brief.read_text())
    plan["reference_sha256"] = measure_set(stage, delivery=package)["content_sha256"]
    plan["width"] = 640
    plan["cues"] = [{"id": "boundary", "times_ms": [7]}]
    brief.write_text(json.dumps(plan))
    row = optimize(stage, package, brief, output)["candidates"][0]
    assert row["max_error"] == 0
    assert row["changed_pixels"] > 0
    assert row["failed_cues"] == ["boundary"]
    assert row["verdict"] == "reject"


def test_playback_limits_are_separate_and_require_matched_runs(tmp_path: Path) -> None:
    stage, package, brief, output = _case(tmp_path)
    plan = json.loads(brief.read_text())
    plan["playback_limits"] = {
        "test": {
            "cold_load_median_ms": {"max": 550, "source": "fixture", "kind": "hard"},
            "frame_intervals_p95_ms": {"max": 16.67, "source": "fixture", "kind": "advisory"},
        }
    }
    brief.write_text(json.dumps(plan))
    initial = optimize(stage, package, brief, output)["candidates"][0]
    assert initial["playback_limits"]["test cold_load_median_ms"]["met"] is None
    reference = {
        "client": "test",
        "build": "fixture",
        "machine": "test",
        "protocol": "fixture",
        "render_settings": "fixed",
        "window_ms": [0, 1, 20],
        "set_sha256": plan["reference_sha256"],
        "cold_load": {"count": 4, "median_ms": 500, "p95_ms": 600},
        "frame_intervals": {"count": 50, "median_ms": 14, "p95_ms": 15},
    }
    sample = dict(
        reference,
        set_sha256=initial["candidate_sha256"],
        cold_load={"count": 4, "median_ms": 600, "p95_ms": 650},
        frame_intervals={"count": 50, "median_ms": 15, "p95_ms": 18},
    )
    measurements = tmp_path / "runs.json"
    measurements.write_text(json.dumps([reference, sample]))
    final = optimize(stage, package, brief, tmp_path / "scored", measurements=measurements)
    row = final["candidates"][0]
    assert row["verdict"] == "reject"
    assert row["failed_limits"] == ["test cold_load_median_ms"]
    assert row["advisory_overruns"] == ["test frame_intervals_p95_ms"]
    assert row["playback_limits"]["test cold_load_median_ms"]["margin"] == -50
    html = (tmp_path / "scored" / row["review"]).read_text()
    assert "+100" in html and "16.67" in html
    sample["machine"] = "different"
    measurements.write_text(json.dumps([sample, reference]))
    result = optimize(stage, package, brief, tmp_path / "other", measurements=measurements)
    assert result["candidates"][0]["verdict"] == "needs_playback"
    assert result["candidates"][0]["failed_limits"] == []


def test_defer_unmatched_playback_only_on_partial_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _case(tmp_path)
    extra = {
        "client": "test",
        "build": "fixture",
        "machine": "test",
        "protocol": "fixture",
        "render_settings": "fixed",
        "window_ms": [0, 1, 20],
        "set_sha256": "f" * 64,
        "cold_load": None,
        "frame_intervals": None,
    }
    measurements = tmp_path / "runs.json"
    measurements.write_text(json.dumps([extra]))
    with pytest.raises(ValueError, match="does not match"):
        optimize(*args, measurements=measurements)
    clock = iter((0, 1, 9))
    monkeypatch.setattr(module, "monotonic", lambda: next(clock))
    result = optimize(*args, merge=(1,), max_seconds=2, measurements=measurements)
    assert result["unmatched_measurements"] == ["f" * 64]
    assert result["candidates"][0]["verdict"] == "needs_playback"
