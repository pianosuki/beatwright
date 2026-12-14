"""Run the agent guide's CLI tasks against a checkout or an installed wheel.

Each task pairs a prompt with the guide's command sequence. Checks cover
artifacts, exit codes, command counts, expected failures and measurements
that require client evidence.
"""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from hashlib import sha256
from itertools import pairwise
from pathlib import Path
from traceback import format_exc
from typing import Any, Self
from zipfile import ZipFile

from PIL import Image


@dataclass
class Run:
    """One task's work directory and its command history."""

    work: Path
    turns: int = 0

    def cli(self: Self, *args: str | int | Path) -> subprocess.CompletedProcess[str]:
        """Run one command and count it as a turn."""
        self.turns += 1
        return subprocess.run(
            [sys.executable, "-m", "beatwright.cli", *map(str, args), "--json"],
            cwd=self.work,
            capture_output=True,
            text=True,
            timeout=300,
        )

    def document(self: Self, result: subprocess.CompletedProcess[str]) -> dict[str, Any]:
        """Read the envelope from the stream that carries it."""
        stream = result.stdout if result.returncode in (0, 3) else result.stderr
        return json.loads(stream)

    def require(
        self: Self, *args: str | int | Path, exit_code: int = 0, code: str = ""
    ) -> dict[str, Any]:
        """Read a payload only when the exit status and JSON envelope agree."""
        result = self.cli(*args)
        try:
            envelope = self.document(result)
        except ValueError:
            envelope = {}
        if isinstance(envelope, dict) and result.returncode == exit_code:
            payload = envelope.get("error" if code else "data")
            if (
                isinstance(payload, dict)
                and envelope.get("ok") is (not code)
                and (not code or (not result.stdout and payload.get("code") == code))
            ):
                return payload
        expected = f"exit {exit_code}" + (f" with {code}" if code else " with a JSON result")
        cli = shlex.join(["beatwright", *map(str, args), "--json"])
        raise ValueError(
            f"{cli}: expected {expected}, got exit {result.returncode}\n"
            f"stdout: {result.stdout.strip()}\nstderr: {result.stderr.strip()}"
        )


@dataclass
class Task:
    """An agent prompt and its checks."""

    name: str
    prompt: str
    run: Callable[[Run], list[tuple[str, bool, str]]]
    checks: list[tuple[str, bool, str]] = field(default_factory=list)


def first_scene(run: Run) -> list[tuple[str, bool, str]]:
    """Use the generated scene and change one property without losing its motion."""
    project = run.work / "first-scene"
    init = run.cli("init", project, "--name", "First scene")
    if init.returncode:
        return [("create scene", False, init.stderr)]
    source = project / "scenes/main.py"
    before = run.cli("scene", "inspect", project, "main", "--time-ms", 0)
    if before.returncode:
        return [("read opening", False, before.stderr)]
    source.write_text(
        source.read_text(encoding="utf-8").replace("#4488ff", "#ff8844"), encoding="utf-8"
    )
    after = run.cli("scene", "inspect", project, "main", "--time-ms", 1000)
    if after.returncode:
        return [("read edited scene", False, after.stderr)]
    poses = [
        [
            (r["center_x"], r["center_y"], r["fill"])
            for r in run.document(result)["data"]["frame"]["drawables"]
        ]
        for result in (before, after)
    ]
    still = run.cli("render-still", project, 1000, run.work / "still.svg")
    return [
        (
            "the rectangle reaches the center in the new color",
            poses == [[(380, 270, "#4488ff")], [(480, 270, "#ff8844")]],
            str(poses),
        ),
        (
            "still is 960x540",
            still.returncode == 0
            and run.document(still)["data"]["width"] == 960
            and run.document(still)["data"]["height"] == 540,
            f"exit {still.returncode}",
        ),
    ]


def import_art(run: Run) -> list[tuple[str, bool, str]]:
    """Import two files with one revision and undo both registrations together."""
    project = run.work / "art"
    init = run.cli("init", project)
    if init.returncode:
        return [("create art project", False, init.stderr)]
    revision = run.document(init)["data"]["revision"]
    cover, logo = run.work / "cover photo.jpg", run.work / "logo.png"
    Image.new("RGB", (16, 12), "white").save(cover)
    Image.new("RGBA", (8, 8), "orange").save(logo)
    added = run.cli(
        "import", "art", project, "cover", cover, "--also", "logo", logo, "--revision", revision
    )
    if added.returncode:
        return [("import artwork", False, added.stderr)]
    receipt = run.document(added)["data"]
    ids = [item["id"] for item in receipt["assets"]]
    undone = run.cli("undo", project, "--revision", receipt["revision"])
    if undone.returncode:
        return [("undo import", False, undone.stderr)]
    listed = run.cli("list-assets", project)
    return [
        (
            "one edit for both IDs",
            ids == ["cover", "logo"] and receipt["revision"] == revision + 1,
            str(ids),
        ),
        (
            "one undo removed both IDs",
            listed.returncode == 0 and run.document(listed)["data"]["assets"] == [],
            listed.stderr,
        ),
    ]


