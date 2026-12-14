"""Exercise the actual attachment with no installed beatmap, music or Geomotif."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tomllib
import zipfile
from dataclasses import replace
from importlib import import_module
from math import cos, sin
from pathlib import Path
from struct import calcsize, iter_unpack

import pytest
from PIL import Image

from beatwright.imports.rhythm import read_rhythm

ROOT = Path(__file__).resolve().parents[1]


def test_git_preserves_pinned_example_inputs() -> None:
    """Check the bytes Git would store, even before the first checkout in CI."""
    for name in ("the-empress", "edge-of-the-world"):
        example = ROOT / "examples" / name
        files = json.loads((example / "inputs.json").read_bytes())["files"]
        paths = [str((example / rel).relative_to(ROOT)) for rel in files]
        command = ["git", "hash-object"]
        raw = subprocess.check_output([*command, "--no-filters", *paths], cwd=ROOT)
        stored = subprocess.check_output([*command, *paths], cwd=ROOT)
        for path, before, after in zip(paths, raw.splitlines(), stored.splitlines(), strict=True):
            assert before == after, f"Git would change {path}. Check .gitattributes."


def _build(directory: Path, example: str) -> Path:
    subprocess.run(
        [
            sys.executable,
            "-B",
            "tools/build_example_archive.py",
            "--example",
            example,
            "--output",
            str(directory),
        ],
        cwd=ROOT,
        check=True,
    )
    return next(directory.glob(f"beatwright-{example}-*.zip"))


@pytest.mark.parametrize(
    ("selector", "examples"),
    [
        (None, ("the-empress", "edge-of-the-world", "score-sync")),
        ("the-empress", ("the-empress",)),
        ("score-sync", ("score-sync",)),
    ],
)
def test_standard_example_archives(
    tmp_path: Path, selector: str | None, examples: tuple[str, ...]
) -> None:
    command = [
        "make",
        "example-archive",
        "UV_RUN=",
        f"EXAMPLE_OUTPUT={tmp_path}",
    ]
    if selector is not None:
        command.append(f"EXAMPLE_ARCHIVES={selector}")
    env = {
        **os.environ,
        "PATH": os.pathsep.join((str(Path(sys.executable).parent), os.environ["PATH"])),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    subprocess.run(command, cwd=ROOT, env=env, check=True)

    version = tomllib.loads((ROOT / "Cargo.toml").read_text())["workspace"]["package"]["version"]
    names = {f"beatwright-{example}-{version}.zip" for example in examples}
    assert {path.name for path in tmp_path.iterdir()} == names | {
        f"{name}.sha256" for name in names
    }
    for name in names:
        digest = hashlib.sha256((tmp_path / name).read_bytes()).hexdigest()
        assert (tmp_path / f"{name}.sha256").read_text() == f"{digest}  {name}\n"
        with zipfile.ZipFile(tmp_path / name) as archive:
            prefix = archive.namelist()[0].split("/")[0]
            assert archive.read(f"{prefix}/LICENSE") == (ROOT / "LICENSE").read_bytes()
            credits = archive.read(f"{prefix}/THIRD-PARTY-NOTICES.md").decode()
            assert credits == (ROOT / "examples" / prefix / "credits.md").read_text()
            assert archive.read(f"{prefix}/prepare.py")
            if prefix in {"edge-of-the-world", "the-empress"}:
                assert not any(
                    name.endswith((".osz", ".osu", ".mp3", ".ogg")) for name in archive.namelist()
                )
            pins = f"{prefix}/requirements.txt"
            if prefix in {"edge-of-the-world", "score-sync"}:
                assert archive.read(pins).decode("ascii").splitlines() == [
                    f"beatwright[engine]=={version}",
                    "geomotif==1.4.0",
                ]
            if prefix == "the-empress":
                assert pins not in archive.namelist()
                for family in ("cinzeldecorative", "metalmania"):
                    license_path = f"template/fonts/{family}/OFL.txt"
                    assert license_path in credits
                    assert archive.read(f"{prefix}/{license_path}")
            elif prefix == "score-sync":
                assert archive.read(f"{prefix}/template/scenes/score.py")
                assert archive.read(f"{prefix}/preview_bar.py")
                assert all(not entry.endswith(".wav") for entry in archive.namelist())


@pytest.mark.integration
def test_score_sync_note_edit_from_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("geomotif.spatial")
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is required to replay the opening bar")
    path = _build(tmp_path, "score-sync")
    with zipfile.ZipFile(path) as archive:
        archive.extractall(tmp_path)
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    check_examples = import_module("check_examples")
    example = tmp_path / "score-sync"
    score = example / "template/scenes/score.py"
    source = score.read_bytes()
    result = check_examples.try_score_edit(Path(sys.executable), example)
    # Compression can change the whole clip. Compare the edited attack with the quiet tail.
    assert result["attack_luma_delta"] > max(1.0, 2 * result["tail_luma_delta"])
    assert score.read_bytes() == source


def test_edge_attachment_excludes_local_files_and_checks_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    import build_example_archive
    import check_release_assets

    edge = shutil.copytree(ROOT / "examples/edge-of-the-world", tmp_path / "source")
    local = ("song.mp3", "Duality.osu", "film/render.png", "river/target/wake_rails.whl")
    for name in local:
        path = edge / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"local file")
    monkeypatch.setattr(build_example_archive, "EDGE", edge)
    monkeypatch.setattr(check_release_assets, "EDGE", edge)
    output = tmp_path / "archives"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "build_example_archive.py",
            "--example",
            "the-empress",
            "--example",
            "edge-of-the-world",
            "--output",
            str(output),
        ],
    )

    assert build_example_archive.main() == 0
    original = {path.name: check_release_assets.digest(path) for path in output.iterdir()}
    with zipfile.ZipFile(next(output.glob("beatwright-edge-of-the-world-*.zip"))) as archive:
        assert set(archive.namelist()).isdisjoint(f"edge-of-the-world/{name}" for name in local)

    (edge / "film/signature.png").write_bytes(b"altered input")
    assert build_example_archive.main() == 1
    assert (
        "missing or altered input in Edge of the World: film/signature.png"
        in capsys.readouterr().err
    )
    assert {path.name: check_release_assets.digest(path) for path in output.iterdir()} == original


def test_edge_attachment_and_active_figures(tmp_path: Path) -> None:
    path = _build(tmp_path, "edge-of-the-world")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert digest == path.with_suffix(".zip.sha256").read_text().split()[0]
    assert (
        digest
        == hashlib.sha256(_build(tmp_path / "again", "edge-of-the-world").read_bytes()).hexdigest()
    )
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        assert len(names) == len(set(names))
        for name in names:
            member = Path(name)
            assert member.parts[0] == "edge-of-the-world" and ".." not in member.parts
            assert member.name in {
                "README.md",
                "THIRD-PARTY-NOTICES.md",
                "LICENSE",
                "storyboard.md",
                "film.md",
                "requirements.txt",
            } or member.suffix in {
                ".py",
                ".png",
                ".json",
            }
        archive.extractall(tmp_path)
    folder = tmp_path / "edge-of-the-world"
    assert (folder / "README.md").read_bytes() == (
        ROOT / "examples/edge-of-the-world/README.md"
    ).read_bytes()
    for name in ("film/__main__.py", "film/check.py"):
        assert (folder / name).is_file()
    for module in ("film", "storyboard"):
        source = ROOT / "examples/edge-of-the-world" / module
        assert {p.name for p in (folder / module).glob("*.py")} == {
            p.name for p in source.glob("*.py")
        }
    reference = json.loads((folder / "storyboard/reference.json").read_text())
    assert len(reference["textures"]) == 40
    assert reference["storyboard"]["bytes"] == 45840064
    manifest = json.loads((folder / "inputs.json").read_text())
    with Image.open(folder / "film/dust.png") as sky:
        assert sky.mode == "L" and sky.size == (4096, 768)
        assert hashlib.sha256(sky.tobytes()).hexdigest() == manifest["sky"]["gray8_sha256"]

    with Image.open(folder / "film/signature.png") as signature:
        assert signature.mode == "L" and signature.size == (1280, 280)
        assert (
            hashlib.sha256(signature.tobytes()).hexdigest() == manifest["signature"]["gray8_sha256"]
        )
    with Image.open(folder / "film/signature-3x.png") as dense:
        assert dense.mode == "L" and dense.size == (3840, 840)
        assert (
            hashlib.sha256(dense.tobytes()).hexdigest() == manifest["signature_3x"]["gray8_sha256"]
        )
    samples = manifest["uhd"]["samples"]
    assert len(samples) == 72
    assert all(0 <= int(t) < 313183 and len(bytes.fromhex(h)) == 32 for t, h in samples.items())
    assert not (folder / "river").exists()
    assert (folder / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()
    chapters = ("sanctuary", "extended", "crown", "prelude", "reversal", "aperture", "return")
    end = 0
    frames = 0
    for key in chapters:
        entry = manifest[key]
        assert entry["start_ms"] == end
        end = entry["end_ms"]
        assert end > entry["start_ms"] and entry["fps"] == 60
        frames += ((end - entry["start_ms"]) * 60 + 999) // 1000
        assert all(entry["start_ms"] <= int(t) < end for t in entry["frame_sha256"])
    assert end == manifest["film"]["end_ms"] == 313183
    assert frames == manifest["film"]["frames"] == 18791
    assert len(bytes.fromhex(manifest["film"]["yuv420p_sha256"])) == 32

    def chart(offset: int) -> None:
        rows = ["osu file format v14", "[TimingPoints]", "0,460,4,1,1,80,1,0", "[HitObjects]"]
        rows.extend(f"120,40,{48877 + i * 1875},1,0" for i in range(8))
        for k in range(64):
            x = 36 + offset + (64 if k % 4 in (1, 2) else 0)
            y = 88 + offset + (64 if k % 4 > 1 else 0)
            # Two spans end at the head. The one-span far end is 32 pixels away.
            rows.append(f"{x},{y},{63877 + 234 * k},2,0,L|{x + 100}:{y},2,32")
        (folder / f"m{offset}.osu").write_text("\n".join(rows))

    chart(0)
    chart(100)
    code = """
