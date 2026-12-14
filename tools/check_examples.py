"""Check both camera examples offline with trusted local release artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import wave
from array import array
from email.parser import BytesHeaderParser
from pathlib import Path
from time import monotonic
from typing import Any, cast
from zipfile import BadZipFile, ZipFile

from build_example_archive import GEOMOTIF_VERSION, GEOMOTIF_WHEEL_SHA256, camera_requirements
from check_version import version
from smoke_wheel import install, run

type Pose = dict[str, tuple[float, float]]


def digest(path: Path) -> str:
    """Return the local file's SHA-256 digest."""
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def artifact(directory: Path, pattern: str) -> Path:
    """Select a single candidate and check its digest and recorded name."""
    matches = sorted(directory.glob(pattern))
    if len(matches) != 1:
        raise ValueError(f"Expected one {pattern} under {directory}, found {len(matches)}")
    path = matches[0]
    recorded = path.with_name(path.name + ".sha256").read_text(encoding="ascii").split()
    if recorded != [digest(path), path.name]:
        raise ValueError(f"Checksum or filename changed for {path}")
    return path


def shift(before: Pose, after: Pose) -> float:
    """Measure corresponding sprites in logical pixels without relying on row order."""
    if len(before) != 628 or before.keys() != after.keys():
        raise ValueError("The camera edit changed the set of 628 sprite IDs")
    distances = [math.dist(value, after[key]) for key, value in before.items()]
    if not all(map(math.isfinite, distances)):
        raise ValueError("A sampled position was nonfinite")
    return max(distances)


def score_match(audio: Path, decoded: bytes) -> float:
    """Compare the decoded stereo excerpt to the generated score starting at 2500 ms."""
    with wave.open(str(audio), "rb") as source:
        if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (2, 2, 44100):
            raise ValueError("The starter score must be 44.1 kHz stereo PCM16")
        source.setpos(5 * 22050)
        reference = array("h", source.readframes(22050))
    # Skip the final 10 ms to allow for AAC padding.
    n = 2 * (22050 - 441)
    samples = array("h", decoded)
    if min(len(samples), len(reference)) < n:
        raise ValueError("Truncated audio excerpt")
    x, y = reference[:n], samples[:n]
    norm = math.sqrt(sum(t * t for t in x) * sum(t * t for t in y))
    return sum(a * b for a, b in zip(x, y, strict=True)) / norm if norm else 0.0


def check_excerpt(output: Path, timeline: str, audio: Path) -> dict[str, object]:
    """Decode the half-second excerpt and check the edit reached video and audio."""
    movie = output / "video.mp4"
    record = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    if (
        record["timeline_manifest_sha256"] != timeline
        or not record["draft"]
        or record["frame_window_ms"] != [2500, 3000]
        or record["frame_count"] != 15
        or record["video_stream"]["width"] != 480
        or record["video_stream"]["height"] != 270
        or record["audio_stream"]["channels"] != 2
        or record["video_sha256"] != digest(movie)
    ):
        raise ValueError("The draft does not match the edited timeline and requested window")
    decode = ["ffmpeg", "-v", "error", "-xerror", "-threads", "1", "-i", str(movie)]
    frames = subprocess.check_output([*decode, "-map", "0:v:0", "-f", "framemd5", "-"])
    pixels = [line.split(b",")[-1] for line in frames.splitlines() if not line.startswith(b"#")]
    samples = subprocess.check_output([*decode, "-map", "0:a:0", "-f", "s16le", "-"])
    correlation = score_match(audio, samples)
    if len(pixels) != 15 or len(set(pixels)) < 2 or correlation < 0.95:
        raise ValueError(
            f"Expected 15 moving frames at the start of bar two, audio correlation {correlation:.4f}"
        )
    return {
        "video_sha256": record["video_sha256"],
        "distinct_frames": len(set(pixels)),
        "audio_correlation": round(correlation, 6),
    }


def _pitch_strength(samples: array[int], midi: int) -> float:
    """Measure one pitch after the edited attack and before the next triplet."""
    window = samples[2 * 11025 : 2 * 17640 : 2]  # Left channel, 250 to 400 ms.
    angle = math.tau * 440 * 2 ** ((midi - 69) / 12) / 44100
    real = sum(value * math.cos(i * angle) for i, value in enumerate(window))
    imag = sum(value * math.sin(i * angle) for i, value in enumerate(window))
    return math.hypot(real, imag)


