"""Compare an authored timeline with the storyboard package delivered from it."""

from __future__ import annotations

import math
from array import array
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from sys import getsizeof
from typing import Self, cast

from PIL import Image

from beatwright.compiler.config import configured_timeline
from beatwright.model import JsonObject
from beatwright.model.scene import AffineDrawable
from beatwright.runtime.timeline import (
    TimelineCanceled,
    TimelineSession,
    _load_timeline,
    _TimelinePage,
    read_timeline_page,
)
from beatwright.targets.osu.canvas import REFERENCE_SIZE
from beatwright.targets.osu.compare import _spread, verify_delivery_files
from beatwright.targets.osu.readback import _SCALE, _active_texture, _Sprite, _track, load_delivery

type _Quad = tuple[tuple[float, float], ...]
type _Declaration = tuple[str, int, int]

_CORNERS = ((-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0))


type _Stop = Callable[[], bool] | None
_INDEX_BYTES = 16 * 1024 * 1024
_MIN_COMMANDS = 64


def _check_stop(stop: _Stop) -> None:
    if stop is not None and stop():
        raise TimelineCanceled("Timeline comparison canceled")


class _CommandIndex:
    """Narrow a sprite to the commands the independent reader can select."""

    __slots__ = ("_bounds", "_sprite", "_tracks")

    def __init__(self: Self, sprite: _Sprite, stop: _Stop = None) -> None:
        self._sprite = sprite
        commands = sprite["commands"]
        tracks: dict[str, tuple[array[int], array[int]]] = {}
        first = last = 0
        for i, (code, start, end, _, _) in enumerate(commands):
            if i % 4096 == 0:
                _check_stop(stop)
            if start < commands[first][1]:
                first = i
            if end > commands[last][2]:
                last = i
            # For times before every start the reader uses the first declaration.
            # A later command starting earlier permanently shadows its predecessors.
            if code not in tracks:
                tracks[code] = array("i"), array("I", [i])
            starts, winners = tracks[code]
            while starts and start <= starts[-1]:
                starts.pop()
                winners.pop()
            starts.append(start)
            winners.append(i)
        # Even a shadowed command can set the animation origin or extend its life.
        self._bounds = (first, last) if commands else ()
        self._tracks = tuple(tracks.values())

    def at(self: Self, time_ms: int) -> _Sprite:
        """Retain the winner for every property in original declaration order."""
        keep = set(self._bounds)
        for starts, winners in self._tracks:
            keep.add(winners[bisect_right(starts, time_ms)])
        rows = self._sprite["commands"]
        return {**self._sprite, "commands": [rows[i] for i in sorted(keep)]}

    def storage_bytes(self: Self) -> int:
        """Count the retained lookup tables, excluding the shared source sprite."""
        return (
            getsizeof(self)
            + getsizeof(self._bounds)
            + getsizeof(self._tracks)
            + sum(
                getsizeof(pair) + getsizeof(pair[0]) + getsizeof(pair[1]) for pair in self._tracks
            )
        )


def _indexes(sprites: list[_Sprite], budget: int, stop: _Stop) -> dict[int, _CommandIndex]:
    # Index long tracks first. A short sprite costs little to scan and the
    # reference path can always handle a sprite outside the remaining budget.
    result: dict[int, _CommandIndex] = {}
    for key in sorted(range(len(sprites)), key=lambda i: len(sprites[i]["commands"]), reverse=True):
        count = len(sprites[key]["commands"])
        if count < _MIN_COMMANDS or budget < _MIN_COMMANDS * 8:
            break
        if count * 8 > budget:
            continue
        lookup = _CommandIndex(sprites[key], stop)
        size = lookup.storage_bytes()
        if size <= budget:
            result[key] = lookup
            budget -= size
    return result


