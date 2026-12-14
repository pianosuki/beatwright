"""Structural opacity track proof shared by direct and single-raster osu! sprites."""

from typing import Self

from beatwright.model import JsonObject
from beatwright.targets.osu.commands import (
    DrawOsuUnsupported,
    ScalarTrack,
    _crop_track,
    _curve_track,
    _integer,
    _rational,
    _scalar,
)


class OpacityProof:
    """Prove placed millisecond tracks once per prepared slot and exact window."""

    def __init__(self: Self, plan: JsonObject) -> None:
        def index(name: str) -> dict[str, JsonObject]:
            rows = plan.get(name)
            if type(rows) is not list or any(
                type(row) is not dict or type(row.get("id")) is not str for row in rows
            ):
                raise DrawOsuUnsupported(f"Malformed {name} table in opacity proof")
            by_id = {row["id"]: row for row in rows}
            if len(by_id) != len(rows):
                raise DrawOsuUnsupported(f"Duplicate {name} identity in opacity proof")
            return by_id

        self._by_id = index("instructions")
        self._slots = plan["instructions"]
        self._bindings = index("bindings")
        self._curves = index("curves")
        self._clocks = index("clocks")
        self._domains = index("domains")
        self._tracks: dict[tuple[object, ...], ScalarTrack] = {}
        self._placed_tracks: dict[tuple[object, ...], ScalarTrack] = {}
        self._visited = self._segments = 0

    def admit(self: Self, depth: int) -> None:
        """Charge one node visit and reject excessive proof depth or work."""
        self._visited += 1
        if depth > 64 or self._visited > 4096:
            raise DrawOsuUnsupported("Direct proof exceeds 64 levels or 4096 visited records")

    def _charge_segments(self: Self, count: int) -> None:
        # Multiplication chains and one curve bound to many windows can expand
        # far beyond the prepared wire before aggregate output admission.
        self._segments += count
        if self._segments > 65536:
            raise DrawOsuUnsupported("Opacity proof exceeds 65536 segment visits")

    def track(self: Self, root_id: str, start: int, end: int) -> ScalarTrack:
        """Resolve and bound a representable opacity track."""
        try:
            track = self._alpha(self._by_id[root_id], start, end)
        except (TypeError, KeyError, IndexError) as error:
            raise DrawOsuUnsupported(f"Malformed prepared opacity graph for {root_id!r}") from error
        self._charge_segments(len(track.segments))
        if any(not 0 <= value <= 1 for value in track.values):
            raise DrawOsuUnsupported(f"Opacity root {root_id!r} leaves [0,1]")
        return track

    def _alpha(self: Self, node: JsonObject, start: int, end: int, depth: int = 0) -> ScalarTrack:
        key = node["slot"], start, end
        if key not in self._tracks:
            self.admit(depth)
            self._tracks[key] = self._alpha_inner(node, start, end, depth)
        return self._tracks[key]

    def _alpha_inner(self: Self, node: JsonObject, start: int, end: int, depth: int) -> ScalarTrack:
        op = node["op"]
        expected = {"constant_v1": (), "binding_read_v1": (), "scalar_math_v1": ("left", "right")}
        if op not in expected or (op == "scalar_math_v1" and node["operator"] != "multiply"):
            raise DrawOsuUnsupported(f"Unsupported opacity graph operation {op!r}")
        args = node["operands"]
        if tuple(arg["address"] for arg in args) != expected[op] or any(
            type(arg["slot"]) is not int or not 0 <= arg["slot"] < node["slot"] for arg in args
        ):
            raise DrawOsuUnsupported("Malformed operands in opacity proof")
        if op == "constant_v1":
            value = _scalar(node["constant"])
            return ScalarTrack(value, (), (value,))
        if op == "scalar_math_v1":
            args = {arg["address"]: self._slots[arg["slot"]] for arg in node["operands"]}
            left, right = (
                self._alpha(args["left"], start, end, depth + 1),
                self._alpha(args["right"], start, end, depth + 1),
            )
            if left.segments and right.segments:
                raise DrawOsuUnsupported(
                    "Animated opacity products have no direct osu! proof. "
                    "A compiled timeline delivers this directly"
                )
            fixed, varying = (right, left) if left.segments else (left, right)
            self._charge_segments(len(varying.segments))
            factor = fixed.default
            return ScalarTrack(
                varying.default * factor,
                tuple(
                    (a, b, first * factor, last * factor) for a, b, first, last in varying.segments
                ),
                tuple(value * factor for value in varying.values),
            )
        return self.placed_track(node, start, end)

    def placed_track(
        self: Self, node: JsonObject, start: int, end: int, *, axis: str | None = None
    ) -> ScalarTrack:
        """Read and cache an exact placed track, optionally selecting one axis."""
        key = node["slot"], start, end, axis
        if key not in self._placed_tracks:
            self._placed_tracks[key] = self._placed_track(node, start, end, axis=axis)
        return self._placed_tracks[key]

    def _placed_track(
        self: Self, node: JsonObject, start: int, end: int, *, axis: str | None = None
    ) -> ScalarTrack:
        """Prove a scalar or vec2 coordinate on the same forward placed clock."""
        curve, origin, extent = self.placed_curve(node, start, end)
        self._charge_segments(len(curve["steps"]) + len(curve.get("tweens", ())))
        return _crop_track(_curve_track(curve, extent, axis=axis), start - origin, end - origin)

    def placed_curve(
        self: Self, node: JsonObject, start: int, end: int
    ) -> tuple[JsonObject, int, int]:
        """Inspect a validated identity-placed curve before target lowering."""
        if node["op"] != "binding_read_v1" or node["operands"]:
            raise DrawOsuUnsupported("Placed track requires a binding read without operands")
        binding = self._bindings.get(node["binding"], {})
        clock_key = binding.get("clock")
        curve_key = binding.get("curve")
        clock = self._clocks.get(clock_key) if isinstance(clock_key, str) else None
        curve = self._curves.get(curve_key) if isinstance(curve_key, str) else None
        if clock is None or curve is None:
            raise DrawOsuUnsupported("Opacity requires a placed global curve")
        origin = _rational(clock["start_ms"])
        finish = _rational(clock["end_ms"])
        extent = _rational(clock["duration"])
        if (
            self._domains.get(curve["domain"], {}).get("unit") != "milliseconds"
            or self._domains.get(clock["destination_domain"], {}).get("unit") != "milliseconds"
            or clock.get("unit", "milliseconds") != "milliseconds"
            or clock["source_domain"] != curve["domain"]
            or origin.denominator != 1
            or extent <= 0
            or finish - origin != extent
            or not origin <= start < end <= finish
            or _rational(clock["source_start"]) != 0
            or _rational(clock["source_rate"]) != 1
            or _rational(clock["source_extent"]) != extent
            or clock["start_side"] != "right"
            or clock["end_side"] != "right"
        ):
            raise DrawOsuUnsupported(
                "Opacity clock must be forward identity covering drawable window"
            )
        return curve, int(origin), _integer(extent, "Clock duration")
