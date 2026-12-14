"""Versioned encoded-sRGB composition structure and logical surface admission."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Self

from beatwright.model import JsonObject
from beatwright.model.ir.curves import identifier
from beatwright.model.ir.signals import Ref

if TYPE_CHECKING:
    from beatwright.model.scene import AffineDrawable, Rect

ENCODED_PROFILE = "encoded_srgb_source_over_v1"
MAX_PASSES = 16
MAX_PASS_DEPTH = 8
MAX_SURFACE_PIXELS = 16 * 1024 * 1024
MAX_PASS_WORK_PIXELS = 32 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class CanvasRect:
    """An explicit half-open clip rectangle in canvas coordinates, before output fit."""

    x: int
    y: int
    width: int
    height: int

    def __post_init__(self: Self) -> None:
        if any(type(v) is not int or not -16384 <= v <= 16384 for v in (self.x, self.y)):
            raise ValueError("CanvasRect origins must be integers in -16384..16384")
        if any(type(v) is not int or not 1 <= v <= 16384 for v in (self.width, self.height)):
            raise ValueError("CanvasRect extents must be integers in 1..16384")


def pass_identity(path: Iterable[str]) -> str:
    """Encode each path component so distinct source paths have distinct pass IDs."""
    return "@bw/pass/a" + "".join(
        f"_{len(part.encode('utf-8'))}_{part.encode('utf-8').hex()}" for part in path
    )


@dataclass(frozen=True, slots=True)
class IsolationPass:
    """Composite a contiguous drawable range into a clipped intermediate surface."""

    id: str
    source_path: tuple[str, ...]
    parent_id: str | None
    first: int
    end: int
    opacity_ref: Ref
    bounds: CanvasRect

    def __post_init__(self: Self) -> None:
        path = tuple(self.source_path)
        if not path or len(path) > 17:
            raise ValueError("Isolation pass requires a bounded source path")
        for part in path:
            identifier(part)
        if self.id != pass_identity(path):
            raise ValueError("Isolation pass ID must match its source path")
        if self.parent_id is not None:
            identifier(self.parent_id)
        if (
            type(self.first) is not int
            or type(self.end) is not int
            or not 0 <= self.first < self.end <= 64
        ):
            raise ValueError("Isolation pass requires a bounded nonempty drawable interval")
        if type(self.opacity_ref) is not Ref or type(self.bounds) is not CanvasRect:
            raise TypeError("Isolation pass requires a scalar Ref and CanvasRect")
        object.__setattr__(self, "source_path", path)

    def to_dict(self: Self) -> JsonObject:
        """Encode the drawable range, ancestry, bounds, and opacity binding."""
        return {
            **asdict(self),
            "source_path": list(self.source_path),
            "opacity_ref": self.opacity_ref.id,
        }


@dataclass(frozen=True, slots=True)
class Composition:
    """The compositing profile and its ordered isolation passes."""

    profile: str
    passes: tuple[IsolationPass, ...] = ()

    def __post_init__(self: Self) -> None:
        if self.profile != ENCODED_PROFILE or type(self.profile) is not str:
            raise ValueError(
                "Only explicit encoded_srgb_source_over_v1 composition is implemented. Beatwright does not yet support linear-light composition"
            )
        object.__setattr__(self, "passes", tuple(self.passes))
        if any(type(p) is not IsolationPass for p in self.passes):
            raise TypeError("Composition passes require IsolationPass records")
        if len(self.passes) > MAX_PASSES:
            raise ValueError("Composition exceeds 16 isolated passes")

    def to_dict(self: Self) -> JsonObject:
        """Encode the profile and ordered passes for the scene snapshot."""
        return {"profile": self.profile, "passes": [p.to_dict() for p in self.passes]}


def validate_composition(value: object, rows: Sequence[JsonObject]) -> Composition:
    """Check the pass tree and its coverage of the drawable list."""
    if type(value) is not dict or set(value) != {"profile", "passes"}:
        raise ValueError("Composition requires exact profile and passes fields")
    if value["profile"] != ENCODED_PROFILE:
        raise ValueError(
            "Unsupported composition profile. Beatwright does not implement linear-light composition"
        )
    passes = value["passes"]
    if type(passes) is not list or len(passes) > MAX_PASSES:
        raise ValueError("Composition exceeds 16 isolated passes")
    admitted: list[IsolationPass] = []
    stack: list[IsolationPass] = []
    seen: set[str] = set()
    fields = {"id", "source_path", "parent_id", "first", "end", "opacity_ref", "bounds"}
    for wire in passes:
        if type(wire) is not dict or set(wire) != fields:
            raise ValueError("Isolation pass fields are invalid")
        path = wire["source_path"]
        if type(path) is not list or not path or len(path) > 17:
            raise ValueError("Isolation pass requires a bounded source path")
        for part in path:
            identifier(part)
        if (
            type(wire["id"]) is not str
            or wire["id"] != pass_identity(tuple(path))
            or wire["id"] in seen
        ):
            raise ValueError("Isolation pass ID must be unique and match its source path")
        seen.add(wire["id"])
        first, end = wire["first"], wire["end"]
        if type(first) is not int or type(end) is not int or not 0 <= first < end <= len(rows):
            raise ValueError("Isolation pass requires a nonempty contiguous drawable range")
        if any(r["source_path"] == path for r in rows):
            raise ValueError("Isolation path cannot also name a drawable")
        descendants = [i for i, r in enumerate(rows) if r["source_path"][: len(path)] == path]
        if descendants != list(range(first, end)):
            raise ValueError("Isolation range must contain exactly its source descendants")
        while stack and first >= stack[-1].end:
            stack.pop()
        expected_parent = stack[-1] if stack else None
        if wire["parent_id"] != (expected_parent.id if expected_parent else None):
            raise ValueError("Isolation passes must use canonical nested preorder")
        if expected_parent and (
            end > expected_parent.end
            or path[: len(expected_parent.source_path)] != list(expected_parent.source_path)
            or len(path) <= len(expected_parent.source_path)
        ):
            raise ValueError("Isolation ranges cannot interleave or escape their parent")
        if len(stack) >= MAX_PASS_DEPTH:
            raise ValueError("Isolation nesting exceeds 8 passes")
        bounds = wire["bounds"]
        if type(bounds) is not dict or set(bounds) != {"x", "y", "width", "height"}:
            raise ValueError("Isolation bounds require an explicit canvas rectangle")
        record = IsolationPass(
            wire["id"],
            tuple(path),
            wire["parent_id"],
            first,
            end,
            Ref(wire["opacity_ref"]),
            CanvasRect(**bounds),
        )
        admitted.append(record)
        stack.append(record)
    return Composition(value["profile"], tuple(admitted))


def composition_roots(
    rects: Sequence[Rect | AffineDrawable],
    passes: Sequence[IsolationPass],
    indices: Iterable[int] | None = None,
) -> tuple[str, ...]:
    """List the signal roots needed to draw the selected rows and their passes."""
    indices = range(len(rects)) if indices is None else indices
    roots: list[str] = []
    for i in indices:
        roots.extend(p.opacity_ref.id for p in passes if p.first <= i < p.end)
        row = rects[i]
        from beatwright.model.scene import drawable_bindings

        roots.extend(ref.id for ref, _ in drawable_bindings(row))
    return tuple(dict.fromkeys(roots))


def surface_admission(
    canvas_width: int,
    canvas_height: int,
    passes: Sequence[IsolationPass | JsonObject],
    *,
    output_width: int | None = None,
    output_height: int | None = None,
    tint_pixels: int = 0,
    conservative_full_surfaces: bool = False,
) -> dict[str, int]:
    """Logical allocation estimate, excluding opaque backend/driver allocations."""
    if any(type(v) is not int or not 1 <= v <= 16384 for v in (canvas_width, canvas_height)):
        raise ValueError("Composition canvas dimensions are invalid")
    ow = canvas_width if output_width is None else output_width
    oh = canvas_height if output_height is None else output_height
    if any(type(v) is not int or not 1 <= v <= 16384 for v in (ow, oh)):
        raise ValueError("Composition output dimensions are invalid")
    if type(tint_pixels) is not int or tint_pixels < 0:
        raise ValueError("Tint scratch pixel estimate must be nonnegative")
    scale = min(Fraction(ow, canvas_width), Fraction(oh, canvas_height))
    dx, dy = (ow - canvas_width * scale) / 2, (oh - canvas_height * scale) / 2
    stage = ow * oh
    stack: list[tuple[int, tuple[int, int, int, int], int]] = []
    peak, work = stage + 2 * tint_pixels, 0
    for p in passes:
        wire = p.to_dict() if isinstance(p, IsolationPass) else p
        first, end = wire["first"], wire["end"]
        while stack and first >= stack[-1][0]:
            stack.pop()
        b = wire["bounds"]
        parent = stack[-1][1] if stack else (0, 0, canvas_width, canvas_height)
        left, top = max(parent[0], b["x"]), max(parent[1], b["y"])
        right, bottom = min(parent[2], b["x"] + b["width"]), min(parent[3], b["y"] + b["height"])
        area = 0
        if left < right and top < bottom:
            area = (
                stage
                if conservative_full_surfaces
                else (math.ceil(right * scale + dx) - math.floor(left * scale + dx))
                * (math.ceil(bottom * scale + dy) - math.floor(top * scale + dy))
            )
        stack.append((end, (left, top, right, bottom), area))
        work += area
        peak = max(peak, stage + 2 * tint_pixels + sum(s[2] for s in stack))
    if peak > MAX_SURFACE_PIXELS or work > MAX_PASS_WORK_PIXELS:
        raise ValueError(
            "Composition exceeds 16 Mi-pixel live surfaces or 32 Mi-pixel pass work. Reduce output, bounds or nesting"
        )
    return {"peak_pixels": peak, "work_pixels": work}
