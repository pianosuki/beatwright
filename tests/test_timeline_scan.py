"""Bounded timeline scans keep the original frame semantics throughout a delivery."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from beatwright.author.rhythm import Attack, Phrase, Subdivision
from beatwright.imports.capture import attack_checkpoints
from beatwright.model import JsonObject
from beatwright.runtime.timeline import TimelineCanceled
from beatwright.targets.osu import timeline_compare as compare
from beatwright.targets.osu import timeline_scan as scan
from test_compiled_timeline_example import cli, published_timeline
from test_timeline_delivery_compare import delivered, repackage


def test_phrase_selects_attacks_without_releases_chord_duplicates_or_subdivisions(
    tmp_path: Path,
) -> None:
    phrase = Phrase.select(
        "study",
        [
            Attack(0, 10, "span", end_ms=80),
            Attack(1, 100.5, "tap"),
            Attack(2, 100.5, "tap"),
            Attack(3, 101.5, "tap"),
        ],
        50,
        200,
        subdivisions=(Subdivision(0, 1, 60, "tick"),),
    )
    path = tmp_path / "phrase.json"
    path.write_text(json.dumps(phrase.to_data()))
    times, meta = attack_checkpoints(path)
    assert times == [100, 100, 102]
    assert meta["worst_rounding_ms"] == 0.5
    assert meta["ruleset"] == "study"
    path.write_text(json.dumps(phrase.window(50, 90).to_data()))
    with pytest.raises(ValueError, match="No attacks"):
        attack_checkpoints(path)
    path.write_text("{}")
    with pytest.raises(ValueError, match="v1"):
        attack_checkpoints(path)


@pytest.mark.parametrize(
    "bad",
    [[], [-1], [True], [1.5], [2147483648], ["1"], [0] * 65537],
    ids=["empty", "negative", "bool", "float", "range", "string", "too many"],
)
def test_bad_times_fail_before_opening_any_project(tmp_path: Path, bad: list[Any]) -> None:
    with pytest.raises(ValueError, match="checkpoints"):
        scan.scan_timeline_delivery(tmp_path, tmp_path, bad)


def test_bounded_checkpoint_file(tmp_path: Path) -> None:
    path = tmp_path / "points"
    for data in ("{}", "[" * 2000 + "]" * 2000, " " * 1048577, "[1,"):
        path.write_text(data)
        with pytest.raises(ValueError):
            scan.read_checkpoints(path)


def test_small_index_budget_falls_back_and_cancellation_stops_construction() -> None:
    from beatwright.targets.osu.readback import _Sprite

    sprite = _Sprite(
        layer="Foreground",
        path="x",
        x=0,
        y=0,
        commands=[("R", t, t, [1, 1], "0") for t in range(9000)],
    )
    assert not compare._indexes([sprite], 100, None)
    first = compare._indexes([sprite, sprite], 110000, None)
    assert list(first) == [0]
    assert first[0].storage_bytes() <= 110000
    polls = iter((False, True))
    with pytest.raises(TimelineCanceled):
        compare._indexes([sprite], 110000, lambda: next(polls))


@pytest.fixture
def pair(tmp_path: Path) -> tuple[Path, Path]:
    directory = published_timeline(tmp_path)
    return directory, delivered(directory)


@pytest.mark.integration
def test_scan_reuses_one_reader_streams_sorted_frames_and_matches_short_calls(
    pair: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = []
    times = list(range(0, 2010, 10))
    for i in range(0, len(times), 128):
        expected.extend(
            compare.compare_timeline_delivery(*pair, at_ms=times[i : i + 128])["frames"]
        )
    output = tmp_path / "trace.jsonl"
    original = compare.load_delivery
    textures: list[Image.Image] = []

    def load(folder: Path) -> tuple[list[compare._Sprite], dict[str, Image.Image]]:
        assert not textures
        sprites, images = original(folder)
        textures.extend(images.values())
        return sprites, images

    monkeypatch.setattr(compare, "load_delivery", load)
    report = scan.scan_timeline_delivery(*pair, [*reversed(times), 10, 100], frames_out=output)
    assert report["checked_count"] == 201 and report["requested_count"] == 203
    assert report["compared_frames"] == report["matched_pairs"] == 199
    assert report["unmatched_frames"] == 0 and report["first_unmatched_ms"] is None
    assert report["worst_time_ms"] == 10
    assert report["median_displacement"] == report["p95_displacement"] == 0
    assert report["frames_sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()
    assert [json.loads(row) for row in output.read_text().splitlines()] == expected
    with pytest.raises(ValueError, match="closed"):
        textures[0].getpixel((0, 0))
    with pytest.raises(FileExistsError):
        scan.scan_timeline_delivery(*pair, [20], frames_out=output)
    with pytest.raises(ValueError, match="outside"):
        scan.scan_timeline_delivery(*pair, [20], frames_out=pair[1] / "bad")


@pytest.mark.integration
def test_single_sided_visibility_is_never_reported_as_a_zero_error_match(
    pair: tuple[Path, Path],
) -> None:
    _, folder = pair
    osb = next(folder.glob("*.osb"))
    repackage(folder, osb.name, osb.read_text() + "\n F,0,0,2000,0\n")
    result = scan.scan_timeline_delivery(*pair, [0, 50, 90, 1500, 2000])
    assert result["matched_pairs"] == 0 and result["compared_frames"] == 0
    assert result["unmatched_frames"] == result["authored_only_count"] == 3
    assert result["first_unmatched_ms"] == 50 and result["delivered_only_count"] == 0
    assert all(
        result[name] is None
        for name in (
            "worst_displacement",
            "median_displacement",
            "p95_displacement",
            "worst_time_ms",
            "worst_sprite",
        )
    )


@pytest.mark.integration
def test_no_partial_report_on_cancel_write_limit_or_concurrent_create(
    pair: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "result.jsonl"
    sample = compare._Comparison.frame

    def cancel(session: compare._Comparison, t: int) -> JsonObject:
        if t == 10:
            raise TimelineCanceled("canceled")
        return sample(session, t)

    with monkeypatch.context() as patch:
        patch.setattr(compare._Comparison, "frame", cancel)
        with pytest.raises(TimelineCanceled):
            scan.scan_timeline_delivery(*pair, [0, 10], frames_out=target)
    with pytest.raises(TimelineCanceled):
        scan.scan_timeline_delivery(*pair, [0, 10], frames_out=target, stop=lambda: True)
    with monkeypatch.context() as patch:
        patch.setattr(scan, "_MAX_OUTPUT_BYTES", 1)
        with pytest.raises(ValueError, match="64 MiB"):
            scan.scan_timeline_delivery(*pair, [10], frames_out=target)
    assert not target.exists() and not list(tmp_path.glob(".frames-*"))

    def rival(session: compare._Comparison, t: int) -> JsonObject:
        target.write_text("other result")
        return sample(session, t)

    monkeypatch.setattr(compare._Comparison, "frame", rival)
    with pytest.raises(FileExistsError):
        scan.scan_timeline_delivery(*pair, [10], frames_out=target)
    assert target.read_text() == "other result" and not list(tmp_path.glob(".frames-*"))


@pytest.mark.integration
@pytest.mark.parametrize("changed", ["delivery", "asset", "timeline"])
def test_scan_detects_an_input_change_before_publish(
    pair: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    root, folder = pair
    paths = {
        "delivery": folder / "manifest.json",
        "asset": next(folder.glob("*.osb")),
        "timeline": root / "timeline/manifest.json",
    }
    sample = compare._Comparison.frame

    def change(session: compare._Comparison, t: int) -> JsonObject:
        result = sample(session, t)
        with paths[changed].open("ab") as stream:
            stream.write(b"\n")
        return result

    monkeypatch.setattr(compare._Comparison, "frame", change)
    with pytest.raises(ValueError, match="changed"):
        scan.scan_timeline_delivery(*pair, [50], frames_out=tmp_path / "frame")
    assert not (tmp_path / "frame").exists() and not list(tmp_path.glob(".frames-*"))


@pytest.mark.integration
def test_scan_cli_contract(pair: tuple[Path, Path], tmp_path: Path) -> None:
    args = ("check", "compare-timeline", *map(str, pair))
    out = str(tmp_path / "report.jsonl")
    times = tmp_path / "times.json"
    times.write_text(json.dumps(list(range(200))))
    result = cli(*args, "--checkpoints", str(times), "--frames-out", out)
    assert not result.returncode, result.stderr
    data = json.loads(result.stdout)["data"]
    assert "frames" not in data and data["checked_count"] == 200
    assert data["frames_out"] == out and len(Path(out).read_text().splitlines()) == 200
    for flags in [
        ("--checkpoints", str(times), "--at-ms", "5"),
        ("--frames-out", out),
        ("--attacks", str(times), "--max-frames", "2"),
    ]:
        bad = cli(*args, *flags)
        assert bad.returncode == 1 and not bad.stdout
        assert json.loads(bad.stderr)["error"]["code"] == "invalid_input"
