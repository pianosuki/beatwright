"""Direct storyboard commands for flat native image timelines."""

from __future__ import annotations

import hashlib
import json
import math
import struct
import tempfile
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from itertools import pairwise
from pathlib import Path
from typing import Self, cast

from beatwright.compiler.config import configured_timeline
from beatwright.compiler.inputs import capture_sources
from beatwright.imports.storyboard import EASINGS, MAX_COMMANDS, MAX_SOURCE_BYTES
from beatwright.model import JsonObject
from beatwright.model.authoring import Fidelity
from beatwright.project import _load_unlocked, _project_lock
from beatwright.render.images import read_image
from beatwright.runtime.scene import AffineDrawable, ImageAsset, _f64_bits
from beatwright.runtime.timeline import (
    _load_timeline,
    read_timeline_page,
    timeline_fidelity,
    verify_timeline,
)
from beatwright.targets.delivery import preflight_output, publish_output, source_signature
from beatwright.targets.osu.commands import (
    MAX_DIRECT_COMMANDS,
    DrawOsuUnsupported,
    _integer,
    _number,
    _rational,
    compact_line,
)
from beatwright.targets.osu.export import ExportProfile, _package_size
from beatwright.targets.osu.motion import MotionProof
from beatwright.targets.osu.naming import osb_stem, validate_stem
from beatwright.targets.osu.planning import peak_activity
from beatwright.targets.osu.sections import HEADER, TAIL, require_closing

type _CommandValues = tuple[float, ...]
type _TimelineTrack = tuple[
    _CommandValues, list[tuple[int, int, int, _CommandValues, _CommandValues | None]]
]

_TARGET_EASE = {ease.value: index for index, ease in EASINGS.items()}


def _vec2(value: JsonObject) -> tuple[float, float]:
    if value["type"] != "vec2":
        raise DrawOsuUnsupported("Timeline map requires a two-coordinate track")
    return _f64_bits(value["x"], "x"), _f64_bits(value["y"], "y")


def _angle(value: JsonObject) -> tuple[float]:
    if value["type"] != "angle":
        raise DrawOsuUnsupported("Timeline rotation requires an angle track")
    return (_f64_bits(value["radians"], "Rotation"),)


def _opacity(value: JsonObject) -> tuple[float]:
    if value["type"] != "scalar":
        raise DrawOsuUnsupported("Timeline opacity requires a scalar track")
    opacity = _f64_bits(value["bits"], "Opacity")
    if not 0 <= opacity <= 1:
        raise DrawOsuUnsupported("Timeline opacity leaves [0,1]")
    return (opacity,)


def _rgb(value: JsonObject) -> tuple[int, int, int]:
    if value["type"] != "color" or value["space"] != "encoded_srgb":
        raise DrawOsuUnsupported("Timeline tint requires encoded sRGB")
    if _f64_bits(value["a"], "Tint alpha") != 1:
        raise DrawOsuUnsupported("Timeline tint requires unit alpha")
    channels = tuple(_f64_bits(value[channel], channel) for channel in "rgb")
    quantized = tuple(round(channel * 255) for channel in channels)
    if any(
        not 0 <= byte <= 255 or channel != byte / 255
        for channel, byte in zip(channels, quantized, strict=True)
    ):
        raise DrawOsuUnsupported("Timeline tint anchors must have exact 8-bit channels")
    red, green, blue = quantized
    return red, green, blue


def _position(value: JsonObject) -> tuple[float, float]:
    x, y = _vec2(value)
    return 320 + (x - 480) * 8 / 9, y * 8 / 9