def _authored_quads(frame: JsonObject) -> dict[str, _Quad]:
    """Read visible quads keyed by the compiled drawable ID."""
    quads: dict[str, _Quad] = {}
    for row in cast("list[JsonObject]", frame["drawables"]):
        matrix = row.get("map")
        if row.get("kind") != "image" or type(matrix) is not dict:
            raise ValueError("Timeline comparison requires affine image rows")
        if float(row["opacity"]) <= 0:
            continue
        width, height = float(row["width"]), float(row["height"])
        a, b, c, d = (float(matrix[key]) for key in ("a", "b", "c", "d"))
        tx, ty = float(matrix["tx"]), float(matrix["ty"])
        quads[str(row["id"])] = tuple(
            (
                a * sx * width / 2 + c * sy * height / 2 + tx,
                b * sx * width / 2 + d * sy * height / 2 + ty,
            )
            for sx, sy in _CORNERS
        )
    return quads


def _delivered_quads(
    sprites: list[_Sprite],
    declarations: Sequence[_Declaration | None],
    textures: dict[str, Image.Image],
    time_ms: int,
    *,
    indexes: dict[int, _CommandIndex] | None = None,
) -> dict[int, tuple[str, _Quad]]:
    """Read active packaged quads keyed by storyboard declaration index."""
    quads: dict[int, tuple[str, _Quad]] = {}
    for index, (sprite, declaration) in enumerate(zip(sprites, declarations, strict=True)):
        if declaration is None:
            continue
        _, start, end = declaration
        # The final command is inclusive in readback. Compare nonempty spans
        # on the timeline's half-open clock, while retaining point declarations.
        if not (start <= time_ms < end or start == end == time_ms):
            continue
        if indexes and index in indexes:
            sprite = indexes[index].at(time_ms)
        active = _active_texture(sprite, time_ms)
        if active is None:
            continue
        path = active[0]
        width, height = textures[path].size
        x = _track(sprite, "MX", time_ms, (sprite["x"],))[0]
        y = _track(sprite, "MY", time_ms, (sprite["y"],))[0]
        x, y = _track(sprite, "M", time_ms, (x, y))
        scale = _track(sprite, "S", time_ms, (1,))[0]
        sx, sy = _track(sprite, "V", time_ms, (scale, scale))
        angle = _track(sprite, "R", time_ms, (0,))[0]
        cx = REFERENCE_SIZE[0] / 2 + (x - 320) / _SCALE
        cy = y / _SCALE
        dx, dy = sx / _SCALE, sy / _SCALE
        cos, sin = math.cos(angle), math.sin(angle)
        quads[index] = (
            path,
            tuple(
                (
                    cx + cos * dx * px * width / 2 - sin * dy * py * height / 2,
                    cy + sin * dx * px * width / 2 + cos * dy * py * height / 2,
                )
                for px, py in _CORNERS
            ),
        )
    return quads


def _declaration(sprite: _Sprite) -> _Declaration | None:
    commands = sprite["commands"]
    if not commands:
        return None
    return (
        sprite["path"],
        min(command[1] for command in commands),
        max(command[2] for command in commands),
    )


def _match_declarations(
    directory: Path,
    pages: Sequence[_TimelinePage],
    sprites: list[_Sprite],
    declarations: Sequence[_Declaration | None],
    stop: _Stop = None,
) -> dict[str, int]:
    """Assign readback indices before either side filters invisible sprites."""
    authored: defaultdict[_Declaration, list[str]] = defaultdict(list)
    for page in pages:
        _check_stop(stop)
        scene = read_timeline_page(directory, page)
        for drawable, row in zip(scene.rects, page["rows"], strict=True):
            if not isinstance(drawable, AffineDrawable) or drawable.asset is None:
                raise ValueError("Timeline comparison requires affine image rows")
            # The manifest names the source artwork. The writer uses the
            # captured PNG digest, which can differ after image preparation.
            path = f"sb/{drawable.asset.capture_sha256}.png"
            authored[path, row["start_ms"], row["end_ms"]].append(drawable.id)

    delivered: defaultdict[_Declaration, list[int]] = defaultdict(list)
    for index, (sprite, declaration) in enumerate(zip(sprites, declarations, strict=True)):
        if declaration is not None and "paths" not in sprite:
            delivered[declaration].append(index)

    matches: dict[str, int] = {}
    for declaration, identifiers in authored.items():
        indices = delivered[declaration]
        # The writer preserves draw order. If a group is incomplete, its
        # remaining declarations carry no ID to resolve which member was lost.
        if len(identifiers) == len(indices):
            matches.update(zip(identifiers, indices, strict=True))
    return matches