def beat_timing(run: Run) -> list[tuple[str, bool, str]]:
    """Check the generated bars across a revisioned tempo change without media."""
    project = run.work / "timing"
    init = run.cli("init", project, "--template", "beat-timing")
    if init.returncode:
        return [("create beat timing", False, init.stderr)]
    revision = run.document(init)["data"]["revision"]
    tempos = [
        {"start_ms": 0, "quarter_ms": 400},
        {"start_ms": 1600, "quarter_ms": 300},
    ]
    updated = run.cli("project", "tempo", project, json.dumps(tempos), "--revision", revision)
    if updated.returncode:
        return [("set tempo from init revision", False, updated.stderr)]
    sampled = run.cli("scene", "inspect", project, "main", "--time-ms", 1600)
    if sampled.returncode:
        return [("sample beat timing", False, sampled.stderr)]
    result = run.document(sampled)["data"]
    windows = [row["exact_window"] for row in result["scene"]["drawables"]]
    beats = (0, 400, 800, 1200, 1600, 1900, 2200, 2500, 2800)
    expected = [
        {
            "start": {"numerator": str(start), "denominator": "1"},
            "end": {"numerator": str(end), "denominator": "1"},
        }
        for start, end in pairwise(beats)
    ]
    active = [row["id"] for row in result["frame"]["drawables"]]
    return [
        ("eight one-beat windows follow both tempos", windows == expected, str(windows)),
        ("one bar at the tempo boundary", active == ["bar-4"], str(active)),
    ]


def _map_rhythm_delivery(
    run: Run,
    source: Path,
    phrase: dict[str, Any],
    filename: str,
    checkpoints: dict[int, float],
) -> list[tuple[str, bool, str]]:
    """Compare saved cues and read pulse opacity from the direct storyboard."""
    from beatwright.targets.osu.readback import _active_texture, read_osb

    project = run.work / "shot"
    init = run.cli(
        "init",
        project,
        "--from-osu",
        source,
        "--template",
        "map-rhythm",
        "--start-ms",
        phrase["start_ms"],
        "--end-ms",
        phrase["end_ms"],
    )
    if init.returncode:
        return [("create map rhythm", False, init.stderr)]
    captured = json.loads((project / "data/phrase.json").read_text(encoding="utf-8"))
    checks = [("capture matches rhythm report", captured == phrase, str(captured))]
    output = run.work / "board"
    built = run.cli("build", "osu", project, "--output", output, "--direct-only")
    if built.returncode:
        return [*checks, ("export map rhythm", False, built.stderr)]
    board = output / filename
    checks.append(("map filename", board.is_file(), str(board)))
    if not board.is_file():
        return checks
    try:
        sprites = read_osb(board)
    except (OSError, ValueError) as error:
        return [*checks, ("read map storyboard", False, str(error))]
    opacities = {
        ms: [active[1] for sprite in sprites if (active := _active_texture(sprite, ms))]
        for ms in checkpoints
    }
    checks.append(
        (
            "one fading pulse per attack and silence at rest",
            all(
                len(opacities[ms]) == 1 and abs(opacities[ms][0] - opacity) < 1e-6
                if opacity
                else not opacities[ms]
                for ms, opacity in checkpoints.items()
            ),
            str(opacities),
        )
    )
    return checks


def taiko_phrase(run: Run) -> list[tuple[str, bool, str]]:
    """Keep fractional roll ticks and swell quota out of the attack pulses."""
    source = run.work / "source" / "drums.osu"
    source.parent.mkdir()
    source.write_text(
        """osu file format v14
[General]
Mode:1
[Difficulty]
SliderMultiplier:1.4
SliderTickRate:3
[Metadata]
Title:Skin
Artist:Test
Creator:Mapper
Version:Drums
[TimingPoints]
0,468.75,4,2,0,80,1,0
[HitObjects]
64,192,135,1,0
110,190,200,2,4,B|160:150|200:190,1,140.1,8|0
320,192,710,1,6
256,192,860,8,0,1250
""",
        encoding="utf-8",
    )
    flags = ("--start-ms", 100, "--end-ms", 1300)
    read = run.cli("rhythm", source, *flags)
    if read.returncode:
        return [("read taiko", False, read.stderr)]
    phrase = run.document(read)["data"]["phrase"]
    heads = phrase["attacks"]
    checks = [
        (
            "four attacks, four ticks and one swell quota",
            [n["kind"] for n in heads] == ["hit", "roll", "hit", "swell"]
            and heads[1]["end_ms"] == 669
            and heads[1]["drum"]["strong"]
            and heads[2]["drum"]["side"] == "rim"
            and heads[3]["drum"]["required_hits"] == 3
            and [c["time_ms"] for c in phrase["subdivisions"]] == [200, 356.25, 512.5, 668.75],
            str(phrase),
        )
    ]
    checks.extend(
        _map_rhythm_delivery(
            run,
            source,
            phrase,
            "Test - Skin (Mapper).osb",
            {
                100: 0,
                135: 1,
                199: 1 / 65,
                200: 1,
                260: 0.5,
                320: 0,
                356: 0,
                357: 0,
                512: 0,
                513: 0,
                668: 0,
                669: 0,
                710: 1,
                860: 1,
                980: 0,
                1250: 0,
            },
        )
    )
    return checks