@dataclass(slots=True)
class _SpriteClock:
    """Round absolute times once and share collision checks across all five tracks."""

    start: int
    end: int
    tolerance: float
    instants: dict[int, Fraction] = field(default_factory=dict)
    worst: float = 0.0

    def tick(self: Self, offset: Fraction, label: str) -> int:
        if not self.tolerance:
            return _integer(offset, label)
        instant = offset + self.start
        if not self.start <= instant <= self.end:
            raise DrawOsuUnsupported(f"{label} leaves its sprite window")
        tick = round(instant)
        delta = abs(tick - instant)
        if delta > self.tolerance:
            raise DrawOsuUnsupported(
                f"{label} at {instant} ms exceeds time_tolerance_ms={self.tolerance:g}"
            )
        previous = self.instants.setdefault(tick, instant)
        if previous != instant:
            raise DrawOsuUnsupported(
                f"Distinct instants {previous} and {instant} ms collide at {tick} ms"
            )
        self.worst = max(self.worst, float(delta))
        return tick - self.start

    def protect(self: Self, fidelity: Mapping[str, object]) -> Mapping[str, object]:
        """Keep the native rational anchors intact until storyboard delivery."""
        if self.tolerance:
            self.tick(Fraction(0), "Sprite start")
            self.tick(Fraction(self.end - self.start), "Sprite end")
        rounded = []
        for anchor in cast("Sequence[int | list[int]]", fidelity["anchors_ms"]):
            instant = (
                Fraction(anchor) if isinstance(anchor, int) else Fraction(anchor[0], anchor[1])
            )
            if self.start <= instant <= self.end:
                rounded.append(self.start + self.tick(instant - self.start, "Fidelity anchor"))
        return {**fidelity, "anchors_ms": rounded}


def _track(
    proof: MotionProof,
    node: JsonObject,
    clock: _SpriteClock,
    convert: Callable[[JsonObject], tuple[float, ...]],
) -> _TimelineTrack:
    if node["op"] == "constant_v1":
        return convert(proof.literal(node)), []
    start, end = clock.start, clock.end
    curve, origin, extent = proof.alpha.placed_curve(node, start, end)
    if origin != start or origin + extent != end:
        raise DrawOsuUnsupported("Timeline curves must span their exact sprite clock")
    count = len(curve["steps"]) + len(curve.get("tweens", ()))
    proof.alpha._charge_segments(count)
    if count > MAX_DIRECT_COMMANDS:
        raise DrawOsuUnsupported("Timeline track exceeds 4096 direct target commands")
    default = convert(curve["default"])
    segments: list[tuple[int, int, int, _CommandValues, _CommandValues | None]] = []
    for step in curve["steps"]:
        time = clock.tick(_rational(step["start"]), "Track step")
        segments.append((time, time, 0, convert(step["value"]), None))
    for tween in curve.get("tweens", ()):
        first = clock.tick(_rational(tween["start"]), "Track start")
        last = clock.tick(_rational(tween["end"]), "Track end")
        ease = _TARGET_EASE.get(tween["ease"])
        if ease is None:
            raise DrawOsuUnsupported(
                f"Timeline easing {tween['ease']} has no direct target mapping"
            )
        if last <= first:
            raise DrawOsuUnsupported("Timeline tween must have increasing times")
        segments.append((first, last, ease, convert(tween["from"]), convert(tween["to"])))
    segments.sort(key=lambda segment: segment[0])
    previous = None
    for first, last, _, _, _ in segments:
        if not 0 <= first <= last <= extent:
            raise DrawOsuUnsupported("Timeline segment leaves its sprite window")
        if previous is not None and (first == previous[0] or first < previous[1]):
            raise DrawOsuUnsupported("Timeline has conflicting direct target segments")
        previous = first, last
    return default, segments


def _tint_node(proof: MotionProof, node: JsonObject) -> JsonObject:
    if node["op"] != "color_multiply_v1":
        return node
    operands = proof.operands(node, ("left", "right"))
    for fixed, varying in (("left", "right"), ("right", "left")):
        literal = operands[fixed]
        if literal["op"] == "constant_v1" and _rgb(literal["constant"]) == (255, 255, 255):
            return operands[varying]
    raise DrawOsuUnsupported("Timeline color multiplication requires an identity operand")


def _line(code: str, ease: int, first: int, last: int, values: Iterable[float]) -> str:
    return f" {code},{ease},{first},{last}," + ",".join(_number(value) for value in values)


