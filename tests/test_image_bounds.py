"""Exercise the native image bound against the source-only proof."""

from __future__ import annotations

import math
from random import Random

from pytest import MonkeyPatch

from beatwright.model import JsonObject
from beatwright.render import svg_bounds
from beatwright.runtime.engine import native_module


def _row(matrix: tuple[float, ...], width: float, height: float, pw: int, ph: int) -> JsonObject:
    return {
        "kind": "image",
        "map": dict(zip(("a", "b", "c", "d", "tx", "ty"), matrix, strict=True)),
        "asset": {"pixel_width": pw, "pixel_height": ph},
        "width": width,
        "height": height,
    }


def test_native_bound_matches_every_edge_and_unknown_case(monkeypatch: MonkeyPatch) -> None:
    native = native_module()._image_bounds
    random = Random(924)
    rows = []
    for _ in range(384):
        matrix = (
            *(random.uniform(-3, 3) for _ in range(4)),
            random.uniform(-500, 800),
            random.uniform(-500, 800),
        )
        rows.append(
            _row(
                matrix,
                2 ** random.uniform(-18, 15),
                2 ** random.uniform(-18, 15),
                random.randint(1, 4096),
                random.randint(1, 4096),
            )
        )
    identity = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    for x in (0.0, -1.0, 1.0, 2.0**-22, 2.0**-149, 2.0**99, 1e240, math.inf, math.nan):
        rows.append(_row(identity, x, 1.0, 1, 1))
        rows.append(_row((x, *identity[1:]), 1.0, 1.0, 1, 1))
        rows.append(_row((*identity[:5], x), 1.0, 1.0, 1, 1))
    rows.append(_row((1.0, 0.5, 2.0, 1.0, 0.0, 0.0), 18.0, 6.0, 1, 1))

    def measure() -> list[svg_bounds.RowBounds]:
        return [
            svg_bounds.sampled_row_bounds(
                row,
                canvas_width=960,
                canvas_height=540,
                output_width=(64, 960, 3840)[i % 3],
                output_height=(540, 2160)[i % 2],
                depth=(0, 16, 64)[i % 3],
            )
            for i, row in enumerate(rows)
        ]

    monkeypatch.setattr(svg_bounds, "_native_image_bounds", None)
    reference = measure()
    assert any(bound.overall is None for bound in reference)
    assert any(bound.overall is not None for bound in reference)
    monkeypatch.setattr(svg_bounds, "_native_image_bounds", native)
    assert measure() == reference


def test_unqualified_sizes_and_depth_stay_unknown() -> None:
    native_module()
    row = _row((1.0, 0.0, 0.0, 1.0, 0.0, 0.0), 50.0, 50.0, 1, 1)
    for width, depth in ((0, 0), (16385, 0), (65536, 0), (5, -1), (5, 65), (5, 256)):
        result = svg_bounds.sampled_row_bounds(
            row,
            canvas_width=960,
            canvas_height=540,
            output_width=width,
            output_height=540,
            depth=depth,
        )
        assert result.overall is None