def catch_phrase(run: Run) -> list[tuple[str, bool, str]]:
    """Open during a stream, then keep shower children out of the attack count."""
    source = run.work / "source" / "wing.osu"
    source.parent.mkdir()
    source.write_text(
        """osu file format v14
[General]
Mode:2
[Difficulty]
SliderMultiplier:1
[Metadata]
Title:Wings
Artist:Test
Creator:Mapper
Version:Catch
[TimingPoints]
0,500,4,2,0,80,1,0
[HitObjects]
64,192,1000,2,4,L|264:192,1,150,8|0
256,192,1800,8,0,2250
""",
        encoding="utf-8",
    )
    flags = ("--start-ms", 1220, "--end-ms", 2320)
    read = run.cli("rhythm", source, *flags)
    if read.returncode:
        return [("read catch", False, read.stderr)]
    phrase = run.document(read)["data"]["phrase"]
    children = phrase["subdivisions"]
    checks = [
        (
            "carried stream and a single shower onset",
            [n["kind"] for n in phrase["attacks"]] == ["shower"]
            and phrase["carry_in"][0]["sound"] == 8
            and children[0] == {"kind": "tiny_droplet", "time_ms": 1250, "parent_id": 0, "index": 4}
            and [c["time_ms"] for c in children if c["kind"] == "droplet"] == [1500]
            and [c["time_ms"] for c in children if c["kind"] == "tail_fruit"] == [1750]
            and sum(c["kind"] == "banana" for c in children) == 9,
            str(phrase),
        )
    ]
    checks.extend(
        _map_rhythm_delivery(
            run,
            source,
            phrase,
            "Test - Wings (Mapper).osb",
            {1220: 0, 1250: 0, 1500: 0, 1750: 0, 1800: 1, 1860: 0.5, 1920: 0, 2025: 0, 2250: 0},
        )
    )
    return checks


def mania_phrase(run: Run) -> list[tuple[str, bool, str]]:
    """Carry a hold into the shot and pulse once for the chord on its release."""
    source = run.work / "source" / "keys.osu"
    source.parent.mkdir()
    source.write_text(
        """osu file format v14
[General]
Mode:3
[Difficulty]
CircleSize:4
[Metadata]
Title: Wings
Artist: Test
Creator: Mapper
Version: Four
[TimingPoints]
0,500,4,2,1,80,1,0
[HitObjects]
64,192,500,128,0,1200:0:0:0:0:
320,192,1200,1,8
192,192,1200,128,0,1550:0:0:0:0:
448,192,1600,1,0
""",
        encoding="utf-8",
    )
    flags = ("--start-ms", 1000, "--end-ms", 1600)
    read = run.cli("rhythm", source, *flags)
    if read.returncode:
        return [("read keyboard phrase", False, read.stderr)]
    report = run.document(read)["data"]
    data = report["phrase"]
    checks = [
        (
            "one chord and two releases",
            report["counts"] == {"attacks": 2, "chords": 1, "sustains": 2, "releases": 2}
            and [h["column"] for h in data["attacks"]] == [2, 1]
            and [h["end_ms"] for h in data["carry_in"]] == [1200],
            str(report),
        )
    ]
    checks.extend(
        _map_rhythm_delivery(
            run,
            source,
            data,
            "Test - Wings (Mapper).osb",
            {1000: 0, 1199: 0, 1200: 1, 1260: 0.5, 1320: 0, 1550: 0, 1600: 0},
        )
    )
    return checks


def map_rhythm(run: Run) -> list[tuple[str, bool, str]]:
    """Pulse on a slider head and circle inside a half-open song window."""
    source = run.work / "song" / "phrase.osu"
    source.parent.mkdir()
    source.write_text(
        """osu file format v14
[General]
Mode: 0
[Metadata]
Artist: Test
Title: Tide
Creator: Mapper
Version: Pulse
[Difficulty]
SliderMultiplier:1
[TimingPoints]
0,500,4,2,1,80,1,0
900,-50,4,2,1,80,0,0
[HitObjects]
80,80,900,1,0
100,100,1000,2,0,L|200:100,2,100,8|2|4
250,200,1555,1,4
220,170,1700,1,0
""",
        encoding="utf-8",
    )
    read = run.cli("rhythm", source, "--start-ms", 1000, "--end-ms", 1700)
    if read.returncode:
        return [("read standard phrase", False, read.stderr)]
    phrase = run.document(read)["data"]["phrase"]
    heads = phrase["attacks"]
    checks = [
        (
            "only active attacks inside the window",
            heads
            == [
                {
                    "time_ms": 1000,
                    "kind": "slider",
                    "sv": 2,
                    "sound": 8,
                    "end_ms": 1500,
                    "column": None,
                    "source_id": 1,
                },
                {
                    "time_ms": 1555,
                    "kind": "circle",
                    "sv": None,
                    "sound": 4,
                    "end_ms": None,
                    "column": None,
                    "source_id": 2,
                },
            ],
            str(heads),
        )
    ]
    checks.extend(
        _map_rhythm_delivery(
            run,
            source,
            phrase,
            "Test - Tide (Mapper).osb",
            {999: 0, 1000: 1, 1060: 0.5, 1120: 0, 1250: 0, 1500: 0, 1555: 1, 1675: 0, 1700: 0},
        )
    )
    return checks


def doctor_gate(run: Run) -> list[tuple[str, bool, str]]:
    """Read the readiness fields required by the agent guide."""
    result = run.cli("doctor")
    checks = run.document(result)["data"]["checks"]
    ready = checks["ready"]
    return [
        ("doctor exits 0", result.returncode == 0, f"exit {result.returncode}"),
        ("render readiness is reported", isinstance(ready["render"], bool), repr(ready)),
        ("video readiness is reported", isinstance(ready["video"], bool), repr(ready)),
    ]


def stale_write(run: Run) -> list[tuple[str, bool, str]]:
    """Check that a write with an old revision is refused before any merge."""
    project = run.work / "project"
    run.cli("init", project, "--name", "Before")
    run.cli("set-settings", project, '{"name":"After"}', "--revision", "0")
    result = run.cli("set-settings", project, '{"name":"Again"}', "--revision", "0")
    error = run.document(result)["error"]
    return [
        ("exit is a conflict", result.returncode == 4, f"exit {result.returncode}"),
        ("code is stale_revision", error["code"] == "stale_revision", error["code"]),
    ]


