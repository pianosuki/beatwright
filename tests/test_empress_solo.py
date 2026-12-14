"""Check the bullet and wing geometry in The Empress solo."""

from __future__ import annotations

import importlib.util
import json
import math
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.slow

ROOT = Path(__file__).resolve().parents[1] / "examples" / "the-empress" / "template"


def load(name: str) -> object:
    path = ROOT / "scenes" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"empress_{name}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    sys.modules[f"empress_{name}"] = module
    spec.loader.exec_module(module)
    return module


sys.path.insert(0, str(ROOT))
SOLO = load("solo")
PATTERNS = load("patterns")
CONFIG = json.loads((ROOT / "data" / "solo.json").read_text(encoding="utf-8"))


def texture(size: int = 128, design: int = 128) -> object:
    return SOLO.Texture(
        ref="sha256:" + "0" * 64,
        width=size * 9 / 8,
        height=size * 9 / 8,
        visible_width=64.0,
        visible_height=64.0,
        compensation=design / size,
    )


def test_pattern_registry_is_complete() -> None:
    assert set(PATTERNS.REGISTRY) == {
        "spokes",
        "counter_spiral",
        "petals",
        "braid",
        "rosette",
        "pinwheel",
        "flower",
        "double_spiral",
    }


def test_bullet_field_geometry_matches_the_reviewed_chains() -> None:
    solo = SOLO.Solo.load(CONFIG)
    duration, gap, spawn = SOLO.bullet_geometry(solo, 51.84082654876483)
    assert (duration, gap) == (2889, 440)
    assert spawn == pytest.approx(67.64994986294984)

    section, group, index = 0, 0, 11
    start, stop = solo.chords_ms[section : section + 2]
    birth = round(start + (stop - gap - start) * index / (int(solo.bullets["per_group"]) - 1))
    assert (birth, birth + duration) == (189759, 192648)

    origin = SOLO.apple_center(birth, solo)
    angle = PATTERNS.angle(
        solo.patterns[section], group, int(solo.bullets["groups"]), index / 11, 0.0
    )
    assert origin == pytest.approx((321.6268077419298, 241.04189014214475))
    assert (
        origin[0] + spawn * math.cos(angle),
        origin[1] + spawn * math.sin(angle),
    ) == pytest.approx((382.542009, 270.467287))


def test_bullet_field_builds_every_reviewed_sprite() -> None:
    solo = SOLO.Solo.load(CONFIG)
    field = SOLO.BulletField(solo, 51.84082654876483, {index: texture() for index in range(8)})
    elements = field.elements()
    assert len(elements) == 1152
    assert len({element.id for element in elements}) == 1152
    assert {element.order for element in elements} == {-60, -59, -58, -57}
    assert elements[0].id == "v7-bullet-0-0-11"


def test_wing_curves_have_the_reviewed_point_counts() -> None:
    curves = SOLO.wing_curves(180, 24)
    assert len(curves["contour"]) == 180
    assert [len(curves[f"rib-{index}"]) for index in range(3)] == [24, 24, 24]
    assert len(curves["contour"]) + sum(len(curves[f"rib-{index}"]) for index in range(3)) == 252


def test_wings_start_at_the_apple_and_suction_ends_on_it() -> None:
    solo = SOLO.Solo.load(CONFIG)
    wings = SOLO.DevilWings(solo, texture()).elements()
    assert len(wings) == 504
    assert len({element.id for element in wings}) == 504
    first = wings[0]
    assert first.id == "v7-wing--1-contour-0"
    assert (first.during[0].resolve(), first.during[1].resolve()) == (202643, 216074)
    assert first.transform.position.default == pytest.approx(
        (SOLO.canvas_x(313.953578), SOLO.canvas_y(239.280618))
    )
    arrival = first.transform.position.segments[-1].to_value
    center = SOLO.apple_sway(216074, solo)
    assert arrival == (SOLO.canvas_x(center[0]), SOLO.canvas_y(center[1]))


def test_apple_stack_holds_five_layers_and_its_flashes() -> None:
    solo = SOLO.Solo.load(CONFIG)
    stack = SOLO.AppleStack(solo, texture(512), texture(512), texture(512)).elements()
    layers = [element for element in stack if element.id.startswith("v7-solo-apple-")]
    flashes = [element for element in stack if element.id.startswith("v71-solo-apple-flash-")]
    assert len(layers) == 5
    assert len(flashes) == 44
    aura = layers[0]
    assert aura.id == "v7-solo-apple-aura"
    assert aura.transform.scale.default == pytest.approx((0.3515, 0.3515))
    assert aura.opacity.default == 0.0
    assert aura.tint is not None