def _track_values(track: _TimelineTrack) -> Iterator[tuple[float, ...]]:
    default, segments = track
    yield default
    for _, _, _, first, last in segments:
        yield first
        if last is not None:
            yield last


def _float32_error(value: float) -> float:
    try:
        rounded = cast("float", struct.unpack(">f", struct.pack(">f", value))[0])
    except OverflowError as error:
        raise DrawOsuUnsupported("Timeline anchor exceeds target float range") from error
    return abs(value - rounded)


def _simplified_tracks(
    tracks: Sequence[tuple[str, _TimelineTrack]],
    fidelity: Mapping[str, object],
    size: tuple[float, float],
    sprite_start: int,
) -> tuple[tuple[str, _TimelineTrack], ...]:
    """Collapse linear motion runs within the class tolerance.

    Translation, scale and rotation can all move the same corner in the
    same direction. Split one logical-pixel allowance across tracks that
    can incur a fitting error. Only translation uses target coordinates.
    """
    moving = sum(
        1
        for code, (_, segments) in tracks
        if code in ("M", "V", "R")
        and len(segments) > 1
        and any(
            ease == 0 and start < end and b is not None and a != b
            for start, end, ease, a, b in segments
        )
    )
    per_track = fidelity.get("motion_budget") == "per_track"
    tolerance = float(cast("float", fidelity["pixel_tolerance"]))
    share = tolerance / max(1, moving)
    alpha = float(cast("float", fidelity["opacity_tolerance"]))
    anchors = {anchor - sprite_start for anchor in cast("Sequence[int]", fidelity["anchors_ms"])}
    scales = [
        abs(value)
        for code, track in tracks
        if code == "V"
        for point in _track_values(track)
        for value in point
    ]
    max_scale = max(scales, default=1.0)
    result = []
    for code, (default, segments) in tracks:
        # Per-track mode applies the stage-to-canvas conversion to every channel.
        # The shared budget applies it only to position.
        pixel = tolerance if per_track else share
        if per_track or code == "M":
            pixel = pixel * 8 / 9
        if code == "C" or not segments:
            result.append((code, (default, segments)))
            continue
        result.append(
            (
                code,
                (
                    default,
                    _simplify_segments(
                        segments, code, pixel, alpha, size, max_scale, anchors, per_track=per_track
                    ),
                ),
            )
        )
    return tuple(result)


def _simplify_segments(
    segments: Sequence[tuple[int, int, int, _CommandValues, _CommandValues | None]],
    code: str,
    pixel: float,
    alpha: float,
    size: tuple[float, float],
    max_scale: float,
    anchors: set[int],
    *,
    per_track: bool = False,
) -> list[tuple[int, int, int, _CommandValues, _CommandValues | None]]:
    result: list[tuple[int, int, int, _CommandValues, _CommandValues | None]] = []
    run: list[tuple[int, int, int, _CommandValues, _CommandValues | None]] = []

    def flush() -> None:
        if not run:
            return
        if len(run) == 1:
            result.append(run[0])
        else:
            result.extend(
                _fit_run(run, code, pixel, alpha, size, max_scale, anchors, per_track=per_track)
            )
        run.clear()

    for segment in segments:
        first, last, ease, values, end_values = segment
        linear = ease == 0 and end_values is not None and first < last
        continues = (
            linear and run and run[-1][1] == first and tuple(run[-1][4] or ()) == tuple(values)
        )
        protected = any(first < anchor < last for anchor in anchors)
        if linear and not protected and (not run or continues):
            run.append(segment)
        else:
            flush()
            if linear and not protected:
                run.append(segment)
            else:
                result.append(segment)
    flush()
    return result