def timeline_reader(run: Run) -> list[tuple[str, bool, str]]:
    """Recover a project edit and repeat the frame checks on a replacement timeline."""
    checks: list[tuple[str, bool, str]] = []
    project, timeline = run.work / "project", run.work / "project/timeline"
    source = project / "scenes/main.py"
    delivery = run.work / "playback"

    command = run.require

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append((name, ok, detail))

    try:
        from beatwright.frames import TimelineChangedError, TimelineReader, open_timeline

        def sample(label: str, reader: TimelineReader, pin: str, midpoint: float) -> None:
            check(
                f"{label} reader pin",
                reader.manifest_sha256 == pin,
                f"expected {pin}, got {reader.manifest_sha256}",
            )
            for time, flags, opacity in (
                (0, (0,), 0.25),
                (Fraction(125, 2), (0, "--index", 1, "--fps", 16), midpoint),
                (125, (125,), None),
            ):
                frame = reader.sample(time)
                cli_frame = command("timeline", "frame", timeline, *flags)
                actual = [row["opacity"] for row in frame["drawables"]]
                expected = [] if opacity is None else [opacity]
                detail = f"expected opacities {expected}, got {actual}"
                if frame != cli_frame:
                    detail += f"; reader frame {frame!r}; CLI frame {cli_frame!r}"
                check(
                    f"{label} frame at {time} ms",
                    actual == expected and frame == cli_frame,
                    detail,
                )

        initial = command("init", project, "--name", "Reader")
        art = run.work / "dot.png"
        Image.new("RGBA", (4, 4), "orange").save(art)
        imported = command("import", "art", project, "dot", art, "--revision", initial["revision"])
        scene = """\
from beatwright.author import BuildContext, Image, Scene, Timeline, Transform, at_ms, tween

def build(ctx: BuildContext) -> Scene:
    return Scene("main", ctx.canvas, ())

def build_timeline(ctx: BuildContext) -> Timeline:
    start, end = at_ms(0), at_ms(125)
    dot = Image("dot", (start, end), 4.5, 4.5, ctx.asset("dot"),
                transform=Transform((24, 24)), opacity=tween(start, end, 0.25, {end_opacity}))
    return Timeline(ctx.canvas, (dot,))
"""
        source.write_text(scene.format(end_opacity=0.75), encoding="utf-8")
        configured = command(
            "project", "timeline", project, "scenes.main", "--revision", imported["revision"]
        )
        first = command("timeline", "compile", project, "--revision", configured["revision"])
        old_pin = first["timeline_sha256"]
        previous = run.work / "previous"
        command("build", "playback", project, "--output", previous, "--fps", 16)
        original = command("check", "playback", project, previous, "--at-ms", 62)
        check(
            "original playback midpoint",
            original["sample"]["sample_ms"] == 62.5
            and original["sample"]["drawables"][0]["opacity"] == 0.5,
            str(original["sample"]),
        )

        with open_timeline(timeline, expected_sha256=old_pin) as reader:
            sample("original", reader, old_pin, 0.5)
            revision = command("inspect", project)["project"]["revision"]
            other = command(
                "project", "name", project, '{"name":"Other writer"}', "--revision", revision
            )
            edit = ("project", "snap", project, '{"snap_divisor":8}', "--revision")
            conflict = command(*edit, revision, exit_code=4, code="stale_revision")
            check("stale write refused", True, str(conflict))
            current = command("inspect", project)["project"]
            check(
                "failed write preserved the other writer's revision and settings",
                current["revision"] == other["revision"] == revision + 1
                and current["name"] == "Other writer"
                and current["settings"]["snap_divisor"] == initial["settings"]["snap_divisor"],
                f"revision {current['revision']}, name {current['name']!r}, settings {current['settings']}",
            )
            retry = command(*edit, current["revision"])
            recovered = command("inspect", project)
            state = recovered["project"]
            check(
                "retry preserved both edits",
                state["revision"] == retry["revision"] == current["revision"] + 1
                and state["name"] == "Other writer"
                and state["settings"]["snap_divisor"] == 8,
                f"revision {state['revision']}, name {state['name']!r}, settings {state['settings']}",
            )
            check(
                "timeline current before source edit",
                recovered["timeline"]["stale"] is False,
                str(recovered["timeline"]),
            )
            source.write_text(scene.format(end_opacity=1.0), encoding="utf-8")
            stale = command("inspect", project)
            check(
                "source edit made the registered timeline stale",
                stale["project"]["revision"] == state["revision"]
                and stale["timeline"]["sha256"] == old_pin
                and stale["timeline"]["stale"] is True,
                str(stale["timeline"]),
            )
            build = (
                "build",
                "playback",
                project,
                "--output",
                delivery,
                "--fps",
                16,
                "--timeline",
                timeline,
                "--timeline-sha256",
            )
            refused = command(*build, old_pin, exit_code=1, code="stale_timeline")
            check("stale delivery refused", not delivery.exists(), str(refused))
            outdated = command(
                "check", "playback", project, previous, exit_code=1, code="stale_timeline"
            )
            check("stale playback refused", True, str(outdated))

            new = command(
                "timeline", "compile", project, "--revision", stale["project"]["revision"]
            )
            new_pin = new["timeline_sha256"]
            check("replacement has a new pin", new_pin != old_pin, f"{old_pin} -> {new_pin}")
            try:
                reader.sample(0)
            except TimelineChangedError as error:
                check("original reader refuses replacement", True, str(error))
            else:
                check(
                    "original reader refuses replacement",
                    False,
                    f"sample returned after publishing {new_pin}",
                )

        with open_timeline(timeline, expected_sha256=new_pin) as reader:
            sample("replacement", reader, new_pin, 0.625)
        mismatch = command(
            "check", "playback", project, previous, exit_code=1, code="invalid_input"
        )
        check(
            "prior playback no longer matches",
            "does not match" in mismatch["message"],
            str(mismatch),
        )
        built = command(*build, new_pin)
        check("replacement delivers playback", (delivery / "manifest.json").is_file(), str(built))
        checked = command("check", "playback", project, delivery, "--at-ms", 62)
        check(
            "replacement playback midpoint",
            checked["verified"]
            and checked["timeline_manifest_sha256"] == new_pin
            and checked["sample"]["sample_ms"] == 62.5
            and checked["sample"]["drawables"][0]["opacity"] == 0.625,
            str(checked["sample"]),
        )
    except Exception:
        check("complete timeline recovery", False, format_exc())
    return checks


