"""Project moving wireframes onto a timeline of images.

The geometry provider can be Geomotif's Camera.edges or any callable returning
the same tuples. No geometry package is needed to read a compiled timeline.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from fractions import Fraction
from itertools import pairwise
from struct import Struct
from typing import Literal, NamedTuple, Protocol, Self

from beatwright.author import (
    MAX_TIMELINE_ITEMS,
    Canvas,
    Curve,
    Duration,
    Fidelity,
    Image,
    Instant,
    PropertyValue,
    Transform,
    at_ms,
    rad,
)
from beatwright.author.effects import _simplify, keyframes
from beatwright.compiler.motion import MotionSession
from beatwright.compiler.path_paint import Camera3 as Camera3
from beatwright.compiler.path_paint import (
    Geometry,
    PathCancellation,
    Point3,
    WireProjector,
    WireRows,
    batch_edges,
    camera_view,
)
from beatwright.model.ir.curves import identifier

type ScreenPoint = tuple[float, float, float, float]
type ScreenEdge = tuple[int, int, ScreenPoint, ScreenPoint]
type _Key = tuple[int, int, int]
type _Detail = Callable[[int, int], Iterable[Instant]]
type _Fit = Literal["split", "corridor"]

# An imported one-pixel square at the timeline's native scale.
_PIXEL = 9 / 8
_ROW = Struct("<5d")
_INDEX = Struct("<III")
_MAX_FRAMES = 16385
_DEFAULT_POSES = 2_000_000


class WorldPath(Protocol):
    """A polyline in world units with an optional implicit closing edge."""

    @property
    def points(self: Self) -> tuple[Point3, ...]:
        """World coordinates in drawing order."""
        ...

    @property
    def closed(self: Self) -> bool:
        """Whether the final vertex connects back to the first."""
        ...


def _geometry(paths: Iterable[WorldPath], cancel: PathCancellation | None) -> Geometry:
    if cancel is not None:
        cancel.check()
    rows = []
    count = 0
    for i, path in enumerate(paths):
        if i >= 16_384:
            raise ValueError("Projection exceeds 16384 paths")
        if cancel is not None:
            cancel.check()
        points, closed = path.points, path.closed
        if not isinstance(points, tuple) or type(closed) is not bool:
            raise TypeError("A world path needs a point tuple and a boolean closed flag")
        count += len(points)
        if count > 65_536:
            raise ValueError("Projection exceeds 65536 world vertices")
        rows.append((points, closed))
    return tuple(rows)


def project_edges(
    camera: Camera3, paths: Iterable[WorldPath], *, cancel: PathCancellation | None = None
) -> tuple[ScreenEdge, ...]:
    """Clip and project a batch of paths, keeping original path and edge indices.

    Pass camera and design.paths from Geomotif. Points are centered and y-up,
    with camera depth and transverse scale. A closed path of three or more
    points includes its last-to-first edge. Isolated points produce no edges.
    """
    if cancel is not None:
        cancel.check()
    edges = batch_edges(camera_view(camera), _geometry(paths, cancel), cancel)
    if cancel is not None:
        cancel.check()
    return edges


@dataclass(frozen=True, slots=True)
class WorldProjection:
    """Supply a camera and ordered paths at each requested song time in milliseconds.

    Call the projection directly to inspect individual edges. Pass it as
    `project` to `wireframe` or `sample_wireframe` to keep adaptive probes in
    packed form. Use a plain callback when you need to edit screen edges.
    """

    sample: Callable[[Fraction], tuple[Camera3, Iterable[WorldPath]]]
    cancel: PathCancellation | None = None

    def __call__(self: Self, ms: Fraction) -> tuple[ScreenEdge, ...]:
        """Inspect the indexed, clipped endpoints in one view."""
        if self.cancel is not None:
            self.cancel.check()
        camera, paths = self.sample(ms)
        return project_edges(camera, paths, cancel=self.cancel)


def trail[T](
    position: Callable[[Fraction], T],
    *,
    now: int | Fraction,
    start: Instant,
    span: Duration,
    segments: int,
) -> tuple[T, ...]:
    """Sample positions from `now` backward over a positive span in milliseconds.

    Pass the callback's exact time as `now`. Before `start`, return an empty
    tuple. Otherwise return `segments + 1` points, repeating the start point
    for samples before `start`. Project them with the camera at `now`.
    """
    if type(segments) is not int or not 1 <= segments <= MAX_TIMELINE_ITEMS:
        raise ValueError(f"trail segments must be an integer in [1, {MAX_TIMELINE_ITEMS}]")
    if not isinstance(start, Instant) or not isinstance(span, Duration):
        raise TypeError("trail requires an Instant start and a Duration span")
    current = at_ms(now).resolve()
    step = (at_ms(0) + span).resolve() / segments
    if step <= 0:
        raise ValueError("trail span must be positive")
    first = start.resolve()
    if current < first:
        return ()
    points = []
    for index in range(segments + 1):
        t = current - index * step
        if t <= first:
            points.extend([position(first)] * (segments + 1 - index))
            break
        points.append(position(t))
    return tuple(points)


class WireStroke(NamedTuple):
    """A visible run identified by path, edge and taper piece."""

    path: int
    edge: int
    piece: int
    image: Image


class _Pose(NamedTuple):
    center: tuple[float, float]
    scale: tuple[float, float]
    angle: float


def _samples(
    during: tuple[Instant, Instant], step_ms: int, fidelity: Fidelity | None, prefer_anchors: bool
) -> list[Fraction]:
    if type(step_ms) is not int or step_ms < 1:
        raise ValueError("wireframe step_ms must be a positive integer")
    start, end = (t.resolve() for t in during)
    if end <= start:
        raise ValueError("wireframe requires an increasing time window")
    count = math.ceil((end - start) / step_ms)
    if count >= _MAX_FRAMES:
        raise ValueError("wireframe exceeds 16384 time steps, split the shot or raise step_ms")
    samples = {start + i * step_ms for i in range(count)}
    samples.add(end)
    if type(prefer_anchors) is not bool:
        raise ValueError("wireframe prefer_anchors must be a boolean")
    if fidelity is not None:
        anchors = {t.resolve() for t in fidelity.anchors if isinstance(t, Instant)}
        anchors = {t for t in anchors if start < t < end}
        if prefer_anchors and fidelity.time_tolerance_ms and not fidelity.locked:
            # Replace only regular grid samples. Keep authored instants distinct
            # so export can check for collisions on the delivery clock.
            for anchor in anchors:
                tick = round(anchor)
                if start < tick < end and abs(anchor - tick) <= fidelity.time_tolerance_ms:
                    samples.discard(Fraction(tick))
        samples.update(anchors)
    if len(samples) > _MAX_FRAMES:
        raise ValueError("wireframe exceeds 16385 projections including anchors")
    return sorted(samples)


def _checked_edges(edges: Iterable[ScreenEdge], time: Fraction) -> Iterator[ScreenEdge]:
    seen: set[tuple[int, int]] = set()
    for path, edge, a, b in edges:
        if type(path) is not int or type(edge) is not int or min(path, edge) < 0:
            raise ValueError("wireframe path and edge indices must be nonnegative integers")
        if (path, edge) in seen:
            raise ValueError(f"wireframe duplicate edge {(path, edge)} at {time} ms")
        seen.add((path, edge))
        _, _, az, sa = a
        _, _, bz, sb = b
        if not all(map(math.isfinite, (*a, *b))) or min(az, bz, sa, sb) <= 0:
            raise ValueError("wireframe requires finite points with positive depth and scale")
        yield path, edge, a, b


def _poses(
    edges: Iterable[ScreenEdge],
    center: tuple[float, float],
    time: Instant,
    width: float,
    pieces: int,
) -> Iterable[tuple[_Key, _Pose]]:
    for path, edge, a, b in _checked_edges(edges, time.resolve()):
        ax, ay, _, sa = a
        bx, by, _, sb = b
        dx, dy = bx - ax, ay - by
        length = math.hypot(dx, dy)
        if not length:
            continue
        angle = math.atan2(dy, dx)
        for index in range(pieces):
            u = (index + 0.5) / pieces
            position = center[0] + ax + u * dx, center[1] - ay + u * dy
            # Reciprocal depth varies linearly along a projected straight line.
            thickness = width * ((1 - u) * sa + u * sb)
            scale = length / (pieces * _PIXEL), thickness / _PIXEL
            if not all(map(math.isfinite, (*position, *scale))) or min(scale) <= 0:
                raise ValueError("wireframe projected pose exceeds floating-point range")
            yield (path, edge, index), _Pose(position, scale, angle)


type _Frame = dict[_Key, _Pose]
type _View = _Frame | WireRows


def _retained(frame: _View) -> _Frame:
    if not isinstance(frame, WireRows):
        return frame
    return {
        (path, edge, piece): _Pose((x, y), (w, h), angle)
        for (path, edge, piece), (x, y, w, h, angle) in zip(
            _INDEX.iter_unpack(frame.keys), _ROW.iter_unpack(frame.poses), strict=True
        )
    }


def _midpoint(left: Fraction, right: Fraction) -> Fraction | None:
    if right - left <= 1:
        return None
    if left.denominator == right.denominator == 1:
        return Fraction((left + right) // 2)
    return (left + right) / 2


def _rectangles(frame: _View, order: _View) -> bytes | None:
    if isinstance(frame, WireRows):
        # Native projection always visits paths in source order. A different
        # key sequence therefore means that visibility changed.
        if isinstance(order, WireRows) and frame.keys == order.keys:
            return frame.probes
        return None
    if isinstance(order, WireRows) or frame.keys() != order.keys():
        return None
    half = _PIXEL / 2
    return b"".join(
        _ROW.pack(*p.center, half * p.scale[0], half * p.scale[1], p.angle)
        for p in map(frame.__getitem__, order)
    )


def _refine(
    left: Fraction,
    right: Fraction,
    start: _View,
    end: _View,
    sample: Callable[[Fraction], _View],
    limit: float,
    session: MotionSession,
    middle: _View | None = None,
) -> Iterator[tuple[Fraction, _View]]:
    mid = _midpoint(left, right)
    if mid is None:
        return
    if middle is None:
        middle = sample(mid)
    # A pulse can cross the linear path at the midpoint. Quarter probes
    # double as the child midpoints, so no camera time needs a second call.
    early, late = _midpoint(left, mid), _midpoint(mid, right)
    first = sample(early) if early is not None else None
    last = sample(late) if late is not None else None
    probes = [(mid, middle)]
    if early is not None and first is not None:
        probes.append((early, first))
    if late is not None and last is not None:
        probes.append((late, last))
    a, b = _rectangles(start, start), _rectangles(end, start)
    if a is not None and b is not None:
        for ms, frame in probes:
            check = _rectangles(frame, start)
            if check is None or session.needs_sample(
                a, b, check, float((ms - left) / (right - left)), limit
            ):
                break
        else:
            return
    yield from _refine(left, mid, start, middle, sample, limit, session, first)
    yield mid, middle
    yield from _refine(mid, right, middle, end, sample, limit, session, last)


class _Run(NamedTuple):
    key: _Key
    start: int
    stop: int
    poses: bytes


def _ticks(times: tuple[Instant, ...]) -> tuple[int, ...] | None:
    # Every tick and every difference must be exactly representable in binary64.
    # Otherwise, keep the rational clock and fit with the Python splitter.
    start = times[0].resolve()
    offsets = [t.resolve() - start for t in times]
    units = 1
    for offset in offsets:
        units = math.lcm(units, offset.denominator)
        if units * offsets[-1] > 2**53:
            return None
    return tuple(t.numerator * (units // t.denominator) for t in offsets)


def _motion(
    poses: bytes,
    times: tuple[Instant, ...],
    fit_px: float,
    anchors: set[Fraction],
    ticks: tuple[int, ...] | None,
    session: MotionSession,
) -> Transform:
    clock = [t.resolve() for t in times]
    pinned = {i for i, value in enumerate(clock) if value in anchors}
    component = fit_px / (2 * math.sqrt(2))
    # Translation gets half the corner budget. Scale and rotation share the
    # rest. The distance moved by a turn is at most the radius times its angle.
    if ticks is not None and len(times) > 2:
        xy, size, angle = bytearray(), bytearray(), bytearray()
        for i, (x, y, w, h, r) in enumerate(_ROW.iter_unpack(poses)):
            tick = ticks[i] - ticks[0]
            move = 0.0 if i in pinned else component
            scale = move / _PIXEL
            turn = 0.0 if i in pinned else fit_px / (2 * _PIXEL * math.hypot(w, h))
            xy.extend(_ROW.pack(tick, x, y, move, move))
            # Keep the fitted width positive even for subpixel lines.
            size.extend(_ROW.pack(tick, w, h, min(w / 2, scale), min(h / 2, scale)))
            angle.extend(_ROW.pack(tick, r, 0.0, turn, turn))
        return Transform(
            position=keyframes([(times[i], (x, y)) for i, x, y in session.fit(bytes(xy))]),
            scale=keyframes([(times[i], (w, h)) for i, w, h in session.fit(bytes(size))]),
            rotation=keyframes([(times[i], rad(r)) for i, r, _ in session.fit(bytes(angle))]),
        )

    def track(values: list[PropertyValue], tolerance: float) -> Curve:
        indices = (
            _simplify(clock, values, tolerance, pinned)
            if fit_px and len(times) > 2
            else range(len(times))
        )
        return keyframes([(times[i], values[i]) for i in indices])

    rows = list(_ROW.iter_unpack(poses))
    radius = max(math.hypot(w, h) for _, _, w, h, _ in rows) * _PIXEL / 2
    return Transform(
        position=track([(x, y) for x, y, _, _, _ in rows], component),
        scale=track([(w, h) for _, _, w, h, _ in rows], component / _PIXEL),
        rotation=track([rad(r) for _, _, _, _, r in rows], fit_px / (4 * radius)),
    )


def _check_fit(fit: _Fit, fit_px: float, fidelity: Fidelity | None) -> None:
    if fit not in ("split", "corridor"):
        raise ValueError("wireframe fit must be split or corridor")
    if not math.isfinite(fit_px) or fit_px < 0:
        raise ValueError("wireframe fit_px must be finite and nonnegative")
    if fit_px and fidelity is not None and fidelity.locked:
        raise ValueError("wireframe fit_px must be zero for locked fidelity")


@dataclass(frozen=True, slots=True)
class WireframeCapture:
    """Projected motion with one clock shared by all visible runs."""

    times: tuple[Instant, ...]
    projections: int
    fidelity: Fidelity | None
    _runs: tuple[_Run, ...] = field(repr=False)
    _detail: frozenset[Fraction] = field(default=frozenset(), repr=False)

    def images(
        self: Self,
        name: str,
        *,
        pixel: str,
        fit_px: float = 0.0,
        fit: _Fit = "split",
        keep_detail: _Detail | None = None,
        order: int = 0,
    ) -> tuple[Image, ...]:
        """Fit the recorded projections and return images without resampling."""
        return tuple(
            stroke.image
            for stroke in self.strokes(
                name, pixel=pixel, fit_px=fit_px, fit=fit, keep_detail=keep_detail, order=order
            )
        )

    def strokes(
        self: Self,
        name: str,
        *,
        pixel: str,
        fit_px: float = 0.0,
        fit: _Fit = "split",
        keep_detail: _Detail | None = None,
        order: int = 0,
    ) -> Iterator[WireStroke]:
        """Yield fitted images with stable source indices for per-edge styling.

        keep_detail(path, edge) selects which secondary instants to protect
        during delivery. All pieces and visible runs of one edge share the
        selection. The native fit always protects the full set.
        """
        identifier(name)
        _check_fit(fit, fit_px, self.fidelity)
        anchors = {
            t.resolve()
            for t in (self.fidelity.anchors if self.fidelity else ())
            if isinstance(t, Instant)
        }
        ticks = _ticks(self.times) if fit_px and fit == "corridor" else None
        session = MotionSession()
        policies: dict[tuple[int, int], Fidelity] = {}
        if keep_detail is not None and (self.fidelity is None or self.fidelity.locked):
            raise ValueError("keep_detail requires an unlocked Fidelity")
        for run in self._runs:
            path, edge, piece = run.key
            policy = self.fidelity
            if keep_detail is not None and policy is not None:
                if (path, edge) not in policies:
                    selected = set()
                    for cue in keep_detail(path, edge):
                        if not isinstance(cue, Instant) or cue.resolve() not in anchors:
                            raise ValueError("keep_detail must return captured anchor instants")
                        selected.add(cue.resolve())
                    policies[path, edge] = replace(
                        policy,
                        anchors=tuple(
                            a
                            for a in policy.anchors
                            if not isinstance(a, Instant)
                            or a.resolve() not in self._detail
                            or a.resolve() in selected
                        ),
                    )
                policy = policies[path, edge]
            start = self.times[run.start]
            span = slice(run.start, run.start + len(run.poses) // _ROW.size)
            times = self.times[span]
            yield WireStroke(
                path,
                edge,
                piece,
                Image(
                    f"{name}/{path}/{edge}/{piece}/{start.resolve()}",
                    (start, self.times[run.stop]),
                    _PIXEL,
                    _PIXEL,
                    pixel,
                    transform=_motion(
                        run.poses,
                        times,
                        fit_px,
                        anchors,
                        ticks[span] if ticks is not None else None,
                        session,
                    ),
                    fidelity=policy,
                    order=order,
                ),
            )


def sample_wireframe(
    *,
    canvas: Canvas,
    during: tuple[Instant, Instant],
    project: Callable[[Fraction], Iterable[ScreenEdge]],
    width: float,
    step_ms: int = 40,
    pieces: int = 1,
    adaptive_px: float | None = None,
    max_poses: int = _DEFAULT_POSES,
    fidelity: Fidelity | None = None,
    detail_anchors: Iterable[Instant] = (),
    prefer_anchors: bool = False,
) -> WireframeCapture:
    """Sample projected strokes for reuse at different fitting tolerances.

    With adaptive_px, the engine checks the projected corners between regular
    samples. The callback must return the same frame for a given time in any
    order. Integer millisecond intervals stay on the integer grid. max_poses
    limits the total number of retained stroke samples across the drawing.

    With prefer_anchors and a positive time tolerance, a fractional anchor
    can replace an interior whole-millisecond grid point it rounds to.
    Locked captures, shot boundaries and other anchors stay intact.

    detail_anchors add protected samples to the native fit. By default the
    exported images also protect all of them. Pass keep_detail to strokes
    or images to narrow that set per edge. Fidelity.anchors always apply.
    """
    if type(max_poses) is not int or max_poses < 1:
        raise ValueError("wireframe max_poses must be a positive integer")
    if not math.isfinite(width) or width <= 0:
        raise ValueError("wireframe width must be positive and finite")
    if type(pieces) is not int or not 1 <= pieces <= MAX_TIMELINE_ITEMS:
        raise ValueError(f"wireframe pieces must be an integer in [1, {MAX_TIMELINE_ITEMS}]")
    if adaptive_px is not None:
        if not math.isfinite(adaptive_px) or adaptive_px <= 0:
            raise ValueError("wireframe adaptive_px must be positive and finite")
        if fidelity is not None and fidelity.locked:
            raise ValueError("wireframe adaptive_px cannot discard probes with locked fidelity")
    details: set[Fraction] = set()
    for cue in detail_anchors:
        if not isinstance(cue, Instant):
            raise ValueError("detail_anchors requires at_ms(...) times")
        details.add(cue.resolve())
        if len(details) > _MAX_FRAMES:
            raise ValueError("wireframe exceeds 16385 detail anchors")
    if details:
        fidelity = fidelity or Fidelity()
        primary = {t.resolve() for t in fidelity.anchors if isinstance(t, Instant)}
        details.difference_update(primary)
        fidelity = replace(fidelity, anchors=tuple(at_ms(t) for t in sorted(primary | details)))
    times = _samples(during, step_ms, fidelity, prefer_anchors)
    count = 0

    # A subclass may override __call__ to change the projected edges.
    packed = WireProjector() if type(project) is WorldProjection else None

    def sample(ms: Fraction) -> _View:
        nonlocal count
        count += 1
        if count > _MAX_FRAMES:
            raise ValueError("wireframe exceeds 16385 projections, split the shot or raise step_ms")
        if packed is not None and isinstance(project, WorldProjection):
            if project.cancel is not None:
                project.cancel.check()
            camera, paths = project.sample(ms)
            return packed.project(
                camera_view(camera),
                _geometry(paths, project.cancel),
                (canvas.center, width, pieces, _PIXEL),
                project.cancel,
            )
        frame: _Frame = {}
        for key, pose in _poses(project(ms), canvas.center, at_ms(ms), width, pieces):
            if len(frame) >= MAX_TIMELINE_ITEMS:
                raise ValueError(f"wireframe exceeds {MAX_TIMELINE_ITEMS} images")
            frame[key] = pose
        return frame

    def frames() -> Iterator[tuple[Fraction, _View]]:
        session = MotionSession()
        start = sample(times[0])
        yield times[0], start
        for left, right in pairwise(times):
            end = sample(right)
            if adaptive_px is not None:
                yield from _refine(left, right, start, end, sample, adaptive_px, session)
            yield right, end
            start = end

    active: dict[_Key, tuple[int, bytearray, float]] = {}
    runs: list[_Run] = []
    clock: list[Instant] = []

    def close(key: _Key, stop: int) -> None:
        first, data, _ = active.pop(key)
        runs.append(_Run(key, first, stop, bytes(data)))

    remaining = max_poses
    for index, (ms, view) in enumerate(frames()):
        frame = _retained(view)
        clock.append(at_ms(ms))
        for missing in active.keys() - frame.keys():
            close(missing, index)
        for key, pose in frame.items():
            angle = pose.angle
            if key in active:
                first, data, previous = active[key]
                angle = previous + math.remainder(angle - previous, math.tau)
            else:
                if ms == times[-1]:
                    continue
                if len(active) + len(runs) >= MAX_TIMELINE_ITEMS:
                    raise ValueError(f"wireframe exceeds {MAX_TIMELINE_ITEMS} images")
                first, data = index, bytearray()
            if remaining == 0:
                raise ValueError(
                    f"wireframe exceeds max_poses={max_poses}, split the shot or raise max_poses"
                )
            remaining -= 1
            data.extend(_ROW.pack(*pose.center, *pose.scale, angle))
            active[key] = first, data, angle
    for key in list(active):
        close(key, len(clock) - 1)
    runs.sort(key=lambda run: run.key)
    return WireframeCapture(tuple(clock), count, fidelity, tuple(runs), frozenset(details))


def wireframe(
    name: str,
    *,
    canvas: Canvas,
    pixel: str,
    during: tuple[Instant, Instant],
    project: Callable[[Fraction], Iterable[ScreenEdge]],
    width: float,
    step_ms: int = 40,
    pieces: int = 1,
    fit_px: float = 0.0,
    fit: _Fit = "split",
    adaptive_px: float | None = None,
    max_poses: int = _DEFAULT_POSES,
    fidelity: Fidelity | None = None,
    detail_anchors: Iterable[Instant] = (),
    prefer_anchors: bool = False,
    keep_detail: _Detail | None = None,
    order: int = 0,
) -> tuple[Image, ...]:
    """Sample one moving wireframe into a flat tuple of images.

    Import an opaque white 1x1 PNG and pass its ctx.asset reference as pixel.
    The callback returns (path index, edge index, start, end) rows with stable
    indices. Endpoints are (x, y, depth, scale) with y up, relative to the
    canvas center. Scale is logical pixels per world unit. Width is in world
    units. Increase pieces for a stepped taper. Pass a WorldProjection to
    sample a camera and world paths directly.

    Missing edges end a run. Choose a step that catches visibility changes and
    keeps rotation below half a turn between samples. Use adaptive_px to refine
    the grid. A positive fit_px bounds corner displacement at
    retained samples. The default split fit keeps original key values. The
    engine's corridor fit may move interior keys within the same allowance.
    Both protect fidelity anchors. Delivery has its own additional tolerance.
    See sample_wireframe for how prefer_anchors adjusts the regular grid.
    """
    identifier(name)
    _check_fit(fit, fit_px, fidelity)
    capture = sample_wireframe(
        canvas=canvas,
        during=during,
        project=project,
        width=width,
        step_ms=step_ms,
        pieces=pieces,
        adaptive_px=adaptive_px,
        max_poses=max_poses,
        fidelity=fidelity,
        detail_anchors=detail_anchors,
        prefer_anchors=prefer_anchors,
    )
    return capture.images(
        name, pixel=pixel, fit_px=fit_px, fit=fit, keep_detail=keep_detail, order=order
    )