from pathlib import Path
from beatwright.imports.rhythm import read_rhythm
from film.score import river_score

a, b = [river_score(read_rhythm(Path(name))) for name in ("m0.osu", "m100.osu")]
assert a == b
assert len(a.pool) == 8 and len(a.heads) == 64
assert [v[1:] for v in a.heads[:4]] == [(-1,1), (1,1), (1,-1), (-1,-1)]
assert [v[1:] for v in a.heads[4:8]] == [(1,0)] * 4
"""
    subprocess.run([sys.executable, "-B", "-c", code], check=True, cwd=folder)


def test_launch_uses_relative_length_speed_and_direction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "examples/edge-of-the-world"))
    from film.score import FIRST_GATE, SECOND_GATE, launch_score

    def point(r: float, angle: float) -> tuple[int, int]:
        return round(256 + r * cos(angle)), round(192 - r * sin(angle))

    for second, arms in enumerate((FIRST_GATE, SECOND_GATE)):
        seat = 110 if second else 88
        rows = [
            "osu file format v14",
            "[Difficulty]",
            "SliderMultiplier:1.6",
            "[TimingPoints]",
            "0,468.75,4,1,1,80,1,0",
        ]
        rows.extend(f"{m.time},{-100 / m.speed},4,1,1,80,0,0" for m in arms)
        rows.append("[HitObjects]")
        for m in arms:
            a, b = point(seat, m.angle), point(seat + 32 * m.length, m.angle)
            if m.inward:
                a, b = b, a
            rows.append(f"{a[0]},{a[1]},{m.time},2,0,L|{b[0]}:{b[1]},1,{32 * m.length}")
        path = tmp_path / "gate.osu"
        path.write_text("\n".join(rows))
        rhythm = read_rhythm(path)
        result = launch_score(rhythm, second=bool(second))
        assert (
            tuple(replace(a, duration=b.duration) for a, b in zip(result, arms, strict=True))
            == arms
        )
        assert all(abs(a.duration - b.duration) < 0.001 for a, b in zip(result, arms, strict=True))
        first, *rest = rhythm.objects
        crooked = replace(first, points=((15, 11), (22, 17)))
        with pytest.raises(ValueError, match="misses its launch spoke"):
            launch_score(replace(rhythm, objects=(crooked, *rest)), second=bool(second))


def test_delivery_shapes_respect_the_supplied_near_plane(monkeypatch: pytest.MonkeyPatch) -> None:
    spatial = pytest.importorskip("geomotif.spatial")
    monkeypatch.syspath_prepend(str(ROOT / "examples/edge-of-the-world"))
    from storyboard.emitter import Emit, identity
    from storyboard.project import Plot

    camera = spatial.CameraPose(
        eye=(0, 0, 0), right=(1, 0, 0), vertical=(0, 1, 0), forward=(0, 0, 1), focal=100, near=4
    )

    def draw(depth: float) -> set[int]:
        emit = Emit(0)
        plot = Plot(emit, 1, camera)
        center = (0.0, 0.0, depth)
        u, v = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)
        a, b, c, d = ((x, y, depth) for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1)))
        plot.line(0, a, b)
        plot.star(1, center)
        plot.dot(2, center)
        plot.stamp(3, "dot", center, u, v)
        plot.ring(4, center, u, v)
        plot.quad(5, a, b, c, d, 1.0)
        return {identity(row[0])[1] for row in iter_unpack("<II8d", emit.finish())}

    assert draw(2) == set()
    assert draw(4) >= {0, 1, 2, 3, 4, 5}


def test_one_river_edit_reaches_both_outputs(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("geomotif.spatial")
    monkeypatch.syspath_prepend(str(ROOT / "examples/edge-of-the-world"))
    from film.shot import Film
    from storyboard.compose import _frames, _group
    from storyboard.emitter import identity

    original = Film()
    short = replace(original, reed_height=0.43)
    with pytest.raises(ValueError, match="Reed height"):
        replace(original, reed_height=float("nan"))

    for time in (62002, 69000, 81000):
        left = original.page(time, time + 1).inspect(time)
        right = short.page(time, time + 1).inspect(time)
        assert (left.sha256 != right.sha256) == (time == 69000)

    def without_reeds(frame: bytes) -> list[tuple[str, bytes]]:
        size = calcsize("<II8d")
        return [
            (name, frame[i * size : (i + 1) * size])
            for i, row in enumerate(iter_unpack("<II8d", frame))
            if (name := _group(*identity(row[0]))) != "reeds"
        ]

    times = (62002, 69000, 81000)
    a, b, c = _frames(times, 1, original.reed_height)
    x, y, z = _frames(times, 1, short.reed_height)
    assert a == x and b != y and c == z
    fixed = without_reeds(b)
    assert {name for name, _ in fixed} >= {"guide", "trail", "sparks"}
    assert fixed == without_reeds(y)


def test_rust_extension_versions_match() -> None:
    river = ROOT / "examples/rust-extension/river"
    crate = tomllib.loads((river / "Cargo.toml").read_text())
    project = tomllib.loads((river / "pyproject.toml").read_text())["project"]
    locked = {
        p["name"]: p["version"]
        for p in tomllib.loads((river / "Cargo.lock").read_text())["package"]
    }
    assert project["name"] == crate["package"]["name"] == "wake-rails"
    assert project["version"] == crate["package"]["version"] == locked[project["name"]]
    assert crate["package"]["publish"] is False