def _fit_run(
    run: Sequence[tuple[int, int, int, _CommandValues, _CommandValues | None]],
    code: str,
    pixel: float,
    alpha: float,
    size: tuple[float, float],
    max_scale: float,
    anchors: set[int],
    *,
    per_track: bool = False,
) -> list[tuple[int, int, int, _CommandValues, _CommandValues | None]]:
    points: list[tuple[int, tuple[float, ...]]] = [(run[0][0], run[0][3])]
    points.extend((segment[1], cast("tuple[float, ...]", segment[4])) for segment in run)
    keep = {0, len(points) - 1}
    keep.update(index for index, (time, _) in enumerate(points) if time in anchors)
    stack = list(pairwise(sorted(keep)))
    while stack:
        low, high = stack.pop()
        worst, chosen = 1.0, None
        hidden_turn = None
        for index in range(low + 1, high):
            actual = points[index][1]
            fitted = _fitted(points[low], points[high], points[index][0])
            if per_track and code == "R":
                # Chord distance stops increasing after half a turn. Split spans
                # with larger angle errors even if the chord fits the tolerance.
                delta = abs(actual[0] - fitted[0])
                if delta > math.pi:
                    hidden_turn = index
                radius = math.hypot(size[0] * max_scale, size[1] * max_scale) / 2
                ratio = 2 * radius * abs(math.sin(delta / 2)) / pixel
            else:
                ratio = _deviation(code, actual, fitted, pixel, alpha, size, max_scale)
            if ratio > worst:
                worst, chosen = ratio, index
        if chosen is None:
            chosen = hidden_turn
        if chosen is not None:
            keep.add(chosen)
            stack.extend([(low, chosen), (chosen, high)])
    order = sorted(keep)
    return [
        (points[low][0], points[high][0], 0, points[low][1], points[high][1])
        for low, high in pairwise(order)
    ]


def _fitted(
    low: tuple[int, tuple[float, ...]],
    high: tuple[int, tuple[float, ...]],
    time: int,
) -> tuple[float, ...]:
    span = high[0] - low[0]
    ratio = 0.0 if span == 0 else (time - low[0]) / span
    return tuple(a + (b - a) * ratio for a, b in zip(low[1], high[1], strict=True))


def _deviation(
    code: str,
    actual: tuple[float, ...],
    fitted: tuple[float, ...],
    pixel: float,
    alpha: float,
    size: tuple[float, float],
    max_scale: float,
) -> float:
    """Screen-space deviation of one sampled point, normalized by tolerance."""
    if code == "F":
        return abs(actual[0] - fitted[0]) / alpha
    if code == "M":
        return math.dist(actual, fitted) / pixel
    if code == "V":
        return (
            math.hypot(
                (actual[0] - fitted[0]) * size[0] / 2,
                (actual[1] - fitted[1]) * size[1] / 2,
            )
            / pixel
        )
    if code == "R":
        radius = math.hypot(size[0] * max_scale, size[1] * max_scale) / 2
        # A full turn has zero chord at its endpoint but moves every
        # intervening frame. Arc length also bounds those intermediate errors.
        return radius * abs(actual[0] - fitted[0]) / pixel
    return 0.0


def _check_geometry_anchors(
    asset: ImageAsset,
    position: _TimelineTrack,
    scale: _TimelineTrack,
    rotation: _TimelineTrack,
    pixel_tolerance: float,
) -> float:
    """Bound the corner displacement from binary32 command anchor rounding.

    Rounding may move a corner by at most the authored ``pixel_tolerance``
    in logical units. Return the worst residual for the delivery receipt.

    Raises:
        DrawOsuUnsupported: The residual exceeds the declared tolerance.
    """
    hw, hh = asset.pixel_width / 2, asset.pixel_height / 2
    position_error = max(
        math.hypot(*map(_float32_error, point)) for point in _track_values(position)
    )
    scale_error = max(
        math.hypot(hw * _float32_error(x), hh * _float32_error(y)) for x, y in _track_values(scale)
    )
    radius = math.hypot(
        hw * max(abs(x) for x, _ in _track_values(scale)),
        hh * max(abs(y) for _, y in _track_values(scale)),
    )
    rotation_error = max(_float32_error(angle) for (angle,) in _track_values(rotation))
    terms = {
        "position": position_error * 9 / 8,
        "scale": scale_error * 9 / 8,
        "rotation": radius * rotation_error * 9 / 8,
    }
    residual = sum(terms.values())
    if residual > pixel_tolerance:
        dominant = max(terms.items(), key=lambda item: item[1])[0]
        raise DrawOsuUnsupported(
            f"Storyboard command anchors round off by {residual:.3g} logical pixels, "
            f"beyond the declared tolerance of {pixel_tolerance:g}. {dominant} rounding "
            f"dominates. Rounding grows with the drawn size, and this asset is "
            f"{asset.pixel_width}x{asset.pixel_height} pixels, so a sprite drawn "
            "thousands of units long is the likely cause"
        )
    return residual


