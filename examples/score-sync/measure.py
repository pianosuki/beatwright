"""Measure camera error and refit cost before exporting Score Sync."""

from __future__ import annotations

import cmath
import json
import time
from bisect import bisect_right
from fractions import Fraction
from typing import Literal, NamedTuple, Self

from template.scenes.animation import ADAPTIVE_PX, FIT_PX, STEP_MS, WIDTH, projection, world
from template.scenes.score import ATTACKS, BPM, DURATION_MS

from beatwright.author import (
    Canvas,
    Curve,
    Ease,
    Fidelity,
    Image,
    Instant,
    PropertyValue,
    Tween,
    at_ms,
)
from beatwright.author.spatial import ScreenEdge, WireframeCapture, sample_wireframe

CANVAS = Canvas(960, 540)
ATTACK_MS = tuple(t * 60_000 / BPM for t in ATTACKS)
BEATS = (*tuple(at_ms(t) for t in ATTACK_MS), at_ms(DURATION_MS))
DURATION = BEATS[-1].resolve()


def _value(v: PropertyValue) -> complex:
    if isinstance(v, tuple):
        return complex(*v)
    if hasattr(v, "radians"):
        return complex(v.radians)
    raise ValueError("Expected a position, scale or angle")


class _Track(NamedTuple):
    times: list[float]
    values: list[complex]

    def at(self: Self, t: float) -> complex:
        i = bisect_right(self.times, t) - 1
        if i == len(self.times) - 1:
            return self.values[-1]
        u = (t - self.times[i]) / (self.times[i + 1] - self.times[i])
        return self.values[i] + u * (self.values[i + 1] - self.values[i])


def _track(curve: object) -> _Track:
    if not isinstance(curve, Curve):
        raise ValueError("Expected a wireframe curve")
    track = _Track([0.0], [_value(curve.default)])
    for segment in curve.segments:
        if (
            not isinstance(segment, Tween)
            or not isinstance(segment.end, Instant)
            or segment.ease != Ease.LINEAR
        ):
            raise ValueError("Expected a linear tween")
        track.times.append(float(segment.end.resolve()))
        track.values.append(_value(segment.to_value))
    return track


class _Stroke(NamedTuple):
    position: _Track
    scale: _Track
    angle: _Track
    half_pixel: float

    def corners(self: Self, t: float) -> tuple[complex, ...]:
        c = self.position.at(t)
        s = self.scale.at(t)
        z = cmath.rect(self.half_pixel, self.angle.at(t).real)
        dx, dy = z * s.real, z * s.imag * 1j
        return c - dx - dy, c + dx - dy, c + dx + dy, c - dx + dy


def _stroke(line: Image) -> _Stroke:
    pose = line.transform
    return _Stroke(_track(pose.position), _track(pose.scale), _track(pose.rotation), line.width / 2)


def _reference(edge: ScreenEdge) -> tuple[complex, ...]:
    # Derive corners from projected endpoints to keep the check independent of the fit.
    _, _, a, b = edge
    x, y = CANVAS.center
    start, end = complex(x + a[0], y - a[1]), complex(x + b[0], y - b[1])
    direction = end - start
    normal = direction / abs(direction) * 1j * WIDTH * (a[3] + b[3]) / 4
    return start - normal, end - normal, end + normal, start + normal


def measure() -> dict[str, object]:
    """Compare two fits of the same regular capture and one adaptive fit."""
    project = projection(DURATION)
    reference_pose = world(DURATION)
    captures: dict[str, object] = {}
    fits: dict[str, dict[str, float]] = {}
    strokes: dict[str, dict[tuple[int, int], _Stroke]] = {}

    def capture(name: str, budget: float | None) -> WireframeCapture:
        begin = time.process_time()
        result = sample_wireframe(
            canvas=CANVAS,
            during=(BEATS[0], BEATS[-1]),
            project=project,
            width=WIDTH,
            step_ms=STEP_MS,
            adaptive_px=budget,
            fidelity=Fidelity(pixel_tolerance=0.36, anchors=BEATS, time_tolerance_ms=0.5),
        )
        captures[name] = {
            "cpu_s": time.process_time() - begin,
            "projections": result.projections,
            "retained": len(result.times),
        }
        return result

    def fit(name: str, source: WireframeCapture, method: Literal["split", "corridor"]) -> None:
        begin = time.process_time()
        lines = source.images("vault", pixel="sha256:" + "0" * 64, fit=method, fit_px=FIT_PX)
        cpu_s = time.process_time() - begin
        tracks = {}
        for line in lines:
            _, path, edge, piece, start = line.id.split("/")
            if piece != "0" or start != "0" or line.during != (BEATS[0], BEATS[-1]):
                raise ValueError("This measurement expects one uninterrupted image per edge")
            tracks[int(path), int(edge)] = _stroke(line)
        strokes[name] = tracks
        count = sum(
            len(t.times) - 1 for s in tracks.values() for t in (s.position, s.scale, s.angle)
        )
        fits[name] = {
            "cpu_s": cpu_s,
            "segments": count,
            "maximum_px": 0.0,
            "at_ms": 0.0,
            "mean_px": 0.0,
            "attack_px": 0.0,
        }

    regular = capture("regular", None)
    fit("split", regular, "split")
    fit("corridor", regular, "corridor")
    fit("adaptive", capture("adaptive", ADAPTIVE_PX), "corridor")

    # Triplets can fall between the regular probes. Check each attack at its
    # exact time and count coincident probes only once in the mean.
    attacks = set(ATTACK_MS)
    grid = {Fraction(i, 2) for i in range(0, DURATION_MS * 2, 25)}
    samples = sorted(grid | attacks)
    for ms in samples:
        camera, drawing = reference_pose(ms)
        reference = {e[:2]: _reference(e) for e in camera.edges(drawing)}
        for name, lines in strokes.items():
            if lines.keys() != reference.keys():
                raise ValueError(f"Visible edges disagree at {ms} ms")
            errors = [
                max(
                    abs(a - b) for a, b in zip(line.corners(float(ms)), reference[key], strict=True)
                )
                for key, line in lines.items()
            ]
            report = fits[name]
            report["mean_px"] += sum(errors) / (len(samples) * len(lines))
            if max(errors) > report["maximum_px"]:
                report.update(maximum_px=max(errors), at_ms=float(ms))
            if ms in attacks:
                report["attack_px"] = max(report["attack_px"], max(errors))
    return {
        "instants": len(samples),
        "attacks": len(attacks),
        "off_grid_attacks": len(attacks - grid),
        "step_ms": STEP_MS,
        "adaptive_px": ADAPTIVE_PX,
        "fit_px": FIT_PX,
        "captures": captures,
        "fits": fits,
    }


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))
