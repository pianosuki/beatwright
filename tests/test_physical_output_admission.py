"""Physical contributions retain the legacy admission bounds and attribution."""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
from types import SimpleNamespace

import pytest
from pytest import MonkeyPatch

from beatwright.targets.osu import bake as bake
from beatwright.targets.osu.commands import DrawOsuUnsupported
from beatwright.targets.osu.scene_plan import TargetOperation


def operation(kind: str, **kwargs: object) -> TargetOperation:
    return TargetOperation(0, 1, ("row",), Fraction(0), Fraction(10), kind, "reason", **kwargs)


def test_estimates_match_legacy_operation_totals_and_keep_physical_order() -> None:
    direct = operation("direct", command_count=4)
    capture = operation(
        "bounded_raster_bake",
        raster_width=10,
        raster_height=20,
        raster_work_pixels=300,
        peak_surface_pixels=200,
        visibility_runs=((Fraction(0), Fraction(2)), (Fraction(5), Fraction(8))),
    )
    plan = SimpleNamespace(
        scene=SimpleNamespace(id="scene"), scene_error=None, operations=(direct, capture, direct)
    )
    estimates = tuple(bake.estimate_osu_operation(plan, op) for op in plan.operations)
    assert [e.classification for e in estimates] == ["direct", "bounded_raster_bake", "direct"]
    assert estimates[1].runs == capture.visibility_runs
    assert (
        bake.admit_physical_outputs(estimates, allow_static_bake=True)
        == bake.admit_osu_plans((plan,), allow_static_bake=True)
        == {
            "static_bakes": 1,
            "raster_work_pixels_upper_bound": 300,
            "raster_asset_pixels_upper_bound": 200,
            "commands_upper_bound": 17,
            "known_direct_asset_bytes": 0,
            "known_direct_asset_pixels": 0,
        }
    )


@pytest.mark.parametrize(
    "limit,field,value",
    [
        ("MAX_BAKES", "raster_count", 2),
        ("MAX_BAKE_WORK", "raster_work_pixels", 300),
        ("MAX_ASSET_PIXELS", "raster_asset_pixels", 200),
        ("MAX_SURFACE_PIXELS", "peak_surface_pixels", 200),
        ("MAX_DIRECT_COMMANDS", "commands", 6),
    ],
)
def test_each_limit_accepts_exact_and_rejects_one_less(
    monkeypatch: MonkeyPatch, limit: str, field: str, value: int
) -> None:
    estimate = bake.PhysicalOutputEstimate(
        owners=("one", "two"),
        source_path=("scope",),
        classification="bounded_raster_bake",
        **{field: value},
    )
    monkeypatch.setattr(bake, limit, value)
    bake.admit_physical_outputs((estimate,), allow_static_bake=True)
    monkeypatch.setattr(bake, limit, value - 1)
    with pytest.raises(DrawOsuUnsupported):
        bake.admit_physical_outputs((estimate,), allow_static_bake=True)


def test_conflicts_and_refusal_follow_output_order() -> None:
    direct = bake.PhysicalOutputEstimate(("a",), ("row",), "direct", assets=(("x", b"a"),))
    conflict = replace(direct, owners=("b",), assets=(("x", b"b"),))
    unsupported = bake.PhysicalOutputEstimate(("c",), ("row",), "unsupported", reason="bad")
    with pytest.raises(DrawOsuUnsupported, match="Conflicting direct asset"):
        bake.admit_physical_outputs((direct, conflict, unsupported))
    with pytest.raises(DrawOsuUnsupported, match=r"c/.*bad"):
        bake.admit_physical_outputs((direct, unsupported, conflict))


def test_estimate_report_is_json_safe_and_preserves_exact_runs() -> None:
    import json

    from beatwright.render.capture_cost import CaptureCost

    cost = CaptureCost(*range(1, 15))
    estimate = bake.PhysicalOutputEstimate(
        owners=("a", "b"),
        source_path=("scope",),
        classification="bounded_raster_bake",
        output_index=2,
        capture_key="capture",
        runs=((Fraction(1, 3), Fraction(2, 3)),),
        capture_cost=cost,
        assets=(("sb/example.png", b"private bytes"),),
    )
    report = estimate.to_dict()
    assert report["owners"] == ["a", "b"]
    assert report["capture_cost"] == cost.to_dict()
    assert report["direct_asset_paths"] == ["sb/example.png"]
    assert "private bytes" not in json.dumps(report)
    assert report["runs"][0]["start_ms"] == {"numerator": "1", "denominator": "3"}


def test_refusal_reports_dynamic_limit_and_contributor(monkeypatch: MonkeyPatch) -> None:
    estimate = bake.PhysicalOutputEstimate(
        owners=("first", "second"),
        source_path=("clip",),
        classification="bounded_raster_bake",
        output_index=4,
        capture_key="key",
        raster_work_pixels=14,
    )
    monkeypatch.setattr(bake, "MAX_BAKE_WORK", 13)
    with pytest.raises(DrawOsuUnsupported) as error:
        bake.admit_physical_outputs((estimate,), allow_static_bake=True)
    message = str(error.value)
    assert "work or 16 Mi-pixel asset bound" in message
    assert "raster work pixels required 14, limit 13" in message
    assert "phase physical output admission" in message
    assert "first" in message and "second" in message and "output_index 4" in message
    assert "capture_key 'key'" in message


def test_direct_asset_limit_attributes_first_crossing_before_capture(
    monkeypatch: MonkeyPatch,
) -> None:
    import io

    from PIL import Image

    png = io.BytesIO()
    Image.new("RGBA", (1, 1)).save(png, format="PNG")
    data = png.getvalue()
    direct = bake.PhysicalOutputEstimate(
        ("prefix",), ("image",), "direct", output_index=0, assets=(("sb/x.png", data),)
    )
    capture = bake.PhysicalOutputEstimate(
        ("later",), ("scope",), "bounded_raster_bake", output_index=1, raster_count=1
    )
    monkeypatch.setattr(bake, "MAX_ASSET_BYTES", len(data) - 1)
    with pytest.raises(DrawOsuUnsupported) as error:
        bake.admit_physical_outputs((direct, capture), allow_static_bake=True)
    assert "owners ('prefix',)" in str(error.value)
    assert "output_index 0" in str(error.value)