def _row_fidelity(
    row: Mapping[str, object], classes: Sequence[Mapping[str, object]]
) -> Mapping[str, object] | None:
    """Resolve a row's fidelity policy and protect its pooled handovers."""
    index = row.get("fidelity")
    if index is None:
        return None
    if type(index) is not int or not 0 <= index < len(classes):
        raise DrawOsuUnsupported("Timeline row names an unknown fidelity class")
    fidelity = classes[index]
    windows = cast("list[list[int]] | None", row.get("windows"))
    if not windows or (fidelity["locked"] and not fidelity.get("time_tolerance_ms")):
        return fidelity
    anchors = cast("Sequence[int | list[int]]", fidelity["anchors_ms"])
    return {**fidelity, "anchors_ms": [*anchors, *(edge for window in windows for edge in window)]}


def _sprite_commands(
    proof: MotionProof,
    row: AffineDrawable,
    fidelity: Mapping[str, object] | None = None,
    places: int | None = None,
) -> tuple[str, list[str], float, float]:
    if row.kind != "image" or row.asset is None:
        raise DrawOsuUnsupported("Direct timeline delivery requires captured images")
    natural = (
        row.asset.pixel_width * 9 / 8,
        row.asset.pixel_height * 9 / 8,
    )
    # A fixed resize commutes with interpolation on each local scale axis.
    # Fold it in before fitting so both error checks see the exported scale.
    resize_x, resize_y = row.width / natural[0], row.height / natural[1]

    def sprite_scale(value: JsonObject) -> tuple[float, float]:
        x, y = _vec2(value)
        return x * resize_x, y * resize_y

    window = cast("tuple[Fraction, Fraction]", row.exact_window)
    start, end = (_integer(time, "Sprite time") for time in window)
    node = proof.nodes[row.map_ref.id]
    if node["op"] != "affine_components_v1":
        raise DrawOsuUnsupported("Timeline image requires direct affine components")
    maps = proof.operands(node, ("position", "pivot", "angle", "shear", "scale"))
    if any(_vec2(proof.literal(maps[name])) != (0, 0) for name in ("pivot", "shear")):
        raise DrawOsuUnsupported(
            "Timeline pivot and shear must be zero. The direct path supports position, "
            "scale and rotation about the sprite centre"
        )
    color_ref = row.color_ref
    if color_ref is None:
        raise DrawOsuUnsupported("Timeline image requires an explicit tint root")
    clock = _SpriteClock(start, end, cast("float", (fidelity or {}).get("time_tolerance_ms", 0.0)))
    if fidelity is not None:
        fidelity = clock.protect(fidelity)
    tracks: tuple[tuple[str, _TimelineTrack], ...] = (
        ("M", _track(proof, maps["position"], clock, _position)),
        (
            "V",
            _track(
                proof,
                maps["scale"],
                clock,
                _vec2 if (resize_x, resize_y) == (1, 1) else sprite_scale,
            ),
        ),
        ("R", _track(proof, maps["angle"], clock, _angle)),
        ("F", _track(proof, proof.nodes[row.opacity_ref.id], clock, _opacity)),
        ("C", _track(proof, _tint_node(proof, proof.nodes[color_ref.id]), clock, _rgb)),
    )
    tolerance = (
        float(cast("float", fidelity["pixel_tolerance"]))
        if fidelity is not None
        else Fidelity().pixel_tolerance
    )
    if fidelity is not None and not fidelity["locked"]:
        tracks = _simplified_tracks(tracks, fidelity, natural, start)
    residual = _check_geometry_anchors(
        row.asset, tracks[0][1], tracks[1][1], tracks[2][1], tolerance
    )
    position = tracks[0][1][0]
    path = f"sb/{row.asset.capture_sha256}.png"
    lines = [f'Sprite,Background,Centre,"{path}",{_number(position[0])},{_number(position[1])}']
    finish = start
    for code, (default, segments) in tracks:
        if not segments or segments[0][0] > 0 or segments[0][3] != default:
            lines.append(_line(code, 0, start, start, default))
        for first, last, ease, values, end_values in segments:
            lines.append(
                _line(code, ease, start + first, start + last, values + (end_values or ()))
            )
            finish = max(finish, start + last)
    if finish < end:
        default, segments = tracks[3][1]
        final = (segments[-1][4] or segments[-1][3]) if segments else default
        lines.append(_line("F", 0, end, end, final))
    if len(lines) - 1 > MAX_DIRECT_COMMANDS:
        raise DrawOsuUnsupported("Timeline sprite exceeds 4096 direct target commands")
    if places is not None:
        lines = [compact_line(line, places) for line in lines]
    return path, lines, residual, clock.worst


