"""The machine contract every command keeps."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from beatwright.model import JsonObject
from beatwright.project import init_project

pytestmark = pytest.mark.integration


def cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "beatwright.cli", *args, "--json"],
        capture_output=True,
        text=True,
        timeout=120,
    )


def envelope(result: subprocess.CompletedProcess[str]) -> JsonObject:
    document = json.loads(result.stderr if result.returncode else result.stdout)
    assert isinstance(document, dict)
    return document


def project(tmp_path: Path, scene: str | None = None) -> Path:
    directory = tmp_path / "project"
    init_project(directory, "Contract", scaffold=True)
    if scene is not None:
        (directory / "scenes" / "main.py").write_text(scene, encoding="utf-8")
    return directory


def test_success_writes_one_document_to_stdout(tmp_path: Path) -> None:
    result = cli("inspect", str(project(tmp_path)))
    assert result.returncode == 0
    document = envelope(result)
    assert document["schema_version"] == 1
    assert document["command"] == "inspect"
    assert document["ok"] is True
    assert isinstance(document["data"], dict)
    assert result.stderr.strip() == ""


def test_a_missing_path_is_not_found(tmp_path: Path) -> None:
    result = cli("inspect", str(tmp_path / "absent"))
    assert result.returncode == 1
    document = envelope(result)
    assert document["ok"] is False
    assert document["error"]["code"] == "not_found"


def test_a_scene_failure_names_its_file_line_and_entry(tmp_path: Path) -> None:
    scene = (
        "from beatwright.author import Scene\n\n"
        "def build(ctx):\n"
        "    return Scene('main', ctx.canvas, ())\n\n"
        "missing_name\n"
    )
    result = cli("scene", "list", str(project(tmp_path, scene)))
    assert result.returncode == 1
    document = envelope(result)
    error = document["error"]
    assert error["code"] == "scene_build_failed"
    assert "scenes/main.py:6" in error["message"]
    detail = error["details"]["scenes.main"]
    assert detail["scene_file"] == "scenes/main.py"
    assert detail["line"] == 6
    assert detail["entry"] == "scenes.main"


def test_missing_media_is_its_own_code(tmp_path: Path) -> None:
    directory = project(tmp_path)
    path = directory / "project.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["media"]["audio_path"] = "media/absent.wav"
    path.write_text(json.dumps(document), encoding="utf-8")
    result = cli("scene", "list", str(directory))
    assert result.returncode == 1
    error = envelope(result)["error"]
    assert error["code"] == "missing_media"
    assert "relink-audio" in error["hint"]


def test_a_stale_write_is_a_conflict(tmp_path: Path) -> None:
    directory = project(tmp_path)
    tempo = tmp_path / "tempo.json"
    tempo.write_text('[{"start_ms": "0", "quarter_ms": "500", "numerator": 4, "denominator": 4}]')
    result = cli("set-tempo", str(directory), f"@{tempo}", "--revision", "99")
    assert result.returncode == 4
    assert envelope(result)["error"]["code"] == "stale_revision"


def test_a_server_announces_the_address_it_bound(tmp_path: Path) -> None:
    directory = project(tmp_path)
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "beatwright.cli",
            "preview",
            str(directory),
            "--trust",
            "--port",
            "0",
            "--json",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        assert process.stdout is not None
        event = json.loads(process.stdout.readline())
        assert event["command"] == "preview"
        assert event["ok"] is True
        assert event["data"]["listening"] is True
        assert event["data"]["url"].startswith("http://127.0.0.1:")
    finally:
        process.terminate()
        process.wait(timeout=30)


def test_the_catalog_describes_every_command_tree(tmp_path: Path) -> None:
    from beatwright.capabilities import parser_catalog
    from beatwright.cli import GROUPS, VISIBLE, build_parser

    catalog = parser_catalog(build_parser(), VISIBLE, GROUPS)
    commands = {item["name"]: item for item in catalog["commands"]}
    assert "timeline" in commands
    assert [item["name"] for item in commands["timeline"]["subcommands"]] == [
        "compile",
        "frame",
        "verify",
    ]
    compile_options = {
        option["dest"]: option for option in commands["timeline"]["subcommands"][0]["options"]
    }
    assert compile_options["revision"]["required"] is True
    assert "choices" in compile_options["revision"]

    from beatwright.imports.rhythm import native_rulesets

    for name in ("init", "rhythm"):
        options = {option["dest"]: option for option in commands[name]["options"]}
        assert options["ruleset"]["choices"] == [item["ruleset"] for item in native_rulesets()]


def test_the_beat_timing_template_compiles_without_media(tmp_path: Path) -> None:
    directory = tmp_path / "beat-timing"
    result = cli("init", str(directory), "--template", "beat-timing")
    assert result.returncode == 0
    listed = cli("scene", "list", str(directory))
    assert listed.returncode == 0, listed.stderr


def test_map_rhythm_refuses_incomplete_input_before_creating_a_project(tmp_path: Path) -> None:
    directory = tmp_path / "map-rhythm"
    result = cli("init", str(directory), "--template", "map-rhythm")
    assert result.returncode != 0
    error = envelope(result)["error"]
    assert error["code"] == "invalid_input"
    assert "--from-osu" in error["message"]
    assert not directory.exists()


def test_native_cancellation_and_request_errors_have_codes() -> None:
    from beatwright.cli import error_response
    from beatwright.runtime.engine import native_module

    native = native_module()
    cancelled = error_response(native.CancelledError("stopped"))
    refused = error_response(native.RequestError("bad plan"))
    assert isinstance(cancelled["error"], dict) and isinstance(refused["error"], dict)
    assert cancelled["error"]["code"] == "internal"
    assert refused["error"]["code"] == "invalid_input"


def test_inspect_lists_missing_media_like_validate(tmp_path: Path) -> None:
    directory = project(tmp_path)
    path = directory / "project.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["media"]["audio_path"] = "media/absent.wav"
    path.write_text(json.dumps(document), encoding="utf-8")
    inspected = cli("inspect", str(directory))
    assert inspected.returncode == 0
    issues = envelope(inspected)["data"]["issues"]
    assert {"kind": "missing_media", "path": "media/absent.wav"} in issues


def test_revision_current_resolves_inside_the_envelope(tmp_path: Path) -> None:
    result = cli("undo", str(tmp_path / "absent"), "--revision", "current")
    assert result.returncode == 1
    assert envelope(result)["error"]["code"] == "not_found"


def test_verbose_detail_goes_to_stderr(tmp_path: Path) -> None:
    directory = project(tmp_path)
    result = subprocess.run(
        [sys.executable, "-m", "beatwright.cli", "inspect", str(directory), "-v"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0
    assert "revision" in result.stdout
    assert result.stderr.lstrip().startswith("{")


def test_check_preflights_the_osu_target_only(tmp_path: Path) -> None:
    directory = project(tmp_path)
    result = cli("build", "video", str(directory), "--output", str(tmp_path / "out"), "--check")
    assert result.returncode == 1
    assert envelope(result)["error"]["code"] == "invalid_input"


def test_check_profile_counts_written_commands_and_expanded_lifetimes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The first sprite lives through 2100 and hands off to the third at that boundary.
    # The last sprite is instantaneous. Its start makes the two bins tie at three.
    source = (
        "[Events]\r\n"
        "//Storyboard Layer 3 (Foreground)\r\n"
        'Sprite,Foreground,Centre,"sb\\first.png",320,240\r\n'
        " F,0,1800,1950,0,1,0\r\n"
        " S,0,1850,1890,1,2\r\n"
        'Sprite,Foreground,Centre,"sb/second.png",320,240\r\n'
        " F,0,2000,2200,1,0\r\n"
        " S,0,2050,2150,1,2\r\n"
        'Sprite,Foreground,Centre,"sb/third.png",320,240\r\n'
        " F,0,2100,2300,1,0\r\n"
        'Sprite,Foreground,Centre,"sb/instant.png",320,240\r\n'
        " F,0,1900,,1\r\n"
        "\r\n"
    ).encode("utf-8-sig")
    (tmp_path / "board.osb").write_bytes(source)
    monkeypatch.chdir(tmp_path)

    result = cli("check", "profile", "board.osb")
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    document = envelope(result)
    assert document["schema_version"] == 1
    assert document["command"] == "profile-delivery"
    assert document["ok"] is True
    assert document["data"] == {
        "source_bytes": len(source),
        "sha256": hashlib.sha256(source).hexdigest(),
        "sprites": 4,
        "commands": 6,
        "segments": 7,
        "peak_sprites": {"value": 2, "at_ms": 2000},
        "peak_live_commands": {"value": 4, "at_ms": 2000},
        "peak_command_starts": {"value": 3, "at_ms": 1000},
    }


def test_check_profile_rejects_a_loop_with_its_source_line(tmp_path: Path) -> None:
    board = tmp_path / "loop.osb"
    board.write_text(
        "[Events]\n"
        "//Storyboard Layer 3 (Foreground)\n"
        'Sprite,Foreground,Centre,"sb/missing.png",320,240\n'
        " F,0,0,100,0,1\n"
        " L,100,2\n"
        "  F,0,0,100,1,0\n",
        encoding="utf-8",
    )

    result = cli("check", "profile", str(board))
    assert result.returncode == 1
    assert result.stdout == ""
    document = envelope(result)
    assert document["schema_version"] == 1
    assert document["command"] == "profile-delivery"
    assert document["ok"] is False
    error = document["error"]
    assert error["code"] == "invalid_input"
    assert "line 5:" in error["message"].lower()


def test_check_profile_reports_a_missing_board(tmp_path: Path) -> None:
    result = cli("check", "profile", str(tmp_path / "absent.osb"))
    assert result.returncode == 1
    assert result.stdout == ""
    document = envelope(result)
    assert document["command"] == "profile-delivery"
    assert document["ok"] is False
    assert document["error"]["code"] == "not_found"


def test_check_save_reports_rewrites_and_exact_track_changes(tmp_path: Path) -> None:
    before = tmp_path / "before.osb"
    after = tmp_path / "after.osb"
    original = (
        b'[Events]\nSprite,Foreground,Centre,"sb/a.png",0,0\n'
        b" F,0,100,100,1,1\n M,0,100,200,1,2,3,4\n"
    )
    saved = (
        '[Events]\r\n// rewrite\r\nSprite,Foreground,Centre,"sb\\a.png",-0,0\r\n'
        " M,0,100,200,1,2,3,4e0\r\n F,0,100,,1\r\n"
    ).encode("utf-8-sig")
    before.write_bytes(original)
    after.write_bytes(saved)
    result = cli("check", "save", str(before), str(after))
    assert result.returncode == 0 and not result.stderr
    doc = envelope(result)
    assert (doc["command"], doc["schema_version"], doc["ok"]) == ("compare-save", 1, True)
    data = doc["data"]
    assert data["equivalent"] is True
    for key, raw in (("before", original), ("after", saved)):
        assert data[key]["sha256"] == hashlib.sha256(raw).hexdigest()
        assert data[key]["source_bytes"] == len(raw)
        assert data[key]["sprites"] == 1 and data[key]["commands"] == 2
    changes = data["changes"]
    assert changes["first_difference"] is None
    assert changes["first_numeric_formatting"]["kind"] == "header_numeric_formatting"
    assert changes["sprites_with_reordered_channels"] == 1
    assert changes["sprites_with_path_formatting_changes"] == 1
    assert changes["commands_with_changed_end_time_omission"] == 1
    assert changes["commands_with_changed_end_value_omission"] == 1
    assert changes["numeric_format_only"] == 1

    # Rounding both endpoints to binary64 would hide this edit.
    after.write_bytes(saved.replace(b"4e0", b"4.00000000000000000001"))
    result = cli("check", "save", str(before), str(after))
    assert result.returncode == 0 and not result.stderr
    data = envelope(result)["data"]
    assert data["equivalent"] is False
    changes = data["changes"]
    movement = next(c for c in changes["by_property"] if c["property"] == "M")
    assert movement == {"property": "M", "changed": 1, "added": 0, "removed": 0}
    first = changes["first_difference"]
    assert (first["kind"], first["sprite"], first["property"], first["command"]) == (
        "command_changed",
        1,
        "M",
        1,
    )
    assert first["before"]["line"] == 4 and first["after"]["line"] == 4
    assert first["after"]["text"].endswith("4.00000000000000000001")
    assert before.read_bytes() == original


def test_check_save_rejects_incomplete_or_unsupported_input(tmp_path: Path) -> None:
    before = tmp_path / "before.osb"
    after = tmp_path / "after.osb"
    before.write_text('[Events]\nSprite,Foreground,Centre,"a",320,240\n F,0,20,,1\n')
    result = cli("check", "save", str(before), str(after))
    assert result.returncode == 1 and not result.stdout
    assert envelope(result)["error"]["code"] == "not_found"

    after.write_text(before.read_text().replace("20", "19") + " L,200,2\n")
    result = cli("check", "save", str(before), str(after))
    assert result.returncode == 1 and not result.stdout
    doc = envelope(result)
    assert doc["command"] == "compare-save" and doc["ok"] is False
    assert doc["error"]["code"] == "invalid_input"
    assert "after, line 4" in doc["error"]["message"].lower()


def test_output_profile_no_op_returns_the_receipt(tmp_path: Path) -> None:
    directory = project(tmp_path)
    profile = '{"width": 1920, "height": 1080}'
    first = cli("set-output-profile", str(directory), "video", profile, "--revision", "0")
    assert first.returncode == 0
    revision = envelope(first)["data"]["revision"]
    second = cli(
        "set-output-profile",
        str(directory),
        "video",
        profile,
        "--revision",
        str(revision),
    )
    assert second.returncode == 0
    data = envelope(second)["data"]
    assert data["unchanged"] is True
    assert data["issues"] == []


def test_budget_returns_measurements_even_above_a_supplied_limit(tmp_path: Path) -> None:
    root = tmp_path / "staged"
    root.mkdir()
    (root / "song.osu").write_bytes(b"map")
    (root / "song.osb").write_bytes(b"board")
    target = tmp_path / "measured.osz"
    response = cli("check", "budget", str(root), "--raw-limit", "7", "--archive", str(target))
    assert response.returncode == 0 and not response.stderr
    doc = envelope(response)
    assert doc["ok"] and doc["command"] == "measure-set"
    data = doc["data"]
    assert isinstance(data, dict)
    assert data["raw"] == {"bytes": 8, "limit_bytes": 7, "margin_bytes": -1}
    assert data["fits"] is False and data["archive"]["bytes"] == target.stat().st_size
    response = cli("check", "budget", str(root), "--archive-limit", "-1")
    assert response.returncode and not response.stdout
    doc = envelope(response)
    error = doc["error"]
    assert isinstance(error, dict) and error["code"] == "invalid_input"


def test_check_render_linear(tmp_path: Path) -> None:
    """Render a sampled frame and keep existing output files intact."""
    from PIL import Image

    folder = tmp_path / "set"
    folder.mkdir()
    board = folder / "flat.osb"
    board.write_bytes(b'[Events]\nSprite,Background,Centre,"dot.png",320,240\n F,0,0,500,1\n')
    Image.new("RGB", (16, 16), (20, 40, 60)).save(folder / "dot.png")
    output = tmp_path / "test.png"
    request = ("check", "render", str(folder), "250", str(output), "--width", "640")
    assert cli(*request).returncode != 0
    result = cli(*request, "--linear")
    assert result.returncode == 0, result.stderr
    report = envelope(result)
    assert report["command"] == "render-delivery"
    assert report["data"] == {"time_ms": 250, "path": str(output.resolve())}
    with Image.open(output) as still:
        assert still.size == (640, 360)
        assert still.getpixel((320, 180)) == (20, 40, 60)
    output.write_bytes(b"preserve")
    assert cli(*request, "--linear").returncode != 0
    assert output.read_bytes() == b"preserve"


def test_check_experiment_returns_a_decision_and_refuses_a_stale_set(tmp_path: Path) -> None:
    """A completed rejection and a stale-input failure have distinct envelopes."""
    from PIL import Image

    stage = tmp_path / "stage"
    stage.mkdir()
    source = stage / "map.osu"
    source.write_bytes(b"[Events]\n")
    packages = [tmp_path / name for name in ("baseline", "candidate")]
    for folder, level in zip(packages, (128, 129), strict=True):
        (folder / "sb").mkdir(parents=True)
        Image.new("L", (4, 4), level).save(folder / "sb/test.png")
        (folder / "map.osb").write_bytes(
            b'[Events]\nSprite,Background,Centre,"sb/test.png",320,240\n F,0,0,100,1\n'
        )
    scan = envelope(cli("check", "budget", str(stage), "--delivery", str(packages[0])))
    approval = scan["data"]["content_sha256"]
    plan = tmp_path / "brief.json"
    plan.write_text(
        json.dumps(
            {
                "version": 1,
                "width": 640,
                "reference_sha256": approval,
                "change": "Change the line art",
                "cues": [{"id": "downbeat", "times_ms": [0], "max_pixels": 0}],
            }
        )
    )
    args = ("check", "experiment", str(stage), str(packages[0]), str(packages[1]), str(plan))
    output = tmp_path / "first"
    result = cli(*args, str(output))
    assert result.returncode == 0, result.stderr
    document = envelope(result)
    assert document["command"] == "delivery-experiment"
    assert document["ok"] is True
    assert document["data"]["verdict"] == "reject"
    assert document["data"]["failed_cues"] == ["downbeat"]
    assert (output / "index.html").is_file()
    stored = json.loads((output / "report.json").read_text())
    assert stored["baseline"]["set"]["content_sha256"] == approval
    source.write_bytes(b"changed")
    stale = cli(*args, str(tmp_path / "second"))
    assert stale.returncode != 0
    assert envelope(stale)["error"]["code"] == "invalid_input"
    assert not (tmp_path / "second").exists()


def test_rhythm_read_and_custom_scene_choose_the_same_archive_member(tmp_path: Path) -> None:
    import zipfile

    source = tmp_path / "map.osz"
    path = "keys/4K.osu"
    with zipfile.ZipFile(source, "w") as stream:
        stream.writestr("first.osu", "osu file format v14\n[HitObjects]\n")
        stream.writestr(
            path,
            """osu file format v14
