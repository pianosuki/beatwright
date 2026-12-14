"""The character, seam and panel rigs reproduce the reviewed V5/V6 geometry."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.slow

ROOT = Path(__file__).resolve().parents[1] / "examples" / "the-empress" / "template"
sys.path.insert(0, str(ROOT))

from scenes import assets_gen as ASSETS
from scenes import character as CHARACTER
from scenes import core as CORE
from scenes import currents as CURRENTS
from scenes import ending as ENDING
from scenes import energy as ENERGY
from scenes import panels as PANELS
from scenes import particles as PARTICLES
from scenes import pulses as PULSES
from scenes import score
from scenes import solo_particles as SOLO_PARTICLES


def character() -> object:
    return CHARACTER.Character.load(
        json.loads((ROOT / "data" / "character.json").read_text(encoding="utf-8"))
    )


def test_scenery_matches_the_reviewed_camera() -> None:
    rig = character()
    assert rig.scenery_at(14199) == pytest.approx((320.0, 240.0, 0.51, 0.0))
    assert rig.scenery_at(20000) == pytest.approx(
        (325.4691526126126, 244.4723038108108, 0.5147808108108107, 0.008625171171171172),
        abs=1e-3,
    )
    assert rig.castle_alpha_at(188421) == 1.0
    assert rig.castle_alpha_at(215000) == 1.0


def test_body_matches_the_reviewed_portrait_rig() -> None:
    rig = character()
    assert rig.body_at(60000) == pytest.approx(
        (323.53776018181816, 244.52339718181818, 0.4749990909090909, 0.0057223636363636365),
        abs=1e-3,
    )
    assert rig.wing_at("wing_l", 60000) == pytest.approx(
        (318.8697169090909, 241.557256, 0.4749990909090909, -0.031761363636363636),
        abs=1e-3,
    )
    assert rig.presence_at(174199) == 0.0
    assert rig.presence_at(240000) == 1.0


def test_seam_point_matches_the_reviewed_currents() -> None:
    assert CURRENTS.seam_point(190000, 7.5 / 14, 0) == pytest.approx((357.141, 220.265), abs=0.5)
    assert CURRENTS.seam_point(207976, 7.5 / 14, 0) == pytest.approx((331.071, 122.273), abs=0.5)
    x, y, length, thickness, rotation = CURRENTS.ribbon_geometry(174199, 7 / 14, 8 / 14, 0)
    assert (x, y) == pytest.approx((357.5, 225.779454), abs=0.01)
    assert (length, thickness) == pytest.approx((0.2076, 0.18), abs=0.001)
    assert rotation == pytest.approx(-0.573474, abs=0.001)


def test_panel_records_cover_all_sixteen_crops() -> None:
    records = ASSETS.panel_records()
    assert len(records) == 16
    assert {record["depth"] for record in records} == {0, 1, 2}
    assert {record["family"] for record in records} == {"purple", "orange"}


def test_panel_pose_matches_the_reviewed_choreography() -> None:
    rig = CHARACTER.Character.load(
        json.loads((ROOT / "data" / "character.json").read_text(encoding="utf-8"))
    )
    panels = PANELS.CastlePanels.load(ASSETS.panel_records(), rig)
    assert panels.pose(panels.panels[0], 188421) == pytest.approx(
        (-36.293, 64.812, 0.5146, 0.5146, 0.00636), abs=0.01
    )
    assert panels.pose(panels.panels[0], 200865) == pytest.approx(
        (16.193, 374.837, 0.4104, 0.2873, -0.30088), abs=0.01
    )
    assert panels.pose(panels.panels[4], 207976) == pytest.approx(
        (260.359, 156.811, 0.2662, 0.6451, 0.62168), abs=0.01
    )


def test_panel_edges_and_ripples_match_the_reviewed_envelopes() -> None:
    rig = CHARACTER.Character.load(
        json.loads((ROOT / "data" / "character.json").read_text(encoding="utf-8"))
    )
    panels = PANELS.CastlePanels.load(ASSETS.panel_records(), rig)
    panel = panels.panels[0]
    assert panels.edge_alpha(panel, 188421) == pytest.approx(0.34, abs=1e-6)
    assert panels.edge_alpha(panel, 188500) == pytest.approx(0.2746, abs=2e-3)
    assert panels.edge_alpha(panel, 190199) == pytest.approx(0.6469, abs=2e-3)
    assert panels.edge_alpha(panel, 209754) == pytest.approx(0.96, abs=2e-3)
    orbit = panels.pose(panel, 212500)
    assert orbit[:2] == pytest.approx((613.09, 437.59), abs=0.5)
    assert panels.pose(panel, 215087) == pytest.approx(panels.pose(panel, 215089), abs=0.05)


def test_pulse_strengths_match_the_reviewed_cascade() -> None:
    strengths = PULSES.powers()
    assert strengths[106643] == pytest.approx(0.30)
    assert strengths[108421] == pytest.approx(0.46)
    assert strengths[113754] == pytest.approx(1.0)
    assert strengths[243532] == pytest.approx(0.36)
    assert strengths[243977] == pytest.approx(0.66)
    assert strengths.get(28421, 1.0) == pytest.approx(1.0)


def test_pulse_families_cover_every_reviewed_flash() -> None:
    rig = character()
    textures = {
        name: CORE.Texture(
            ref="sha256:" + "0" * 64,
            width=2160.0,
            height=1215.0,
            visible_width=1508.0,
            visible_height=1080.0,
            compensation=2.0,
        )
        for name in (
            "flandre-flash",
            "wing_l-flash",
            "wing_r-flash",
            "aura-flandre",
            "aura-wing_l",
            "aura-wing_r",
        )
    }
    pulses = PULSES.PortraitPulses(rig).elements(textures)
    assert len(pulses) == len(PULSES.FLASH_STARTS) * 3 * 3 + 6
    assert len({element.id for element in pulses}) == len(pulses)
    assert len(PULSES.Auras(rig).elements(textures)) == 6


def test_apple_depth_envelopes_match_the_reviewed_native_values() -> None:
    rig = character()
    assert CORE.depth_boost(rig, 15000) == pytest.approx(1.65, abs=1e-3)
    assert CORE.depth_boost(rig, 20000) == pytest.approx(4.0, abs=1e-3)
    assert CORE.depth_contract(115532) == pytest.approx(1.0, abs=1e-6)
    assert CORE.depth_contract(115532 + 222) == pytest.approx(0.224, abs=1e-3)
    assert CORE.depth_value(rig, 15000, 1)[0] == pytest.approx(325.9194, abs=1e-3)


def test_core_envelopes_match_the_reviewed_native_values() -> None:
    rig = character()
    assert CORE.core_alpha(rig, 20000) == pytest.approx(0.26, abs=1e-3)
    assert CORE.core_alpha(rig, 50000) == pytest.approx(0.44, abs=1e-3)
    assert CORE.signature_alpha(rig, 120000) == pytest.approx(0.196, abs=1e-3)
    assert CORE.chorus_alpha(rig, 120000) == pytest.approx(0.9447, abs=1e-3)
    assert CORE.purple_weight(100000) == pytest.approx(0.0)
    assert CORE.purple_weight(120000) == pytest.approx(1.0)
    assert CORE.purple_weight(130000) == pytest.approx(
        ((131310 - 130000) / (131310 - 129754)) ** 5, abs=1e-6
    )


def test_core_families_match_the_reviewed_sprite_counts() -> None:
    rig = character()
    textures = {
        name: CORE.Texture(
            ref="sha256:" + "0" * 64,
            width=576.0,
            height=360.0,
            visible_width=340.0,
            visible_height=328.0,
            compensation=2.0,
        )
        for name in (
            "energy-crimson-glow",
            "energy-purple-glow",
            "energy-orange-glow",
            "energy-crimson-apple",
            "apple-outline-mask",
            "apple-layer-0",
            "apple-layer-1",
            "apple-layer-2",
            "apple-layer-3",
            "eye-halo-0",
            "eye-halo-1",
            "eyes",
            "ray-crimson",
        )
    }
    assert len(CORE.CoreLights(rig).elements(textures)) == 3
    apple = CORE.WorldApple(rig).elements(textures)
    assert len(apple) == 15
    assert [item.id for item in apple] == [
        "drum-entry-apple-0",
        "drum-entry-apple-1",
        "apple-layer-1-14199",
        "apple-layer-1-216865",
        "v65-apple-red-underlay-14199",
        "v65-apple-red-underlay-216865",
        "drum-entry-apple-2",
        "apple-layer-2-14199",
        "apple-layer-2-216865",
        "drum-entry-apple-3",
        "apple-layer-3-14199",
        "apple-layer-3-216865",
        "apple-signature",
        "v72-chorus2-apple-signature-first",
        "v72-chorus2-apple-signature-return",
    ]
    assert len(CORE.EyeBreath(rig).elements(textures)) == 3
    assert len(CORE.CHOIRS) * 8 == 24


def test_spin_brakes_and_locks_at_the_lead_end() -> None:
    assert ENERGY.spin(120000, 115532, 129754) == pytest.approx(1.0638, abs=1e-3)
    assert ENERGY.spin(129754, 115532, 129754) == pytest.approx(
        ENERGY.spin(129738, 115532, 129754), abs=1e-6
    )


def test_energy_families_match_the_reviewed_counts() -> None:
    rig = character()
    names = set()
    for family in ("crimson", "purple", "orange", "gold"):
        for shape in ("broken", "ring", "glow"):
            names.add(f"energy-{family}-{shape}")
        names.add(f"ray-{family}")
    textures = {
        name: ENERGY.Texture(
            ref="sha256:" + "0" * 64,
            width=576.0,
            height=360.0,
            visible_width=340.0,
            visible_height=328.0,
            compensation=2.0,
        )
        for name in names
    }
    assert len(ENERGY.ChargeRelease(rig).elements(textures)) == 4 * 10 + 3 * 44
    assert len(ENERGY.LeadFlow(rig).elements(textures)) == 2 * (32 + 2)


def test_particle_fields_match_the_reviewed_counts() -> None:
    rig = character()
    textures = {
        f"spark-{family}": PARTICLES.Texture(
            ref="sha256:" + "0" * 64,
            width=72.0,
            height=72.0,
            visible_width=50.0,
            visible_height=50.0,
            compensation=2.0,
        )
        for family in ("crimson", "purple", "gold", "orange", "red", "ember", "scarlet")
    }
    assert len(PARTICLES.ChoirParticles(rig).elements(textures)) == 444
    assert len(PARTICLES.LeadParticles(rig).elements(textures)) == 592
    assert len(PARTICLES.RearAmbience(rig).elements(textures)) == 370


def test_solo_particles_and_ending_counts() -> None:
    rig = character()
    flames = {
        f"flame-purple-{index}": PARTICLES.Texture(
            ref="sha256:" + "0" * 64,
            width=576.0,
            height=360.0,
            visible_width=340.0,
            visible_height=328.0,
            compensation=2.0,
        )
        for index in range(6)
    }
    assert len(PARTICLES.PurpleFire(rig).elements(flames)) == 951
    black = flames["flame-purple-0"]
    assert len(ENDING.ReverseTransitions(rig).elements(black)) == 2
    ending = ENDING.Ending(rig, score.ARTWORK).elements(
        {"ending-context": black, "ending-expression": black}
    )
    assert len(ending) == 2


def test_solo_particles_match_the_reviewed_counts() -> None:
    rig = character()
    textures = {
        name: SOLO_PARTICLES.Texture(
            ref="sha256:" + "0" * 64,
            width=288.0,
            height=36.0,
            visible_width=234.0,
            visible_height=20.0,
            compensation=2.0,
        )
        for name in (
            "ray-red",
            "ray-orange",
            "ray-yellow",
            "ray-green",
            "ray-purple",
            "ray-pink",
            "spark-solo-rim",
        )
    }
    elements = SOLO_PARTICLES.SoloParticles(rig).elements(textures)
    assert len(elements) == 691
    survivors = sum(1 for mote in SOLO_PARTICLES._rain() + SOLO_PARTICLES._orbs() if mote.survives)
    assert survivors == 143
    rays = [mote for mote in SOLO_PARTICLES._rain() if mote.survives]
    orbs = [mote for mote in SOLO_PARTICLES._orbs() if mote.survives]
    assignments = SOLO_PARTICLES._assignments(rays)
    assert assignments["v63-rain-395"] == pytest.approx(4.517909435162464, abs=1e-9)
    assert assignments["v63-rain-522"] == pytest.approx(1.2865569914701058, abs=1e-9)
    assert len(SOLO_PARTICLES._assignments(orbs)) == 38