def _check_ripple(differences: list[float]) -> dict[str, float]:
    """Compare the edited triplet with codec noise after the ripple has settled."""
    if len(differences) != 75 or not all(0 <= value <= 255 for value in differences):
        raise ValueError("Expected a luma difference for each of 75 frames")
    # At 30 fps the first whole frame after the second note is 7. The third
    # note starts between frames 12 and 13. Motion agrees again by 1.5 s.
    attack = sum(differences[7:13]) / 6
    tail = sum(differences[45:]) / 30
    if attack <= max(1.0, 2 * tail):
        raise ValueError("The opening ripple is indistinguishable from the rest of the bar")
    return {"attack_luma_delta": round(attack, 4), "tail_luma_delta": round(tail, 4)}


def _compare_ripple(original: Path, edited: Path) -> dict[str, float]:
    """Compare luma changes in the edited attack and the quiet tail.

    A single note edit can change every compressed frame.
    """
    output = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-xerror",
            "-i",
            str(original),
            "-i",
            str(edited),
            "-filter_complex_threads",
            "1",
            "-filter_complex",
            "[0:v][1:v]blend=all_mode=difference,signalstats,"
            "metadata=print:key=lavfi.signalstats.YAVG:file=-",
            "-an",
            "-f",
            "null",
            "-",
        ],
        text=True,
    )
    return _check_ripple(
        [
            float(line.split("=", 1)[1])
            for line in output.splitlines()
            if line.startswith("lavfi.signalstats.YAVG=")
        ]
    )


def try_score_edit(python: Path, example: Path) -> dict[str, object]:
    """Replay the opening from the extracted ZIP and check both streams after the edit."""
    original = example / "original.mp4"
    edited = example / "edited.mp4"

    def replay(movie: Path) -> array[int]:
        run([python, "-E", "-s", "-B", "preview_bar.py", movie], example)
        decode = ["ffmpeg", "-v", "error", "-xerror", "-threads", "1", "-i", str(movie)]
        frames = subprocess.check_output([*decode, "-map", "0:v:0", "-f", "framemd5", "-"])
        pixels = [line.split(b",")[-1] for line in frames.splitlines() if not line.startswith(b"#")]
        samples = array(
            "h", subprocess.check_output([*decode, "-map", "0:a:0", "-f", "s16le", "-"])
        )
        # AAC can pad the stereo signal by up to 1,024 sample frames.
        if len(pixels) != 75 or len(set(pixels)) < 2 or not 220500 <= len(samples) <= 222548:
            raise ValueError("Expected 75 moving frames and 2.5 seconds of stereo audio")
        return samples

    score = example / "template/scenes/score.py"
    source = score.read_text(encoding="utf-8")
    opening = "play(0, 3, (61, 64, 69,"
    if source.count(opening) != 1:
        raise ValueError("The opening triplet no longer matches the note edit in the guide")
    original_audio = replay(original)
    try:
        score.write_text(source.replace(opening, "play(0, 3, (61, 72, 69,"), encoding="utf-8")
        edited_audio = replay(edited)
    finally:
        score.write_text(source, encoding="utf-8")
    original_e4 = _pitch_strength(original_audio, 64)
    edited_e4 = _pitch_strength(edited_audio, 64)
    original_c5 = _pitch_strength(original_audio, 72)
    edited_c5 = _pitch_strength(edited_audio, 72)
    if original_e4 <= 2 * edited_e4 or edited_c5 <= 2 * original_c5:
        raise ValueError("Changing the second note did not replace E4 with C5 in the audio")
    return {
        "original": str(original),
        "edited": str(edited),
        **_compare_ripple(original, edited),
    }


