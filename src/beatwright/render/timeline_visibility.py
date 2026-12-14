"""Select the timeline rows visible on the reference canvas."""

from __future__ import annotations

import math
from typing import cast

from beatwright.model import JsonObject
from beatwright.render.svg_resources import visible_timeline_frames


def visible_timeline_frame(frame: dict[str, object], width: int, height: int) -> dict[str, object]:
    """Drop rows that cannot reach the reference canvas."""
    if (width, height) == (960, 540):
        # Quickly reject distant images. Use interval bounds for rows near the edge
        # and any rows this check cannot classify.
        rows = frame.get("drawables")
        if not isinstance(rows, list):
            raise ValueError("Timeline frame has no drawable list")
        drawables = [
            row for row in rows if not _distant_timeline_image(cast(JsonObject, row), width, height)
        ]
        frame = {**frame, "drawables": drawables}
    (visible,) = visible_timeline_frames([frame], viewport=(width, height, width, height))
    return visible


def _distant_timeline_image(row: JsonObject, width: int, height: int) -> bool:
    mapping = row.get("map")
    if row["kind"] != "image" or not isinstance(mapping, dict):
        return False
    a, b, c, d, x, y = (mapping[key] for key in ("a", "b", "c", "d", "tx", "ty"))
    if 0 <= x <= width and 0 <= y <= height:
        return False
    half_width, half_height = row["width"] / 2, row["height"] / 2
    rx = abs(a) * half_width + abs(c) * half_height
    ry = abs(b) * half_width + abs(d) * half_height
    asset = row["asset"]
    pw, ph = asset["pixel_width"], asset["pixel_height"]
    sx, sy = 2 * half_width / pw, 2 * half_height / ph
    component = max(1.0, abs(a * sx), abs(b * sx), abs(c * sy), abs(d * sy))
    if not all(
        math.isfinite(value) and abs(value) <= 16384
        for value in (x, y, rx, ry, component * max(pw, ph) / 2)
    ):
        return False
    if min(sx, sy) < 2**-12 or min(rx, ry) <= 4:
        return False
    if abs(a * d - b * c) <= 2**-12 * max(abs(a), abs(b), abs(c), abs(d)) ** 2:
        return False
    # The binary32 reserve is at most 20 pixels at this magnitude.
    # Use 32 pixels to also cover edge antialiasing and rounding.
    return bool(x + rx < -32 or y + ry < -32 or x - rx > width + 32 or y - ry > height + 32)