def _instants(pages: Sequence[_TimelinePage], max_frames: int) -> list[int]:
    """Choose checkpoints around visibility boundaries and inside the timeline."""
    edges = {
        edge
        for page in pages
        for row in page["rows"]
        for span in row.get("windows", [[row["start_ms"], row["end_ms"]]])
        for edge in span
    }
    if not edges:
        raise ValueError("A timeline comparison needs at least one sprite window")
    first, last = min(edges), max(edges) - 1
    cuts = {edge + offset for edge in edges for offset in (-1, 0, 1) if edge + offset >= 0}
    # Keep the opening and last active millisecond when the sample cap is low.
    interior = sorted(time for time in cuts if first <= time <= last)
    selected = _spread(interior, max_frames)
    exterior = sorted(time for time in cuts if time < first or time > last)
    selected = [*selected, *_spread(exterior, max_frames - len(selected))]
    regular = sorted({first + round((last - first) * index / 12) for index in range(13)} - cuts)
    return sorted({*selected, *_spread(regular, max_frames - len(selected))})


@dataclass(slots=True)
class _Comparison:
    """Keep one timeline evaluator and one readback alive for a sequence of seeks."""

    timeline: TimelineSession
    delivery_sha256: str
    pages: Sequence[_TimelinePage]
    authored_ids: dict[str, str]
    sprites: list[_Sprite]
    declarations: Sequence[_Declaration | None]
    textures: dict[str, Image.Image]
    matches: dict[str, int]
    indexes: dict[int, _CommandIndex]
    stop: _Stop

    def frame(self: Self, time_ms: int) -> JsonObject:
        """Measure the visible pairs and retain both kinds of visibility mismatch."""
        _check_stop(self.stop)
        frame = self.timeline.sample(time_ms, stop=self.stop)
        authored = _authored_quads(cast("JsonObject", frame))
        delivered = _delivered_quads(
            self.sprites, self.declarations, self.textures, time_ms, indexes=self.indexes
        )
        only_authored: list[str] = []
        worst = 0.0
        owner: JsonObject | None = None
        for source_id, authored_quad in authored.items():
            identifier = self.authored_ids[source_id]
            readback = delivered.pop(self.matches.get(source_id, -1), None)
            if readback is None:
                only_authored.append(identifier)
                continue
            path, delivered_quad = readback
            displacement = max(
                math.dist(first, second)
                for first, second in zip(authored_quad, delivered_quad, strict=True)
            )
            if owner is None or displacement > worst:
                worst = displacement
                owner = {"id": identifier, "asset": path}
        return {
            "time_ms": time_ms,
            "sprite_count": len(authored) - len(only_authored),
            "worst_displacement": round(worst, 6),
            "worst_sprite": owner,
            "authored_only": only_authored,
            "delivered_only": [path for path, _ in delivered.values()],
        }