def missing_media(run: Run) -> list[tuple[str, bool, str]]:
    """Check that a moved recording gets a media fault and a repair hint."""
    project = run.work / "project"
    run.cli("init", project, "--name", "Media")
    path = project / "project.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["media"]["audio_path"] = "media/absent.wav"
    path.write_text(json.dumps(document), encoding="utf-8")
    result = run.cli("scene", "list", project)
    error = run.document(result)["error"]
    return [
        ("code is missing_media", error["code"] == "missing_media", error["code"]),
        ("hint names the repair", "relink-audio" in (error.get("hint") or ""), str(error)),
    ]


def scene_error(run: Run) -> list[tuple[str, bool, str]]:
    """Check that a Python fault names only the source file and line."""
    project = run.work / "project"
    run.cli("init", project, "--name", "Broken")
    (project / "scenes" / "main.py").write_text(
        "from beatwright.author import Scene\n\n"
        "def build(ctx):\n"
        "    return Scene('main', ctx.canvas, ())\n\n"
        "missing_name\n",
        encoding="utf-8",
    )
    result = run.cli("scene", "list", project)
    error = run.document(result)["error"]
    detail = error["details"]["scenes.main"]
    return [
        ("code is scene_build_failed", error["code"] == "scene_build_failed", error["code"]),
        ("message names file and line", "scenes/main.py:6" in error["message"], error["message"]),
        ("details carry the line", detail.get("line") == 6, str(detail)),
    ]


def plan_verdict(run: Run) -> list[tuple[str, bool, str]]:
    """A simple scene plans cleanly for osu!."""
    project = run.work / "project"
    run.cli("init", project, "--name", "Plan")
    result = run.cli("plan", project, "--target", "osu")
    data = run.document(result)["data"]
    return [
        ("plan exits 0", result.returncode == 0, f"exit {result.returncode}"),
        ("plan is ready", data["ready"] is True, json.dumps(data)[:200]),
    ]


def readiness(run: Run) -> list[tuple[str, bool, str]]:
    """The server announces the address it bound before it blocks."""
    project = run.work / "project"
    run.cli("init", project, "--name", "Serve")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "beatwright.cli",
            "preview",
            str(project),
            "--trust",
            "--port",
            "0",
            "--json",
        ],
        cwd=run.work,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    run.turns += 1
    try:
        assert process.stdout is not None
        event = json.loads(process.stdout.readline())
        url = event["data"]["url"]
        return [
            ("event is ok", event["ok"] is True, json.dumps(event)),
            ("url is loopback", url.startswith("http://127.0.0.1:"), url),
        ]
    finally:
        process.terminate()
        process.wait(timeout=30)


@dataclass(frozen=True)
class _Camera:
    eye: tuple[float, float, float]
    right: tuple[float, float, float] = (1, 0, 0)
    vertical: tuple[float, float, float] = (0, 1, 0)
    forward: tuple[float, float, float] = (0, 0, 1)
    focal: float = 600
    near: float = 0.25
    orthographic: bool = False


def _lattice(folder: Path, *, compact: bool, pulse: bool) -> None:
    """Pan over a far grid and a rail passing through the near plane."""
    from PIL import Image

    from beatwright.targets.osu.beams import Beam, BeamProjector
    from beatwright.targets.osu.stream import sprite_stream
    from beatwright.targets.osu.visits import Collector, SpriteFormat

    (folder / "sb").mkdir(parents=True)
    Image.new("L", (4, 4), 255).save(folder / "sb/line.png")
    lens = BeamProjector(texture=1, reference_scale=30, weights=(0.5, 3))
    lines: list[Beam] = [(0, (-0.06, -0.3, -0.6), (1.3, 1.2, 5), 3, 1)]
    for i in range(-24, 25):
        x = i * 0.75
        lines += [
            (i + 25, (x, -10, 20), (x, 10, 20), 1.75, 0.7),
            (i + 74, (-18, x, 20), (18, x, 20), 1.75, 0.7),
        ]
    collector = Collector()
    visits = []
    for ms in range(0, 161, 10):
        camera = _Camera((0.001 * ms, 0, 0))
        visits.extend(collector.packed(ms, lens.project(camera, lines)))
    visits.extend(collector.finish())
    with sprite_stream(folder) as stream:
        for item in visits:
            fit = item.visit.fit(SpriteFormat(texture=(4, 4)))
            # The starting colour adds a command without changing how static grid
            # bars look. Compact mode skips it.
            colour = b"" if compact or not item.key else b" C,0,0,,255,255,255\r\n"
            stream.sprite("sb/line.png", fit, birth=item.order, colours=colour)
        accent = (
            b'Sprite,Background,Centre,"sb/line.png",320,240\r\n'
            b" C,0,71,,255,0,0\r\n V,0,71,78,12,12\r\n"
        )
        stream.write_new(folder / "grid.osb", suffix=accent if pulse else b"")


