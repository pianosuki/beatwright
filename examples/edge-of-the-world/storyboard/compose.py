"""Turn a stream of projected poses into a file and a cost report."""

from __future__ import annotations

import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from multiprocessing import get_context
from typing import TYPE_CHECKING, Self

from film import wake

from beatwright.targets.osu.stream import sprite_stream
from beatwright.targets.osu.visits import Collector, Residual

from . import lights, policy, shots

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from pathlib import Path

    from beatwright.targets.osu.stream import SpriteStream
    from beatwright.targets.osu.visits import Completed, FittedVisit


_NAMES = (
    "",
    "sky",
    "basilica",
    "pools and river",
    "first launch",
    "city",
    "figures",
    "credit vault",
    "strings",
    "spiral",
    "second launch",
    "trefoil",
    "bottle",
    "disk",
    "return",
    "fractures",
)


def _group(scene: int, feature: int) -> str:
    match scene:
        case 2 if 9000 <= feature <= 9008:
            return "dome rings"
        case 2 if 9400 <= feature < 9720:
            return "dome joints"
        case 3 if 12000 <= feature < 12000 + 32 * 86 and 18 <= (feature - 12000) % 32 <= 25:
            return "reeds"
        case 3 if feature == 32000:
            return "guide"
        case 3 if 32001 <= feature < 32100:
            return "trail"
        case 3 if 32100 <= feature < 32292:
            return "sparks"
        case 5 if 100000 <= feature < 900000:
            return "masonry"
        case 6 if 10000 <= feature < 30000:
            return "first star and triangle"
        case 8 if feature >= 400:
            return "plucked strings"
        case 11 if feature >= 10000:
            return "triangle"
        case 13 | 14 if 1000000 <= feature < 1200000:
            return "tiling"
        case 13 | 14 if feature >= 1200000 or feature < 2:
            return "rim"
        case 13 if 28000 <= feature < 100000:
            return "portal fracture"
    return "other"


@dataclass(slots=True)
class _Cost:
    samples: int = 0
    visits: int = 0
    emitted: int = 0
    size: int = 0
    commands: int = 0
    maximum: list[float] = field(default_factory=lambda: [0.0] * 6)

    def add(self: Self, fit: FittedVisit, size: int, colours: int) -> None:
        self.emitted += 1
        self.size += size
        self.commands += sum(fit.counts) + colours
        for i, v in enumerate(fit.error):
            self.maximum[i] = max(self.maximum[i], v)

    def report(self: Self) -> dict[str, object]:
        return {
            "samples": self.samples,
            "visits": self.visits,
            "sprites": self.emitted,
            "bytes": self.size,
            "commands": self.commands,
            "max_abs_error": dict(zip(Residual._fields, self.maximum, strict=True)),
        }


@dataclass(slots=True)
class _Writer:
    out: SpriteStream
    sizes: Mapping[str, tuple[int, int]]
    upload: float
    labels: bool = False
    groups: dict[str, _Cost] = field(default_factory=lambda: defaultdict(_Cost))
    used: set[str] = field(default_factory=lambda: {"field", "iris"})

    def add(self: Self, item: Completed) -> None:
        scene, feature = shots.identity(item.key)
        source = shots.SOURCES[item.texture]
        stats = item.visit.summary
        group = f"{_NAMES[scene]} / {_group(scene, feature)}"
        cost = self.groups[group]
        cost.visits += 1
        cost.samples += len(item.visit.data) // 32
        style = policy.style(scene, feature, source, stats, self.sizes, upload=self.upload)
        if style is None:
            return
        fit = item.visit.fit(style.output, tolerance=style.tolerance)
        colours = lights.colours(scene, feature, source, item.visit.data)
        layer = shots.order(scene, feature, source, stats.start_ms)
        size = self.out.sprite(
            f"sb/{style.texture}.png",
            fit,
            birth=item.order,
            layer=layer,
            colours=colours,
            compact=True,
            label=group if self.labels else None,
        )
        self.used.add(style.texture)
        cost.add(fit, size, colours.count(b"\n"))


def _frames(times: Sequence[int], workers: int, reed_height: float) -> Iterator[bytes]:
    sample = partial(shots.frame, reed_height=reed_height)
    if workers == 1:
        yield from map(sample, times)
        return
    # Collect results in song order because workers can finish out of order.
    with ProcessPoolExecutor(workers, mp_context=get_context("spawn")) as pool:
        yield from pool.map(sample, times, chunksize=4, buffersize=2 * workers)


def compose(
    target: Path,
    times: Sequence[int],
    sizes: Mapping[str, tuple[int, int]],
    *,
    upload: float,
    workers: int,
    reed_height: float = 1.0,
    labels_path: Path | None = None,
) -> dict[str, object]:
    """Project, join and fit in one pass. Only unsorted command blocks go to disk."""
    if not 1 <= workers <= 8 or len(times) < 2:
        raise ValueError("Use 1 to 8 workers and at least two sample times")
    wake.check_reed_height(reed_height)
    bank = Collector(max_live_samples=4_194_304)
    prefix, suffix = lights.prefix(), lights.suffix()
    with sprite_stream(target.parent) as out:
        writer = _Writer(out, sizes, upload, labels=labels_path is not None)
        frames = _frames(times, workers, reed_height)
        for i, (t, frame) in enumerate(zip(times, frames, strict=True)):
            for item in bank.packed(t, frame):
                writer.add(item)
            if i % 500 == 0:
                print(f"{i + 1} / {len(times)} samples at {t} ms", file=sys.stderr, flush=True)
        for item in bank.finish():
            writer.add(item)
        profile = out.write_new(target, prefix=prefix, suffix=suffix, labels_path=labels_path)
    return {
        "profile": profile,
        "reed_height": reed_height,
        "first_ms": times[0],
        "last_ms": times[-1],
        "sample_times": len(times),
        "peak_live_samples": bank.peak_samples,
        "fields_and_headers_bytes": len(prefix) + len(suffix),
        "used_textures": sorted(writer.used),
        "features": {name: c.report() for name, c in sorted(writer.groups.items())},
    }
