"""Pooled rows share delivery policies and retain their own windows."""

from __future__ import annotations

import json
from itertools import pairwise
from pathlib import Path
from textwrap import dedent

import pytest
from PIL import Image as PillowImage

from beatwright.compiler.config import configure_scenes, configure_timeline_build
from beatwright.project import init_project
from beatwright.project.assets import import_image
from beatwright.targets.osu.readback import _track, read_osb
from test_compiled_timeline_example import cli

pytestmark = pytest.mark.integration


def compile_fixture(tmp_path: Path, timeline_builder: str) -> Path:
    directory = tmp_path / "project"
    init_project(directory, "pooled fidelity")
    dot = tmp_path / "dot.png"
    PillowImage.new("RGBA", (4, 4), (255, 255, 255, 255)).save(dot)
    import_image(directory, 0, "dot", dot)
    (directory / "scenes" / "main.py").write_text(
        "from beatwright.author import Fidelity, Image, Scene, Timeline, Transform, at_ms, curve, tween\n"
        "from beatwright.compiler.worker import CodeContext\n"
        "\n"
        "def build(ctx: CodeContext) -> Scene:\n"
        "    return Scene('main', ctx.canvas, ())\n" + dedent(timeline_builder),
        encoding="utf-8",
    )
    configure_scenes(directory, 1, ["scenes.main"])
    configure_timeline_build(directory, 2, "scenes.main")
    compiled = cli("timeline", "compile", str(directory), "--revision", "3")
    assert compiled.returncode == 0, compiled.stderr
    return directory


def test_pooled_sprites_share_equivalent_fidelity_and_keep_their_own_edges(tmp_path: Path) -> None:
    directory = compile_fixture(
        tmp_path,
        """
        def build_timeline(ctx: CodeContext) -> Timeline:
            policy = Fidelity(anchors=(at_ms(10), at_ms(30)))
            equivalent = Fidelity(anchors=(at_ms(30), at_ms(10), at_ms(30)))
            art = ctx.asset("dot")
            items = []
            for i in range(65):
                start = i * 10
                times = [at_ms(start + step * 10) for step in range(7)]
                points = [(480 + (i + step) * 9 / 8, 270) for step in range(7)]
                position = curve(points[0], tuple(
                    tween(times[k], times[k + 1], points[k], points[k + 1]) for k in range(6)
                ))
                items.append(Image(
                    f"dot_{i}", [(times[0], times[2]), (times[4], times[6])],
                    4.5, 4.5, art, transform=Transform(position=position),
                    fidelity=equivalent if i % 2 else None,
                ))
            return Timeline(ctx.canvas, tuple(items), fidelity=policy)
        """,
    )
    manifest = json.loads((directory / "timeline" / "manifest.json").read_text(encoding="utf-8"))
    output = tmp_path / "osu"
    built = cli(
        "build", str(directory), "--target", "osu", "--output", str(output), "--name", "dots"
    )
    assert built.returncode == 0, (len(manifest["fidelity"]), built.stderr)
    assert len(manifest["fidelity"]) == 1
    assert manifest["fidelity"][0]["anchors_ms"] == [10, 30]
    rows = [row for page in manifest["pages"] for row in page["rows"]]
    assert [(row["ordinal"], row["id"], row["fidelity"]) for row in rows] == [
        (i, f"dot_{i}", 0) for i in range(65)
    ]

    sprites = read_osb(output / "dots.osb")
    assert len(sprites) == 65
    assert len({sprite["path"] for sprite in sprites}) == 1
    for i, (row, sprite) in enumerate(zip(rows, sprites, strict=True)):
        start = i * 10
        assert row["windows"] == [[start, start + 20], [start + 40, start + 60]]
        assert sprite["x"] == 320 + i
        assert [
            _track(sprite, "F", start + offset, (1,))[0] for offset in (0, 19, 20, 39, 40, 59, 60)
        ] == [1, 1, 0, 0, 1, 1, 0]
        # Drop intermediate keys from linear motion, keeping authored anchors and
        # this sprite's own window edges even when other sprites overlap.
        keep = {start, start + 20, start + 40, start + 60}
        keep.update(anchor for anchor in (10, 30) if start < anchor < start + 60)
        assert [(first, last) for code, first, last, _, _ in sprite["commands"] if code == "M"] == (
            list(pairwise(sorted(keep)))
        )


