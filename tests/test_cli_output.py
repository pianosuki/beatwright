"""Human-readable output for installation checks and exports."""

from __future__ import annotations

from beatwright.capabilities import parser_catalog
from beatwright.cli import (
    GROUPS,
    VISIBLE,
    build_parser,
    command_list,
    normalize_argv,
    summary_lines,
    verdict,
)


def test_build_preflight_forms_use_the_same_handler_and_options() -> None:
    parser = build_parser()
    for flag, command in (("--check", "plan"), ("--measure", "estimate")):
        options = ["--direct-only", "--allow-stale-timeline", "--json"]
        if flag == "--measure":
            options += ["--budget-bytes", "42"]
        expected = parser.parse_args([command, "song", "--target", "osu", *options])
        for args in (
            ["osu", "song", flag],
            ["song", "--target", "osu", flag],
            [flag, "--target=osu", "song"],
        ):
            assert parser.parse_args(normalize_argv(["build", *args, *options])) == expected
    named = parser.parse_args(normalize_argv(["build", "video", "--target", "osu", "--check"]))
    assert named.command == "plan" and named.directory.name == "video"


def test_plan_only_reports_bytes_when_measured() -> None:
    plan = {"target": "osu", "ready": True}
    assert "bytes" not in " ".join(summary_lines("plan", plan))
    for size in (0, 673):
        measured = {**plan, "projected_complete_map_bytes": size}
        assert str(size) in " ".join(summary_lines("plan", measured))
        assert str(size) in " ".join(summary_lines("estimate", measured))
    assert "about 90 bytes" in " ".join(
        summary_lines("estimate", {"target": "video", "frames": 3, "projected_bytes": 90})
    )


def test_raster_summary_names_layers_and_limits_long_plans() -> None:
    operations = [
        {
            "classification": "bounded_raster_bake",
            "source_path": ["title", f"layer-{index}"],
            "raster_preparation": {"resolution": [960, 540]},
        }
        for index in range(7)
    ]
    plan = {"scenes": [{"scene_id": "intro", "operations": operations}]}
    lines = summary_lines("plan", plan)
    assert len(lines) == 7
    assert "intro/title/layer-0 (960x540)" in lines[1]
    assert "2 more raster operations" in lines[-1] and "--json" in lines[-1]
    assert summary_lines("estimate", {"target_plan": plan})[1:] == lines[1:]


def test_raster_summary_includes_shared_canvas_members() -> None:
    scope = {
        "kind": "canvas_scope",
        "members": [
            {"scene_id": "sky", "source_path": ["stars"]},
            {"scene_id": "city", "source_path": ["roof", "light"]},
        ],
    }
    plan = {"ready": True, "scenes": [{"operations": [{"classification": "direct"}]}]}
    assert summary_lines("plan", plan) == ["plan: ready", "No raster operations"]
    assert summary_lines("plan", {**plan, "outputs": [scope]}) == [
        "plan: ready",
        "Raster  sky/stars, city/roof/light (shared canvas)",
    ]


def test_build_identifies_the_output_and_counts_the_artwork() -> None:
    video = {"video_sha256": "a" * 64, "output": "cut/video.mp4", "frame_count": 4}
    assert "4 frames to cut/video.mp4" in " ".join(summary_lines("build", video))
    playback = {"directory": "track", "pages": 2, "frames": 120}
    track = " ".join(summary_lines("build", playback))
    assert "120 frames" in track and "2 playback pages" in track and "track" in track
    board = {
        "target": "osu",
        "output": "board",
        "files": {"scene.osb": {}, "sb/square.png": {}},
        "osb_bytes": 603,
        "asset_bytes": 70,
    }
    line = " ".join(summary_lines("build", board))
    assert "2 storyboard files" in line and "673 bytes" in line and "to board" in line


def test_doctor_shows_the_engine_hint_and_preview_readiness() -> None:
    checks = {
        "shared_engine": {"available": False, "error": 'pip install "beatwright[engine]"'},
        "ready": {"render": False, "preview": False, "video": False},
    }
    result = {"checks": checks, "exit_code": 0}
    message = " ".join(summary_lines("doctor", result))
    assert 'pip install "beatwright[engine]"' in message
    assert "Preview ready" in message
    assert "Audio" not in message and "Background" not in message
    assert verdict("doctor", result) == 0


def test_doctor_distinguishes_missing_and_unlinked_project_media() -> None:
    project = {
        "audio_path": "media/song.wav",
        "audio_available": True,
        "background_path": None,
        "background_available": False,
        "background_expected": True,
    }
    result = {"project": project}
    lines = summary_lines("doctor", result)
    assert lines[-2].split() == ["Audio", "available", "(media/song.wav)"]
    assert lines[-1].split() == ["Background", "missing"]
    project.update(audio_available=False, background_expected=False)
    lines = summary_lines("doctor", result)
    assert lines[-2].split() == ["Audio", "missing", "(media/song.wav)"]
    assert lines[-1].split() == ["Background", "not", "linked"]
    project["audio_path"] = None
    assert summary_lines("doctor", result)[-2].split() == ["Audio", "not", "linked"]


def test_list_covers_public_commands_and_flags_have_help() -> None:
    parser = build_parser()
    listing = {line.split()[0]: line.split()[1:] for line in command_list(parser).splitlines()}
    assert listing.keys() == VISIBLE
    for group in parser_catalog(parser, VISIBLE, GROUPS)["commands"]:
        children = group["subcommands"]
        if children:
            assert set(listing[group["name"]]) == {child["name"] for child in children}
        for command in [group, *children]:
            for option in command["options"]:
                assert option["help"], (command["name"], option["flags"])


def test_summaries_use_singular_units_for_one() -> None:
    playback = {"directory": "track", "frames": 60, "pages": 1}
    assert summary_lines("build", playback) == ["Wrote 60 frames in 1 playback page to track"]
    assert summary_lines("check-playback", {**playback, "fps": 30, "sample": None}) == [
        "Verified 60 frames in 1 playback page at 30 fps"
    ]
    assert summary_lines("compile-timeline", {"pages": 1, "drawables": 1}) == [
        "timeline: 1 page, 1 drawable"
    ]
    assert summary_lines("video-jobs", {"jobs": []}) == ["0 video jobs"]
    assert summary_lines("validate", {"issues": ["missing file"]}) == ["1 issue"]


def test_summary_keeps_signed_byte_counts() -> None:
    candidates = [
        {"id": "A", "metrics": {"raw_bytes": {"delta": -1}}, "verdict": "keep"},
        {"id": "B", "metrics": {"raw_bytes": {"delta": 1000}}, "verdict": "skip"},
    ]
    result = {"candidates": candidates, "stopped": False, "next_step": "Review A", "path": "run"}
    assert summary_lines("optimize-delivery", result)[:2] == [
        "A   -1 byte   keep",
        "B   +1,000 bytes   skip",
    ]