def try_camera(python: Path, work: Path) -> dict[str, object]:
    """Run the camera exercise and verify both delivery paths."""
    project = work / "Score Sync project"
    timeline = project / "timeline"

    def cli(*args: str | Path) -> dict[str, Any]:
        result = run([python, "-I", "-m", "beatwright.cli", *args, "--json"], work)
        return cast(dict[str, Any], json.loads(result)["data"])

    def sample(ms: str) -> Pose:
        rows = cli("timeline", "frame", timeline, ms)["drawables"]
        return {row["id"]: (row["map"]["tx"], row["map"]["ty"]) for row in rows}

    start = monotonic()
    run([python, "-E", "-s", "-B", "start.py", project], work / "score-sync")
    elapsed = monotonic() - start
    audio = project / "media/score.wav"
    with wave.open(str(audio), "rb") as soundtrack:
        if soundtrack.getnframes() != 20 * soundtrack.getframerate():
            raise ValueError("Expected the full 20-second Arabesque")
    previous = cli("inspect", project)["timeline"]
    if previous["stale"]:
        raise ValueError("The new project is already stale")
    storyboard = project / "build/storyboard"
    export = cli("build", "osu", project, "--output", storyboard)
    if (
        export["timeline_manifest_sha256"] != previous["sha256"]
        or export["sprites"] != 628
        or export.get("worst_time_error_ms") != 0.5
    ):
        raise ValueError("The sprite export lost the camera or the fractional timing allowance")
    opening, before = sample("0"), sample("5000")
    scene = project / "scenes/main.py"
    source = scene.read_text(encoding="utf-8")
    assignment = "ORBIT_SWEEP = 0.84"
    if source.count(assignment) != 1:
        raise ValueError("The camera edit in the guide no longer matches the example")
    scene.write_text(source.replace(assignment, "ORBIT_SWEEP = 0.42"), encoding="utf-8")
    if not cli("inspect", project)["timeline"]["stale"]:
        raise ValueError("The previous timeline still appears current after editing the scene")

    start = monotonic()
    edited = cli("timeline", "compile", project, "--revision", "current")
    edit_time = monotonic() - start
    new = edited["timeline_sha256"]
    motion = shift(before, sample("5000"))
    if previous["sha256"] == new or shift(opening, sample("0")) >= 0.01 or motion <= 20:
        raise ValueError("Expected the same opening and a narrower sweep at five seconds")
    cut = project / "build/cut"
    cli(
        "build",
        "video",
        project,
        "--output",
        cut,
        "--width",
        "960",
        "--height",
        "540",
        "--fps",
        "30",
        "--start-ms",
        "2500",
        "--end-ms",
        "3000",
        "--draft",
    )
    sprite = check_excerpt(cut, new, audio)
    scene_text = scene.read_text(encoding="utf-8")
    if scene_text.count("NATIVE_PATHS = False") != 1:
        raise ValueError("Cannot select the path version of the example")
    scene.write_text(
        scene_text.replace("NATIVE_PATHS = False", "NATIVE_PATHS = True"), encoding="utf-8"
    )
    native = cli("timeline", "compile", project, "--revision", "current")
    if native.get("kind") != "connected_paths" or native["samples"] != 1249:
        raise ValueError("Expected 1,200 frames and 49 extra samples between frames")
    onset = cli("timeline", "frame", timeline, "209")
    if onset["sample_ms"] != "625/3":
        raise ValueError("The native camera lost the second note of the opening triplet")
    native_cut = project / "build/native"
    cli(
        "build",
        "video",
        project,
        "--output",
        native_cut,
        "--width",
        "960",
        "--height",
        "540",
        "--fps",
        "30",
        "--start-ms",
        "2500",
        "--end-ms",
        "3000",
        "--draft",
    )
    rendered = check_excerpt(native_cut, native["timeline_sha256"], audio)
    return {
        "score_sha256": digest(audio),
        "storyboard": {
            "sprites": export["sprites"],
            "commands": export["command_count"],
            "worst_time_error_ms": export["worst_time_error_ms"],
            "osb_sha256": digest(storyboard / "beatwright.osb"),
        },
        "connected_paths": {
            **rendered,
            "second_attack_ms": onset["sample_ms"],
            "samples": native["samples"],
            "pages": native["pages"],
            "excerpt": str(native_cut / "video.mp4"),
        },
        "creation_seconds": round(elapsed, 2),
        "edit_compile_seconds": round(edit_time, 2),
        "initial_timeline_sha256": previous["sha256"],
        "edited_timeline_sha256": new,
        "displacement_px": round(motion, 3),
        "excerpt": str(cut / "video.mp4"),
        **sprite,
    }