def test_osu_delivery_refuses_more_than_64_distinct_fidelity_policies(tmp_path: Path) -> None:
    directory = compile_fixture(
        tmp_path,
        """
        def build_timeline(ctx: CodeContext) -> Timeline:
            art = ctx.asset("dot")
            during = (at_ms(0), at_ms(100))
            anchor = (at_ms(1),)
            policies = [Fidelity(anchors=(at_ms(i),)) for i in range(1, 63)]
            policies.extend((
                Fidelity(anchors=anchor, pixel_tolerance=1),
                Fidelity(anchors=anchor, opacity_tolerance=0.01),
                Fidelity(anchors=anchor, locked=True),
            ))
            return Timeline(ctx.canvas, tuple(
                Image(f"dot_{i}", during, 4.5, 4.5, art, fidelity=policy)
                for i, policy in enumerate(policies)
            ))
        """,
    )
    manifest = json.loads((directory / "timeline" / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["fidelity"]) == 65
    output = tmp_path / "osu"
    refused = cli("build", str(directory), "--target", "osu", "--output", str(output))
    assert refused.returncode == 1
    assert json.loads(refused.stderr)["error"]["message"] == "Invalid timeline fidelity classes"
    assert not output.exists()


def test_triplets_round_only_at_storyboard_delivery(tmp_path: Path) -> None:
    directory = compile_fixture(
        tmp_path,
        """
        from fractions import Fraction

        def build_timeline(ctx: CodeContext) -> Timeline:
            times = [at_ms(t) for t in (1, Fraction(625, 3), Fraction(625, 2), 501)]
            points = [(480 + float(t.resolve()) * 0.009, 270) for t in times]
            motion = curve(points[0], tuple(
                tween(times[i], times[i + 1], points[i], points[i + 1]) for i in range(3)
            ))
            return Timeline(ctx.canvas, (Image(
                "dot", (times[0], times[-1]), 4.5, 4.5, ctx.asset("dot"),
                transform=Transform(position=motion),
            ),), fidelity=Fidelity(anchors=tuple(times), time_tolerance_ms=0.5))
        """,
    )
    manifest = directory / "timeline/manifest.json"
    source = manifest.read_bytes()
    assert json.loads(source)["fidelity"][0]["anchors_ms"] == [1, [625, 3], [625, 2], 501]
    output = tmp_path / "osu"
    result = cli("build", "osu", str(directory), "--output", str(output), "--name", "dots")
    assert result.returncode == 0, result.stderr
    assert manifest.read_bytes() == source
    assert json.loads((output / "manifest.json").read_bytes())["worst_time_error_ms"] == 0.5
    (sprite,) = read_osb(output / "dots.osb")
    # Rounding 311.5 locally from an odd start would put this key at 313.
    assert [(a, b) for code, a, b, _, _ in sprite["commands"] if code == "M"] == [
        (1, 208),
        (208, 312),
        (312, 501),
    ]


@pytest.mark.parametrize(
    ("tolerance", "error"),
    [(0, "integer millisecond"), (0.1, "exceeds time_tolerance_ms"), (0.5, "collide")],
)
def test_unrepresentable_beats_leave_no_delivery(
    tmp_path: Path, tolerance: float, error: str
) -> None:
    directory = compile_fixture(
        tmp_path,
        f"""
        from fractions import Fraction

        def build_timeline(ctx: CodeContext) -> Timeline:
            return Timeline(ctx.canvas, (Image(
                "dot", (at_ms(2), at_ms(80)), 4.5, 4.5, ctx.asset("dot"),
            ),), fidelity=Fidelity(locked=True, anchors=(at_ms(Fraction(7, 3)),),
                time_tolerance_ms={tolerance}))
        """,
    )
    output = tmp_path / "osu"
    result = cli("build", "osu", str(directory), "--output", str(output))
    assert result.returncode != 0
    assert error in result.stderr
    assert not output.exists()