[General]
Mode:3
[Difficulty]
CircleSize:4
[TimingPoints]
0,500,4,1,0,100,1,0
[HitObjects]
64,192,500,128,0,2000:0:0:0:0:
320,192,2000,1,4
448,192,2000,1,2
""",
        )
    window = ("--start-ms", "1000", "--end-ms", "2010")
    flags = ("--difficulty", path, *window)
    read = cli("rhythm", str(source), *flags)
    assert read.returncode == 0, read.stderr
    data = envelope(read)["data"]
    assert data["difficulty"] == path
    assert data["counts"] == {"attacks": 2, "chords": 1, "sustains": 1, "releases": 1}
    assert list(tmp_path.iterdir()) == [source]
    project_dir = tmp_path / "custom"
    created = cli("init", str(project_dir), "--from-osu", str(source), *flags)
    assert created.returncode == 0, created.stderr
    assert not envelope(created)["data"].get("timeline_build")
    assert json.loads((project_dir / "data/phrase.json").read_text()) == data["phrase"]
    failed = cli(
        "init",
        str(tmp_path / "absent"),
        "--from-osu",
        str(source),
        "--difficulty",
        "4K.osu",
        *window,
    )
    assert envelope(failed)["error"]["code"] == "invalid_input"
    assert not (tmp_path / "absent").exists()
    assert "keys/4K.osu" in failed.stderr


def test_rhythm_allows_silence_and_reports_invalid_windows(tmp_path: Path) -> None:
    source = tmp_path / "quiet.osu"
    source.write_text("osu file format v14\n[HitObjects]\n")
    result = cli("rhythm", str(source), "--start-ms", "1", "--end-ms", "10")
    assert envelope(result)["data"]["phrase"]["attacks"] == []
    failure = cli("rhythm", str(source), "--start-ms", "10", "--end-ms", "10")
    assert failure.returncode == 1 and not failure.stdout
    assert envelope(failure)["error"]["code"] == "invalid_input"


def test_taiko_report_separates_earlier_roll_ticks_and_swell_quota(tmp_path: Path) -> None:
    source = tmp_path / "taiko.osu"
    source.write_text("""osu file format v14
