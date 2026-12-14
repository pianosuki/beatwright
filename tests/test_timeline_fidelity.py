"""Delivery fidelity simplifies linear motion within its stated tolerance."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from beatwright.compiler.config import configure_scenes, configure_timeline_build
from beatwright.project import init_project
from beatwright.project.assets import import_image
from beatwright.targets.osu.readback import _track, read_osb

pytestmark = pytest.mark.integration

STEPS = 60
STEP_MS = 100
SPAN = STEPS * STEP_MS
TOLERANCE = 1.15 * 8 / 9


def authored(amplitude: float) -> list[tuple[float, float]]:
    """The authored canvas-space polyline at every segment boundary."""
    return [
        (480 + amplitude * math.sin(index / 3), 270 + amplitude * math.cos(index / 3))
        for index in range(STEPS + 1)
    ]


def sample_authored(amplitude: float, time: float) -> tuple[float, float]:
    points = authored(amplitude)
    index = min(STEPS - 1, max(0, int(time // STEP_MS)))
    ratio = (time - index * STEP_MS) / STEP_MS
    first, last = points[index], points[index + 1]
    return (
        first[0] + (last[0] - first[0]) * ratio,
        first[1] + (last[1] - first[1]) * ratio,
    )


def project(tmp_path: Path) -> Path:
    directory = tmp_path / "fidelity"
    init_project(directory, "fidelity")
    from PIL import Image as PillowImage

    for asset, color in (("dot_small", (200, 40, 40)), ("dot_big", (40, 200, 40))):
        path = tmp_path / f"{asset}.png"
        PillowImage.new("RGBA", (4, 4), (*color, 255)).save(path)
        import_image(directory, 0 if asset == "dot_small" else 1, asset, path)
    (directory / "scenes" / "main.py").write_text(
        "from beatwright.author import Scene\n"
        "def build(ctx):\n"
        "    return Scene('main', ctx.canvas, ())\n",
        encoding="utf-8",
    )
    (directory / "scenes" / "wiggle.py").write_text(
        "import math\n"
        "from beatwright.author import Fidelity, Image, Timeline, Transform, at_ms, curve, tween\n"
        "def build_timeline(ctx):\n"
        "    items = []\n"
        "    for asset, amplitude, locked in (('dot_small', 1.0, False),\n"
        "                                     ('dot_big', 40.0, False),\n"
        "                                     ('dot_small', 1.0, True)):\n"
        "        points = [(480 + amplitude * math.sin(i / 3), 270 + amplitude * math.cos(i / 3))\n"
        "                  for i in range(61)]\n"
        "        segments = tuple(tween(at_ms(i * 100), at_ms((i + 1) * 100), points[i], points[i + 1])\n"
        "                         for i in range(60))\n"
        "        items.append(Image(f'{asset}_{locked}', (at_ms(0), at_ms(6000)), 4.5, 4.5,\n"
        "                           ctx.asset(asset),\n"
        "                           transform=Transform(position=curve(points[0], segments)),\n"
        "                           fidelity=Fidelity(locked=locked)))\n"
        "    return Timeline(ctx.canvas, tuple(items))\n",
        encoding="utf-8",
    )
    configure_scenes(directory, 2, ["scenes.main"])
    configure_timeline_build(directory, 3, "scenes.wiggle")
    return directory


def run(directory: Path, *arguments: str) -> str:
    return subprocess.run(
        [sys.executable, "-m", "beatwright.cli", *arguments, "--json"],
        check=True,
        capture_output=True,
        text=True,
        cwd=directory,
    ).stdout


def deliver(tmp_path: Path) -> list[dict[str, object]]:
    directory = project(tmp_path)
    receipt = json.loads(run(directory, "compile-timeline", str(directory), "--revision", "4"))[
        "data"
    ]
    delivery = tmp_path / "delivery-project"
    shutil.copytree(directory, delivery, ignore=shutil.ignore_patterns("scenes", ".cache"))
    value = json.loads((delivery / "project.json").read_text())
    del value["scene_build"], value["timeline_build"]
    (delivery / "project.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "output"
    run(
        directory,
        "build",
        str(delivery),
        "--target",
        "osu",
        "--output",
        str(output),
        "--name",
        "fidelity",
        "--timeline",
        str(delivery / "timeline"),
        "--timeline-sha256",
        str(receipt["timeline_sha256"]),
        # The registered timeline is stale in the delivery copy because its
        # source modules are missing.
        "--allow-stale-timeline",
    )
    return read_osb(output / "fidelity.osb")


def moves(sprite: dict[str, object]) -> int:
    return len([command for command in sprite["commands"] if command[0] == "M"])


def amplitude_of(sprite: dict[str, object]) -> float:
    xs = [
        value for command in sprite["commands"] if command[0] == "M" for value in command[3][0::2]
    ]
    return 40.0 if max(xs) - min(xs) > 20 else 1.0


def to_osb(point: tuple[float, float]) -> tuple[float, float]:
    """Project a canvas coordinate onto the osu! 854x480 reference field."""
    return (320 + (point[0] - 480) * 8 / 9, 240 + (point[1] - 270) * 8 / 9)


def test_the_anchor_bound_follows_the_declared_tolerance_and_names_the_cause() -> None:
    from beatwright.targets.osu.timeline import DrawOsuUnsupported, _check_geometry_anchors

    class Asset:
        pixel_width = 8000
        pixel_height = 4

    # On one long sprite, the scale's binary32 rounding times half the asset
    # width moves its corner far past the declared tolerance.
    position = ((987654.321, 987654.123), [])
    scale = ((987654.321, 987654.321), [])
    rotation = ((0.0,), [])
    with pytest.raises(DrawOsuUnsupported) as refusal:
        _check_geometry_anchors(Asset(), position, scale, rotation, 1.15)  # type: ignore[arg-type]
    message = str(refusal.value)
    assert "beyond the declared tolerance of 1.15" in message
    assert "scale rounding dominates" in message
    assert "8000x4" in message

    # The declared tolerance bounds the drift.
    loose = _check_geometry_anchors(Asset(), position, scale, rotation, 1e9)  # type: ignore[arg-type]
    assert loose > 0
    with pytest.raises(DrawOsuUnsupported) as tight:
        _check_geometry_anchors(Asset(), position, scale, rotation, 1e-9)  # type: ignore[arg-type]
    assert "beyond the declared tolerance of 1e-09" in str(tight.value)


def test_peak_activity_names_the_busiest_instant_and_its_sprites() -> None:
    from fractions import Fraction

    from beatwright.targets.osu.planning import peak_activity

    peak = peak_activity(
        [
            (Fraction(0), Fraction(500), "one"),
            (Fraction(250), Fraction(1000), "two"),
            (Fraction(1100), Fraction(1500), "three"),
        ]
    )
    assert peak == {
        "count": 2,
        "at_ms": {"numerator": "250", "denominator": "1"},
        "sprites": ["one", "two"],
    }
    empty = peak_activity([])
    assert empty["count"] == 0 and empty["sprites"] == []
    with pytest.raises(ValueError, match="positive lifetime"):
        peak_activity([(Fraction(500), Fraction(100), "backwards")])


def test_shallow_motion_collapses_and_locked_motion_does_not(tmp_path: Path) -> None:
    sprites = deliver(tmp_path)
    counts = sorted(moves(sprite) for sprite in sprites)
    assert len(counts) == 3
    # A 1 px deviation can be simplified. The locked copy keeps all 60
    # authored tweens. At 40 px, dropping any tween exceeds the tolerance.
    assert counts[0] < 10
    assert counts[1:] == [STEPS, STEPS]


def test_delivered_motion_stays_within_tolerance(tmp_path: Path) -> None:
    sprites = deliver(tmp_path)
    for sprite in sprites:
        amplitude = amplitude_of(sprite)
        for time in range(0, SPAN, 37):
            expected = to_osb(sample_authored(amplitude, float(time)))
            actual = _track(sprite, "M", time, (320.0, 240.0))
            assert math.dist(expected, actual) <= TOLERANCE + 1e-6


def test_locked_motion_is_exact(tmp_path: Path) -> None:
    sprites = deliver(tmp_path)
    locked = next(
        sprite for sprite in sprites if moves(sprite) == STEPS and amplitude_of(sprite) == 1.0
    )
    for time in range(0, SPAN, 37):
        expected = to_osb(sample_authored(1.0, float(time)))
        actual = _track(locked, "M", time, (320.0, 240.0))
        assert math.dist(expected, actual) <= 1e-9
