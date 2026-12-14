"""Check batch camera projection and path capture against installed Geomotif."""

import json
import math
from collections.abc import Callable
from fractions import Fraction
from random import Random
from statistics import median
from struct import Struct
from time import perf_counter_ns

from geomotif.spatial import Camera, Design3, Path3

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import PathFrame, WorldStroke, capture_paths
from beatwright.author.spatial import ScreenEdge, project_edges

type Scene = tuple[str, Camera, Design3]
POINT = Struct(">4d")
WIDTH = 0.015
FRAME_MS = 20
TRIALS = 7


def _scenes() -> tuple[Scene, ...]:
    result = [("empty-design", Camera(), Design3())]
    for orthographic in (False, True):
        near = 0.25
        below = math.nextafter(near, 0.0)
        above = math.nextafter(near, math.inf)
        tiny = math.ulp(0.0)
        camera = Camera(
            eye=(0, 0, 0),
            target=(0, 0, 1),
            near=near,
            focal=0.375 if orthographic else 0.5,
            orthographic=orthographic,
        )
        name = "orthographic" if orthographic else "perspective"
        hidden = Path3(((1, 1, 0), (-1, -1, below)), closed=True)
        result.append((f"hidden-{name}", camera, Design3((hidden,))))
        # Indices 1, 2, 3, 5, 6 are visible and cover both clipping directions.
        crossing = (
            (1, 1, 0),
            (-2, 1, below),
            (2, -1, near),
            (3, 2, above),
            (2, 0, below),
            (-1, 2, 0),
            (-2, -1, 4),
            (-2, -1, 4),
        )
        paths = (
            Path3(()),
            Path3(((0, 0, near),), closed=True),
            hidden,
            Path3(crossing),
            Path3(((0, -2, below), (3, 1, 2), (2, 3, 1)), closed=True),
            Path3(((0, 1, 2), (2, -1, 3), (-1, 0, 5)), closed=True),
            # The first view x underflows to negative zero after scaling.
            Path3(((-tiny, 0, 4), (tiny, 1, 4)), closed=True),
        )
        result.append((f"boundary-{name}", camera, Design3(paths)))

    rng = Random(50731)
    for i in range(24):
        camera = Camera(
            eye=(rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-1, 1)),
            target=(rng.uniform(-2, 2), rng.uniform(-2, 2), 4),
            up=(rng.uniform(-0.3, 0.3), 1, rng.uniform(-0.3, 0.3)),
            roll=rng.uniform(-math.pi, math.pi),
            focal=rng.uniform(0.35, 6),
            near=rng.uniform(0.1, 2),
            orthographic=bool(i % 2),
        )
        generated: list[Path3] = []
        for j in range(rng.randrange(4, 10)):
            points = [
                (rng.uniform(-4, 4), rng.uniform(-3, 3), rng.uniform(-2, 8))
                for _ in range(rng.randrange(18))
            ]
            if points and j % 3 == 0:
                points.insert(1, points[0])
            generated.append(Path3(tuple(points), closed=bool(j % 2)))
        result.append((f"generated-{i}", camera, Design3(tuple(generated))))

    angles = tuple(i * math.tau / 256 for i in range(256))
    dense = []
    for j in range(24):
        radius = 2 + j / 20
        ring = tuple(
            (radius * math.cos(a), radius * math.sin(a), 2 + 1.8 * math.sin(3 * a + j * 0.17))
            for a in angles
        )
        dense.append(Path3(ring, closed=bool(j % 2)))
    camera = Camera(eye=(0.2, -0.3, 0), target=(0.1, 0.2, 5), roll=0.37, focal=1.7, near=0.8)
    return (*result, ("dense", camera, Design3(tuple(dense))))