def delivery_search(run: Run) -> list[tuple[str, bool, str]]:
    """Find a smaller package without affecting a seven-millisecond accent."""
    stage = run.work / "set"
    stage.mkdir()
    (stage / "grid.osu").write_bytes(b"osu file format v14\n[Events]\n")
    base = run.work / "grid"
    _lattice(base, compact=False, pulse=True)
    scan = run.document(run.cli("check", "budget", stage, "--delivery", base))["data"]
    limit = {"max": scan["raw"]["bytes"] - 1, "kind": "hard", "source": "shrink the export"}
    brief = run.work / "brief.json"
    request = {
        "version": 1,
        "reference_sha256": scan["content_sha256"],
        "change": "Keep the accent. Find a smaller export.",
        "width": 320,
        "clients": ["stable"],
        "limits": {"raw_bytes": limit},
        "cues": [
            {"id": "pan", "times_ms": [0, 40, 80, 120, 160]},
            {"id": "pulse", "window_ms": [70, 79, 1], "max_pixels": 0},
        ],
    }
    brief.write_text(json.dumps(request))
    root = run.work / "results"
    args = ("check", "optimize", stage, base, brief, root, "--merge-motion", "0.25")
    result = run.document(run.cli(*args))["data"]
    trials = result["candidates"]
    receipt = json.loads((root / trials[0]["report"]).read_text())
    old = run.document(run.cli(*args))
    budget = run.document(
        run.cli("check", "budget", stage, "--delivery", root / trials[0]["package"])
    )["data"]
    return [
        ("exact first", trials[0]["method"] == "exact" and len(trials) == 2, str(len(trials))),
        ("reduced size", budget["raw"]["bytes"] <= limit["max"], str(budget["raw"]["bytes"])),
        (
            "independent digest",
            budget["content_sha256"] == trials[0]["candidate_sha256"],
            str(budget["content_sha256"]),
        ),
        (
            "pulse preserved",
            all(f["changed_pixels"] == 0 for f in receipt["frames"]),
            str(receipt["cues"][1]["failed_ms"]),
        ),
        ("playback outstanding", trials[0]["verdict"] == "needs_playback", trials[0]["verdict"]),
        ("review protected", not old["ok"] and (root / "index.html").is_file(), str(root)),
    ]


def delivery_experiment(run: Run) -> list[tuple[str, bool, str]]:
    """Remove redundant commands while protecting a sub-frame pulse."""
    stage = run.work / "set"
    stage.mkdir()
    (stage / "grid.osu").write_bytes(b"osu file format v14\n[Events]\n")
    base, trial, missed = (run.work / name for name in ("base", "trial", "missed"))
    _lattice(base, compact=False, pulse=True)
    _lattice(trial, compact=True, pulse=True)
    _lattice(missed, compact=True, pulse=False)
    scan = run.document(run.cli("check", "budget", stage, "--delivery", base))["data"]
    pin = scan["content_sha256"]
    limit = {"max": scan["raw"]["bytes"] - 1, "kind": "hard", "source": "smaller than the original"}
    brief = run.work / "brief.json"
    request = {
        "version": 1,
        "reference_sha256": pin,
        "change": "Drop redundant colour keys",
        "width": 640,
        "clients": ["stable"],
        "limits": {"raw_bytes": limit},
        "cues": [
            {"id": "pan", "times_ms": [0, 40, 80, 120, 160], "max_pixels": 0},
            {"id": "pulse", "times_ms": [70, 71, 75, 78, 79], "max_pixels": 0},
        ],
    }
    measurements = run.work / "runs.json"
    measurements.write_text(
        json.dumps(
            [
                {
                    "set_sha256": pin,
                    "client": "stable",
                    "build": "fixture",
                    "machine": "fixture",
                    "render_settings": "fixture",
                    "protocol": "synthetic interrupted run",
                    "window_ms": [0, 0, 160],
                    "cold_load": None,
                    "frame_intervals": "interrupted",
                }
            ]
        )
    )

    def compare(folder: Path, name: str) -> dict[str, Any]:
        brief.write_text(json.dumps(request))
        result = run.cli(
            "check",
            "experiment",
            stage,
            base,
            folder,
            brief,
            run.work / name,
            "--measurements",
            measurements,
        )
        return run.document(result)

    good = compare(trial, "good")["data"]
    bad = compare(missed, "bad")["data"]
    limit["max"] = 1
    impossible = compare(trial, "impossible")["data"]
    request["reference_sha256"] = "0" * 64
    stale = compare(trial, "stale")
    after = run.document(run.cli("check", "budget", stage, "--delivery", base))["data"]
    return [
        (
            "fewer commands",
            good["metrics"]["commands"]["delta"] < 0,
            str(good["metrics"]["commands"]),
        ),
        ("partial playback stays open", good["verdict"] == "needs_playback", good["verdict"]),
        ("evidence written", Path(good["report"]).is_file(), good["report"]),
        (
            "missed cue rejected",
            bad["verdict"] == "reject" and bad["failed_cues"] == ["pulse"],
            str(bad["failed_cues"]),
        ),
        ("impossible limit", impossible["failed_limits"] == ["raw_bytes"], impossible["next_step"]),
        ("stale baseline", not stale["ok"] and not (run.work / "stale").exists(), str(stale)),
        ("approved files preserved", after == scan, pin),
    ]