[General]
Mode:1
[Difficulty]
SliderMultiplier:1
[TimingPoints]
0,500,4,2,1,80,1,0
[HitObjects]
64,192,2000,2,4,L|264:192,2,200,0|0|0
256,192,4250,8,0,5250
""")
    result = cli("rhythm", str(source), "--start-ms", "3900", "--end-ms", "5300")
    assert result.returncode == 0, result.stderr
    data = envelope(result)["data"]
    assert data["counts"] == {
        "attacks": 1,
        "sustains": 2,
        "releases": 2,
        "chords": 0,
        "subdivisions": 1,
    }
    phrase = data["phrase"]
    assert phrase["ruleset"] == "taiko"
    assert phrase["attacks"][0]["drum"]["required_hits"] == 8
    assert phrase["carry_in"][0]["drum"]["strong"]
    assert phrase["subdivisions"] == [
        {"kind": "roll_tick", "index": 16, "parent_id": 0, "time_ms": 4000}
    ]


def test_catch_report_keeps_a_shower_separate_from_bananas(tmp_path: Path) -> None:
    source = tmp_path / "catch.osu"
    source.write_text("""osu file format v14
[General]
Mode:2
[HitObjects]
256,192,1000,8,0,1400
256,192,1400,1,4
""")
    result = cli("rhythm", str(source), "--start-ms", "1200", "--end-ms", "1500")
    assert result.returncode == 0, result.stderr
    data = envelope(result)["data"]
    assert data["counts"] == {
        "attacks": 1,
        "sustains": 1,
        "releases": 1,
        "chords": 0,
        "subdivisions": 3,
    }
    phrase = data["phrase"]
    assert phrase["ruleset"] == "catch"
    assert phrase["carry_in"][0]["kind"] == "shower"
    assert phrase["attacks"][0]["kind"] == "fruit"
    assert phrase["subdivisions"][-1] == {
        "kind": "banana",
        "index": 4,
        "parent_id": 0,
        "time_ms": 1400,
    }


def test_catalog_pin_and_export_review_without_project_writes(tmp_path: Path) -> None:
    catalog = envelope(cli("capabilities"))["data"]
    modes = catalog["rulesets"]
    assert [(item["mode"], item["ruleset"]) for item in modes] == [
        (0, "osu"),
        (1, "taiko"),
        (2, "catch"),
        (3, "mania"),
    ]
    assert modes[1]["subdivisions"] == ["roll_tick"]
    assert all(
        item["map_rhythm"] == {"starter": "map-rhythm", "requires_attack": False} for item in modes
    )
    assert modes[3]["columns"] and all(not item["conversion"] for item in modes)
    chart = tmp_path / "map" / "notes.osu"
    chart.parent.mkdir()
    header = "osu file format v14\n[TimingPoints]\n0,500,4,2,1,80,1,0\n[HitObjects]\n"
    note = "64,192,350,1,0\n"
    chart.write_text(header + note)
    project_dir = tmp_path / "project"
    init = (
        "init",
        str(project_dir),
        "--from-osu",
        str(chart),
        "--start-ms",
        "0",
        "--end-ms",
        "900",
        "--ruleset",
    )
    mismatch = cli(*init, "taiko")
    assert envelope(mismatch)["error"]["code"] == "invalid_input" and not project_dir.exists()
    created = cli(*init, "osu")
    assert created.returncode == 0, created.stderr
    edit = project_dir / "data/phrase.json"
    notes = json.loads(edit.read_text())
    notes["attacks"][0]["sound"] = 8
    edit.write_text(json.dumps(notes))
    chart.write_text(header + "64,192,100,1,2\n" + note)
    args = ("refresh-rhythm", str(project_dir), str(chart))
    preview = envelope(cli(*args))["data"]
    assert preview["clean"] and preview["renumbered"] == 1 and len(preview["edits"]) == 1
    target = tmp_path / "review"
    accept = (*args, "--output", str(target), "--accept", preview["review_sha256"])
    exported = cli(*accept)
    assert exported.returncode == 0, exported.stderr
    assert envelope(exported)["data"]["output"] == str(target)
    assert [
        n["sound"] for n in json.loads((target / "data/phrase.json").read_text())["attacks"]
    ] == [2, 8]
    assert (
        json.loads((target / "sources/rhythm.json").read_text())["phrase"]["attacks"][1]["sound"]
        == 0
    )
    assert json.loads(edit.read_text()) == notes
    assert envelope(cli(*accept))["error"]["code"] == "invalid_input"
    again = envelope(cli("refresh-rhythm", str(target), str(chart)))["data"]
    assert again["clean"] and not again["inserted"] and len(again["edits"]) == 1
    notes["attacks"][0]["sound"] = 4
    edit.write_text(json.dumps(notes))
    assert "review has changed" in cli(*accept).stderr
    chart.write_text(header + note.replace("350", "370"))
    blocked = envelope(cli(*args))["data"]
    assert not blocked["clean"] and len(blocked["possible_moves"]) == 1


def test_import_art_groups_repeated_options_into_one_revision(tmp_path: Path) -> None:
    from PIL import Image

    folder = str(project(tmp_path))
    source = tmp_path / "my cover.png"
    Image.new("RGB", (20, 15)).save(source)
    command = ("import-art", folder, "one", str(source), "--revision", "0")
    bad = cli(*command, "--also", "one", str(source))
    assert envelope(bad)["error"]["code"] == "invalid_input"
    result = cli(*command, "--also", "two", str(source), "--also", "three", str(source))
    assert result.returncode == 0, result.stderr
    data = envelope(result)["data"]
    assert data["revision"] == 1
    assert [record["id"] for record in data["assets"]] == ["one", "two", "three"]
    assert cli("undo", folder, "--revision", "1").returncode == 0
    assert envelope(cli("list-assets", folder))["data"]["assets"] == []
    single = envelope(cli("import-art", folder, "one", str(source), "--revision", "2"))["data"]
    assert single["asset"]["id"] == "one"
    assert "assets" not in single


def test_alignment_is_explicit_and_status_works_without_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    result = cli("lyric", "status", "ja", "--verify")
    assert result.returncode == 0 and not result.stderr
    status = envelope(result)
    assert status["command"] == "alignment-status"
    assert status["data"]["download_bytes"] == 254428753
    assert status["data"]["ready"] is False
    assert not (tmp_path / "beatwright").exists()
    result = cli("lyric", "setup", "ja", "--offline")
    assert result.returncode and "Offline" in envelope(result)["error"]["message"]
    sheet = tmp_path / "sheet.txt"
    sheet.write_text("private text")
    result = cli(
        "lyric", "align", str(project(tmp_path)), str(sheet), "--language", "en", "--revision", "1"
    )
    assert result.returncode and envelope(result)["error"]["code"] == "stale_revision"
    assert "private text" not in result.stderr
    result = cli(
        "lyric",
        "align",
        str(tmp_path / "project"),
        str(sheet),
        "--language",
        "en",
        "--revision",
        "0",
        "--install",
        "--output",
        str(sheet),
    )
    assert result.returncode and "already exists" in envelope(result)["error"]["message"]
    assert sheet.read_text() == "private text"