def _check_edges(scene: Scene) -> int:
    name, camera, design = scene
    expected = tuple(camera.edges(design))
    actual = project_edges(camera, design.paths)
    if not isinstance(actual, tuple):
        raise AssertionError(f"{name} returned {type(actual).__name__}, expected tuple")
    if len(actual) != len(expected):
        raise AssertionError(f"{name} returned {len(actual)} edges, expected {len(expected)}")
    for row, (got, want) in enumerate(zip(actual, expected, strict=True)):
        if (
            not isinstance(got, tuple)
            or len(got) != 4
            or got[:2] != want[:2]
            or any(type(index) is not int for index in got[:2])
        ):
            raise AssertionError(f"{name} row {row} expected edge {want[:2]}, got {got!r}")
        for end, a, b in zip(("start", "end"), got[2:], want[2:], strict=True):
            if (
                not isinstance(a, tuple)
                or len(a) != 4
                or any(type(value) is not float for value in a)
                or POINT.pack(*a) != POINT.pack(*b)
            ):
                raise AssertionError(f"{name} edge {want[:2]} {end} expected {b!r}, got {a!r}")
    return len(expected)


def _check_clips(cases: tuple[Scene, ...]) -> str:
    def draw_batch(now: Fraction, frame: PathFrame) -> None:
        _, camera, design = cases[int(now // FRAME_MS)]
        frame.project(
            camera,
            (
                WorldStroke(f"world/{i}", p.points, width=WIDTH, closed=p.closed)
                for i, p in enumerate(design.paths)
            ),
        )

    def draw_geomotif(now: Fraction, frame: PathFrame) -> None:
        _, camera, design = cases[int(now // FRAME_MS)]
        frame.wireframe("world", camera.edges(design), width=WIDTH)

    canvas = Canvas(640, 480)
    during = at_ms(0), at_ms(len(cases) * FRAME_MS)
    fps = 1000 // FRAME_MS
    expected = capture_paths(draw_geomotif, canvas=canvas, during=during, fps=fps)
    actual = capture_paths(draw_batch, canvas=canvas, during=during, fps=fps)
    if actual.sha256 != expected.sha256:
        for i, (name, _, _) in enumerate(cases):
            now = i * FRAME_MS
            a, b = actual.inspect(now).sha256, expected.inspect(now).sha256
            if a != b:
                raise AssertionError(f"{name} frame SHA-256 expected {b}, got {a}")
        raise AssertionError(f"clip SHA-256 expected {expected.sha256}, got {actual.sha256}")
    return actual.sha256


def _time_edges(scene: Scene, visible: int) -> dict[str, object]:
    _, camera, design = scene
    paths = design.paths
    methods: tuple[tuple[str, Callable[[], tuple[ScreenEdge, ...]]], ...] = (
        ("geomotif", lambda: tuple(camera.edges(design))),
        ("batch", lambda: project_edges(camera, paths)),
    )
    samples: dict[str, list[int]] = {name: [] for name, _ in methods}
    for trial in range(TRIALS):
        for name, project in methods[:: (-1 if trial % 2 else 1)]:
            start = perf_counter_ns()
            edges = project()
            elapsed = perf_counter_ns() - start
            if len(edges) != visible:
                raise AssertionError(
                    f"dense {name} returned {len(edges)} edges, expected {visible}"
                )
            samples[name].append(elapsed)
            del edges
    return {
        "scope": "dense visible edge tuple materialization with prebuilt camera and geometry",
        "paths": len(paths),
        "vertices": sum(len(p.points) for p in paths),
        "visible_edges": visible,
        "trials_per_route": TRIALS,
        "median_ms": {name: round(median(times) / 1e6, 3) for name, times in samples.items()},
    }


def _main() -> None:
    cases = _scenes()
    counts = [_check_edges(scene) for scene in cases]
    digest = _check_clips(cases)
    summary = {
        "ok": True,
        "scenes": len(cases),
        "paths": sum(len(design.paths) for _, _, design in cases),
        "visible_edges": sum(counts),
        "clip_frames": len(cases),
        "clip_sha256": digest,
        "timing": _time_edges(cases[-1], counts[-1]),
    }
    print(json.dumps(summary, separators=(",", ":")))


if __name__ == "__main__":
    try:
        _main()
    except AssertionError as error:
        print(json.dumps({"ok": False, "error": str(error)}, separators=(",", ":")))
        raise SystemExit(1) from None