@contextmanager
def _comparison(
    directory: Path, folder: Path, *, index_bytes: int = _INDEX_BYTES, stop: _Stop = None
) -> Iterator[_Comparison]:
    """Open the timeline and delivery, then verify their identities before returning results."""
    _check_stop(stop)
    directory, folder = directory.resolve(), folder.resolve()
    registered = configured_timeline(directory)
    if registered is None:
        raise ValueError("Project has no registered compiled timeline")
    _, manifest_bytes, manifest = verify_delivery_files(folder)
    if manifest.get("timeline_manifest_sha256") != registered.sha256:
        raise ValueError(
            "Delivery was built from another compiled timeline. Rebuild before comparing"
        )
    digest, pages, _, _ = _load_timeline(registered.directory)
    if digest != registered.sha256:
        raise ValueError("Compiled timeline changed since it was registered. Recompile it")
    _check_stop(stop)
    authored_ids = {f"source_{row['ordinal']}": row["id"] for page in pages for row in page["rows"]}

    def packaged_files() -> set[str]:
        return {p.name for p in folder.glob("*.osb")} | {
            p.relative_to(folder).as_posix() for p in (folder / "sb").glob("*.png")
        }

    paths = packaged_files()
    if not paths <= manifest["files"].keys():
        raise ValueError("Storyboard or textures missing from the delivery manifest")
    sprites, textures = load_delivery(folder)
    try:
        declarations = [_declaration(sprite) for sprite in sprites]
        matches = _match_declarations(registered.directory, pages, sprites, declarations, stop)
        indexes = _indexes(sprites, index_bytes, stop) if index_bytes else {}
        _check_stop(stop)
        with TimelineSession(registered.directory, expected_sha256=digest) as session:
            yield _Comparison(
                session,
                sha256(manifest_bytes).hexdigest(),
                pages,
                authored_ids,
                sprites,
                declarations,
                textures,
                matches,
                indexes,
                stop,
            )
        _check_stop(stop)
        if (
            configured_timeline(directory) != registered
            or _load_timeline(registered.directory)[0] != digest
        ):
            raise ValueError("Timeline changed during comparison. Retry with its current delivery.")
        if packaged_files() != paths or verify_delivery_files(folder)[1] != manifest_bytes:
            raise ValueError("Delivery changed during comparison. Retry with its current manifest.")
        _check_stop(stop)
    finally:
        for image in textures.values():
            image.close()


def compare_timeline_delivery(
    directory: Path, folder: Path, max_frames: int = 24, *, at_ms: Sequence[int] | None = None
) -> JsonObject:
    """Compare sprite positions in a compiled timeline and its exported storyboard.

    Args:
        directory: The project holding the registered compiled timeline.
        folder: The osu! package built from that timeline.
        max_frames: Cap for automatic checkpoint selection, from 2 to 128.
        at_ms: Exact checkpoints replacing automatic selection. Times are
            sorted and duplicates are evaluated once.

    Returns:
        One record per evaluated instant and the worst matched displacement.
        Unpaired visible drawables are listed separately from geometry errors.

    Raises:
        ValueError: The delivery is not the package this timeline would build.
    """
    if type(max_frames) is not int or not 2 <= max_frames <= 128:
        raise ValueError("max_frames must be an integer from 2 to 128")
    if at_ms is not None and (
        not 1 <= len(at_ms) <= 128 or any(type(time) is not int or time < 0 for time in at_ms)
    ):
        raise ValueError("at_ms requires 1 to 128 nonnegative integer milliseconds")
    count = len(at_ms) if at_ms is not None else max_frames
    with _comparison(
        directory, folder, index_bytes=_INDEX_BYTES if count >= 4 else 0
    ) as comparison:
        candidates = (
            _instants(comparison.pages, max_frames) if at_ms is None else sorted(set(at_ms))
        )
        frames = [comparison.frame(time_ms) for time_ms in candidates]
    compared = [frame for frame in frames if frame["worst_sprite"] is not None]
    worst_frame = (
        max(compared, key=lambda frame: cast("float", frame["worst_displacement"]))
        if compared
        else frames[0]
    )
    return {
        "frames": frames,
        "checked_count": len(frames),
        "worst_displacement": worst_frame["worst_displacement"],
        "worst_sprite": worst_frame["worst_sprite"],
        "worst_time_ms": worst_frame["time_ms"],
        "reference": "Compiled timeline and independent storyboard readback",
    }