def check_geometry(wheel: Path) -> None:
    """Reject a stale or renamed Geomotif wheel before running example code."""
    expected = f"geomotif-{GEOMOTIF_VERSION}-py3-none-any.whl"
    if wheel.name != expected:
        raise ValueError(f"The camera examples require {expected}. Received {wheel.name}.")
    if digest(wheel) != GEOMOTIF_WHEEL_SHA256:
        raise ValueError(f"SHA-256 differs from the published Geomotif wheel: {wheel.name}")
    metadata = f"geomotif-{GEOMOTIF_VERSION}.dist-info/METADATA"
    with ZipFile(wheel) as package:
        if package.namelist().count(metadata) != 1:
            raise ValueError(f"Missing or duplicate {metadata} in {wheel.name}")
        headers = BytesHeaderParser().parsebytes(package.read(metadata))
    if headers.get_all("Name") != ["geomotif"] or headers.get_all("Version") != [GEOMOTIF_VERSION]:
        raise ValueError(f"Geomotif metadata disagrees with {wheel.name}")


def check_requirements(archive: ZipFile, example: str) -> str:
    """Reject a missing or changed requirements file before calling uv."""
    member = f"{example}/requirements.txt"
    if archive.namelist().count(member) != 1 or archive.read(member) != camera_requirements():
        raise ValueError(f"Rebuild {example} with the current camera requirements")
    return member


def rehearse(directory: Path, geometry: Path, work: Path) -> dict[str, object]:
    """Keep all evaluated files and outputs together for local review."""
    tag = version()
    core = artifact(directory, f"beatwright-{tag}-*.whl")
    engine = artifact(directory, f"beatwright_engine-{tag}-*.whl")
    edge = artifact(directory, f"beatwright-edge-of-the-world-{tag}.zip")
    score_sync = artifact(directory, f"beatwright-score-sync-{tag}.zip")
    check_geometry(geometry)
    files = {path.name: digest(path) for path in (core, engine, geometry, edge, score_sync)}
    work.mkdir(parents=True)
    requirements = []
    for archive, name in ((edge, "edge-of-the-world"), (score_sync, "score-sync")):
        with ZipFile(archive) as source:
            requirements.append(work / check_requirements(source, name))
            source.extractall(work)
    python = install([core, engine, geometry], work, requirements=requirements)
    for name in ("beatwright", "beatwright_engine", "geomotif"):
        path = run([python, "-I", "-c", f"import {name}; print({name}.__file__)"], work)
        if not Path(path.strip()).resolve().is_relative_to(work / "venv"):
            raise ValueError(f"{name} resolved outside the isolated environment")
    installed = run(
        [python, "-I", "-c", "import geomotif; print(geomotif.__version__)"], work
    ).strip()
    if installed != GEOMOTIF_VERSION:
        raise ValueError(f"Imported Geomotif {installed}, expected {GEOMOTIF_VERSION}")
    film = work / "edge-of-the-world"
    manifest = json.loads((film / "inputs.json").read_text(encoding="utf-8"))
    instants = {ms for entry in manifest.values() for ms in entry.get("frame_sha256", {})}
    if len(instants) != 209:
        raise ValueError(f"Expected 209 reference frames, found {len(instants)}")
    if len(manifest.get("uhd", {}).get("samples", {})) != 72:
        raise ValueError("Expected 72 UHD reference frames")
    check: list[str | Path] = [python, "-E", "-s", "-B", "-m", "film.check"]
    checked = run(check, film)
    uhd = run([*check, "--uhd"], film)
    return {
        "sha256": files,
        "geomotif_version": installed,
        "edge_of_the_world": checked.strip(),
        "edge_of_the_world_uhd": uhd.strip(),
        "score_sync": {
            **try_camera(python, work),
            "note_edit": try_score_edit(python, work / "score-sync"),
        },
    }


def main() -> None:
    """Run the local example checks and keep their outputs for review."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=Path("dist"))
    parser.add_argument("--geomotif", required=True, type=Path, help="trusted local Geomotif wheel")
    parser.add_argument("--work", required=True, type=Path, help="new directory for this run")
    args = parser.parse_args()
    work = args.work.resolve()
    try:
        result = rehearse(args.dist.resolve(), args.geomotif.resolve(), work)
    except (OSError, ValueError, BadZipFile, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Rehearsal failed: {error}\n")
    report = json.dumps(result, indent=2) + "\n"
    (work / "report.json").write_text(report, encoding="utf-8")
    print(report, end="")


if __name__ == "__main__":
    main()