def refresh_phrase(run: Run) -> list[tuple[str, bool, str]]:
    """Keep an author's accent after an insertion and refuse a stale review."""
    source = run.work / "map" / "notes.osu"
    source.parent.mkdir(exist_ok=True)
    header = "osu file format v14\n[TimingPoints]\n0,500,4,2,1,80,1,0\n[HitObjects]\n"
    note = "64,192,350,1,0\n"
    source.write_text(header + note)
    modes = run.document(run.cli("capabilities"))["data"]["rulesets"]
    standard = next(m for m in modes if m["mode"] == 0)
    project = run.work / "current"
    init = run.cli(
        "init",
        project,
        "--from-osu",
        source,
        "--ruleset",
        standard["ruleset"],
        "--start-ms",
        0,
        "--end-ms",
        1000,
    )
    if init.returncode:
        return [("create shot", False, init.stderr)]
    path = project / "data/phrase.json"
    local = json.loads(path.read_text())
    local["attacks"][0]["sound"] = 8
    path.write_text(json.dumps(local))
    source.write_text(header + "64,192,150,1,2\n" + note)
    args = ("refresh-rhythm", project, source)
    preview = run.document(run.cli(*args))["data"]
    accept = ("--accept", preview["review_sha256"])
    output = run.work / "review"
    exported = run.cli(*args, *accept, "--output", output)
    if exported.returncode:
        return [("export reviewed pair", False, exported.stderr)]
    merged = json.loads((output / "data/phrase.json").read_text())
    source.write_text(header + note)
    refused = run.cli(*args, *accept, "--output", run.work / "stale")
    source.write_text(header + note.replace("350", "375"))
    moved = run.document(run.cli(*args))["data"]
    return [
        ("review sees insertion", preview["clean"] and preview["renumbered"] == 1, str(preview)),
        (
            "accent stays on the later note",
            [n["sound"] for n in merged["attacks"]] == [2, 8],
            str(merged),
        ),
        (
            "stale export refused",
            refused.returncode == 1 and not (run.work / "stale").exists(),
            refused.stderr,
        ),
        (
            "moved edit needs review",
            not moved["clean"] and len(moved["possible_moves"]) == 1,
            str(moved),
        ),
        ("local edit intact", json.loads(path.read_text()) == local, str(path)),
    ]


def guided_export(run: Run) -> list[tuple[str, bool, str]]:
    """Choose the second difficulty, keep a draft and verify the final archive."""
    command = run.require
    project = run.work / "pulses"
    original = run.work / "Practice set.osz"
    board = run.work / "delivery"
    draft = run.work / "draft.osz"
    final = run.work / "final.osz"
    warmup, chords = "00 [Warmup].osu", "04 [Chords].osu"
    header = """osu file format v14
[General]
Mode:3
[Metadata]
Title:Practice
Artist:Local
Creator:Exercise
[Difficulty]
CircleSize:4
[TimingPoints]
0,500,4,1,0,100,1,0
[HitObjects]
"""
    with ZipFile(original, "w") as archive:
        archive.writestr(
            chords,
            header
            + """64,192,620,128,0,1350:0:0:0:0:
192,192,1000,1,0
320,192,1000,1,0
192,192,1200,1,0
448,192,1440,128,0,2100:0:0:0:0:
64,192,1820,1,0
320,192,2500,1,0
192,192,2630,1,0
64,192,2700,1,0
448,192,2830,1,0
""",
        )
        archive.writestr(warmup, header + "64,192,1100,1,0\n")
    source_bytes = original.read_bytes()
    guide = command("guide", "agent", "--section", "start-from-a-map")["markdown"]
    names = command("library", "difficulties", original)
    selection = ("--difficulty", names["members"][1], "--start-ms", 1000, "--end-ms", 2700)
    cues = command("rhythm", original, *selection)
    checks = [
        (
            "installed instructions",
            "FINISH_LAST_PULSE" in guide and "library difficulties" in guide,
            guide[:70],
        ),
        (
            "select a non-default difficulty",
            names["default"] == warmup and names["members"] == [warmup, chords],
            str(names),
        ),
        (
            "seven notes, six pulses",
            cues["counts"]["attacks"] == 7
            and cues["pulses"]["count"] == 6
            and cues["pulses"]["last_fade_room_ms"] == 70,
            str(cues["pulses"]),
        ),
    ]
    command("init", project, "--from-osu", original, "--template", "map-rhythm", *selection)
    args = ("build", "osu", project, "--direct-only", "--output", board, "--package-to")
    command(*args, draft)
    draft_bytes = draft.read_bytes()
    manifest = board / "manifest.json"
    before = manifest.read_bytes()
    scene = project / "scenes/main.py"
    scene.write_text(
        scene.read_text()
        .replace("PULSE_MS = 120", "PULSE_MS = 180")
        .replace("#4488ff", "#ffffff")
        .replace("FINISH_LAST_PULSE = False", "FINISH_LAST_PULSE = True")
    )
    refusal = command(*args, draft, exit_code=1, code="invalid_input")
    checks.append(
        (
            "occupied archive leaves delivery intact",
            manifest.read_bytes() == before and "already exists" in refusal["message"],
            str(refusal),
        )
    )
    measured = command("build", "osu", project, "--direct-only", "--measure")
    checks.append(
        (
            "measurement leaves delivery intact",
            measured["ready"] and manifest.read_bytes() == before,
            str(measured["projected_complete_map_bytes"]),
        )
    )
    built = command(*args, final)
    verified = command("check", "archive", project, board, final)
    checks.extend(
        [
            (
                "archive digest",
                verified["verified"]
                and verified["sha256"]
                == built["package"]["sha256"]
                == sha256(final.read_bytes()).hexdigest(),
                str(verified),
            ),
            (
                "source and draft preserved",
                source_bytes == original.read_bytes()
                and draft_bytes == draft.read_bytes()
                and draft_bytes != final.read_bytes(),
                draft.name,
            ),
        ]
    )
    with ZipFile(final) as archive, ZipFile(original) as source:
        matches = all(source.read(member) == archive.read(member) for member in source.namelist())
        text = archive.read("Local - Practice (Exercise).osb").decode()
    fades = [
        (int(row[2]), int(row[3]))
        for line in text.splitlines()
        if (row := line.strip().split(","))[0] == "_F" and row[2] != row[3]
    ]
    checks.extend(
        [
            ("original difficulties preserved", matches, str(names["members"])),
            ("white pulse", "_C,0,1000,1000,255,255,255" in text, "white at 1000 ms"),
            (
                "bounded attacks and complete fade",
                fades
                == [
                    (1000, 1180),
                    (1200, 1380),
                    (1440, 1620),
                    (1820, 2000),
                    (2500, 2630),
                    (2630, 2810),
                ],
                str(fades),
            ),
        ]
    )
    for time in (999, 1000, 1090, 2630, 2700, 2810):
        frame = command("check", "compare", project, board, time)
        checks.append(
            (
                f"readback at {time} ms",
                frame["pixels_over_16"] == 0 and frame["mean_absolute_rgb_error"] < 0.02,
                str(frame),
            )
        )
    return checks