def _delivery_sources(directory: Path) -> tuple[str, JsonObject | None]:
    """Return the source identity of a delivery and the snapshot it can name."""
    project, _ = _load_unlocked(directory)
    if "scene_build" not in project:
        # A project that only holds the compiled timeline has no capture to record.
        return source_signature(directory, _locked=True), None
    sources = capture_sources(directory, _locked=True)
    return sources["signature"], {"id": sources["signature"], "manifest": sources["manifest"]}


def build_osu_timeline(
    directory: Path,
    output: Path,
    name: str | None,
    timeline: Path,
    expected_sha256: str,
    profile: ExportProfile | None = None,
    *,
    require_configured: bool = False,
) -> JsonObject:
    """Write native elementary tracks and captured PNGs in their original draw order."""
    directory, output, timeline = directory.resolve(), output.resolve(), timeline.resolve()
    if output.is_relative_to(timeline) or timeline.is_relative_to(output):
        raise ValueError("Storyboard output must not overlap the compiled timeline")
    with _project_lock(directory):
        project, _ = _load_unlocked(directory)
        stem = validate_stem(name if name is not None else osb_stem(project))
        if require_configured and configured_timeline(directory, project=project) != (
            timeline,
            expected_sha256,
        ):
            raise ValueError("Configured timeline changed before capture. Retry")
        signature, input_snapshot = _delivery_sources(directory)
    from beatwright.project.canvas import canvas_size
    from beatwright.runtime.engine import engine_identity
    from beatwright.runtime.path_timeline import UNSUPPORTED, is_path_timeline

    if is_path_timeline(timeline):
        raise DrawOsuUnsupported(UNSUPPORTED)
    canvas = canvas_size(project)
    if canvas != (960, 540):
        raise DrawOsuUnsupported("Direct timeline storyboard uses the 960 by 540 reference canvas")
    preflight_output(directory, output, project, "osu")
    verified = verify_timeline(
        timeline, directory, expected_sha256=expected_sha256, expected_canvas=canvas, reuse=True
    )
    fidelity_classes = timeline_fidelity(timeline)
    manifest_sha256, pages, _, _ = _load_timeline(timeline)
    if manifest_sha256 != expected_sha256:
        raise ValueError("Timeline manifest changed during storyboard delivery")
    if profile is None:
        profile = ExportProfile(
            **project.get("settings", {}).get("output_profiles", {}).get("osu", {})
        )
    places = profile.number_precision
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".beatwright-timeline-osu-", dir=output.parent
    ) as folder:
        stage = Path(folder)
        (stage / "sb").mkdir()
        osb = stage / f"{stem}.osb"
        files: dict[str, dict[str, int | str]] = {}
        command_count = 0
        osb_bytes = 0
        worst_anchor_residual = 0.0
        worst_time_error_ms = 0.0
        windows: list[tuple[Fraction, Fraction, str]] = []
        with osb.open("wb") as target:
            header = ("\n".join(HEADER) + "\n").encode("utf-8")
            target.write(header)
            osb_bytes += len(header)
            for page in pages:
                scene = read_timeline_page(timeline, page)
                proof = MotionProof(json.loads(scene.plan))
                for row, manifest_row in zip(scene.rects, page["rows"], strict=True):
                    if not isinstance(row, AffineDrawable):
                        raise DrawOsuUnsupported("Timeline storyboard requires affine image rows")
                    try:
                        path, lines, residual, time_error = _sprite_commands(
                            proof,
                            row,
                            _row_fidelity(manifest_row, fidelity_classes),
                            places,
                        )
                        worst_time_error_ms = max(worst_time_error_ms, time_error)
                        worst_anchor_residual = max(worst_anchor_residual, residual)
                    except (ValueError, KeyError, TypeError, IndexError) as error:
                        raise DrawOsuUnsupported(
                            f"Timeline sprite {manifest_row['id']}: {error}"
                        ) from error
                    command_count += len(lines) - 1
                    payload = ("\n".join(lines) + "\n").encode("utf-8")
                    osb_bytes += len(payload)
                    if command_count > MAX_COMMANDS or osb_bytes > MAX_SOURCE_BYTES:
                        raise DrawOsuUnsupported(
                            "Timeline storyboard exceeds target command or byte budget"
                        )
                    target.write(payload)
                    asset = row.asset
                    if asset is None:
                        raise DrawOsuUnsupported("Timeline image requires a captured asset")
                    spans = manifest_row.get("windows") or [
                        [manifest_row["start_ms"], manifest_row["end_ms"]]
                    ]
                    for first, last in spans:
                        windows.append((Fraction(first), Fraction(last), str(manifest_row["id"])))
                    if path not in files:
                        data = read_image(directory, asdict(asset))
                        (stage / path).write_bytes(data)
                        files[path] = {"bytes": len(data), "sha256": asset.capture_sha256}
            tail = ("\n".join(TAIL) + "\n").encode("utf-8")
            target.write(tail)
            osb_bytes += len(tail)
        require_closing(osb.read_text(encoding="utf-8"))
        with osb.open("rb") as written:
            files[osb.name] = {
                "bytes": osb_bytes,
                "sha256": hashlib.file_digest(written, "sha256").hexdigest(),
            }
        asset_bytes = sum(
            cast("int", entry["bytes"]) for key, entry in files.items() if key != osb.name
        )
        manifest = {
            "schema_version": 1,
            "target": "osu",
            "timeline_manifest_sha256": expected_sha256,
            "shared_engine": engine_identity(),
            "source_signature": signature,
            "input_snapshot": input_snapshot,
            "sprites": verified["drawables"],
            "command_count": command_count,
            "worst_anchor_residual": worst_anchor_residual,
            **({"worst_time_error_ms": worst_time_error_ms} if worst_time_error_ms else {}),
            "peak_concurrency": peak_activity(windows),
            "asset_files": len(files) - 1,
            "asset_bytes": asset_bytes,
            "osb_name": stem,
            "osb_bytes": osb_bytes,
            "files": files,
            "profile": asdict(profile),
            **_package_size(directory, project, asset_bytes + osb_bytes, profile),
        }
        (stage / "manifest.json").write_text(
            json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        with _project_lock(directory):
            if _delivery_sources(directory)[0] != signature:
                raise ValueError(
                    "Project or source media changed during storyboard delivery. Retry"
                )
            publish_output(directory, output, project, "osu", stage)
    return {**manifest, "output": str(output)}