TASKS = [
    Task(
        "guided-export",
        "Pick the Chords difficulty, preserve a draft and verify the last fade in a new archive.",
        guided_export,
    ),
    Task(
        "refresh-phrase", "Carry a hand-edited accent across a mapper's insertion.", refresh_phrase
    ),
    Task(
        "delivery-search",
        "Try smaller exports on a pinned grid and retain the accent.",
        delivery_search,
    ),
    Task(
        "delivery-experiment",
        "Shrink a sprite export without losing a seven-millisecond pulse.",
        delivery_experiment,
    ),
    Task(
        "first-scene", "Change the moving rectangle's color and render its midpoint.", first_scene
    ),
    Task("import-art", "Register two images and undo them together.", import_art),
    Task("beat-timing", "Show one bar per beat across a tempo change without media.", beat_timing),
    Task(
        "map-rhythm", "Pulse on map attacks and stay quiet at a slider repeat and tail.", map_rhythm
    ),
    Task("taiko-phrase", "Pulse on taiko attacks and keep the roll ticks separate.", taiko_phrase),
    Task("catch-phrase", "Open inside a stream and pulse on the shower onset.", catch_phrase),
    Task("mania-phrase", "Open on a held note and pulse once for a chord.", mania_phrase),
    Task("doctor-gate", "Decide whether video export is available.", doctor_gate),
    Task("plan-verdict", "Check osu! delivery for a simple scene.", plan_verdict),
    Task("stale-write", "Rename the project with the revision you read.", stale_write),
    Task(
        "timeline-reader",
        "Keep another writer's edit and validate a replacement compiled animation.",
        timeline_reader,
    ),
    Task("missing-media", "Preview a project whose recording moved.", missing_media),
    Task("scene-error", "Build a scene that has a typo.", scene_error),
    Task("readiness", "Start the preview and find its address.", readiness),
]


def main(argv: Sequence[str] | None = None) -> int:
    """Run the selected tasks and report the artifact, exit and turn checks."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, help="Directory for task artifacts")
    parser.add_argument("--json", action="store_true", help="Print the report as JSON")
    parser.add_argument(
        "--task",
        action="append",
        choices=[task.name for task in TASKS],
        help="Run a named task (repeatable)",
    )
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="beatwright-eval-", dir=args.work) as temporary:
        root = Path(temporary).resolve()
        results = []
        for task in TASKS:
            if args.task is not None and task.name not in args.task:
                continue
            run = Run(root / task.name)
            run.work.mkdir(parents=True, exist_ok=True)
            try:
                checks = task.run(run)
            except Exception:
                checks = [("complete task", False, format_exc())]
            passed = all(ok for _, ok, _ in checks)
            results.append(
                {
                    "task": task.name,
                    "prompt": task.prompt,
                    "passed": passed,
                    "turns": run.turns,
                    "checks": [
                        {"name": name, "ok": ok, "detail": detail} for name, ok, detail in checks
                    ],
                }
            )
    report = {
        "passed": all(item["passed"] for item in results),
        "tasks": results,
        "total_turns": sum(item["turns"] for item in results),
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in results:
            state = "ok" if item["passed"] else "FAIL"
            print(f"{state:4} {item['task']:16} {item['turns']} turns")
            for check in item["checks"]:
                if not check["ok"]:
                    print(f"     {check['name']}: {check['detail']}")
        print(f"{sum(item['passed'] for item in results)}/{len(results)} tasks passed")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
