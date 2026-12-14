"""Build the full-song Timeline for The Empress.

The Python scene draws from the map clock, the reviewed lyric score and the
regenerated textures.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any, cast

from scenes import score
from scenes.character import Character
from scenes.clock import anchors
from scenes.core import AmbientSpokes, CoreLights, EyeBreath, WorldApple
from scenes.currents import (
    EdgeTravel,
    FinalSeam,
    FractureField,
    FrameFault,
    SoloEntry,
    SoloTides,
    TwinCurrents,
)
from scenes.effects import (
    ChainPassage,
    Texture,
    texture,
)
from scenes.ending import Ending, ReverseTransitions
from scenes.energy import ChargeRelease, LeadFlow
from scenes.lyrics import lyric_elements
from scenes.panels import CastlePanels
from scenes.particles import ChoirParticles, LeadParticles, PurpleFire, RearAmbience
from scenes.pulses import Auras, PortraitPulses
from scenes.solo import AppleStack, BulletField, DevilWings, PentagramStack, Solo
from scenes.solo_particles import SoloParticles

from beatwright.author import (
    BuildContext,
    Curve,
    Ease,
    Fidelity,
    Image,
    Scene,
    Text,
    Timeline,
    Transform,
    Tween,
    at_ms,
    curve,
    step,
    tween,
)

SONG_END_MS = 275532
HERO = Fidelity(0.40, 0.002, motion_budget="per_track")
PARTICLE = Fidelity(2.0, 0.005, motion_budget="per_track")


PORTRAIT_TEXTURES = (
    "flandre",
    "wing_l",
    "wing_r",
    "flandre-occlusion",
    "wing_l-occlusion",
    "wing_r-occlusion",
    "body-light-crimson",
    "body-light-purple",
    "body-light-orange",
)
PULSE_TEXTURES = (
    "flandre-flash",
    "wing_l-flash",
    "wing_r-flash",
    "aura-flandre",
    "aura-wing_l",
    "aura-wing_r",
)
CORE_TEXTURES = (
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
SPARK_FAMILIES = ("crimson", "purple", "gold", "orange", "red", "ember", "scarlet")


def _textures(
    ctx: BuildContext, sizes: dict[str, Any], names: tuple[str, ...]
) -> dict[str, Texture]:
    """Resolve a named group of prepared textures."""
    return {name: texture(ctx, sizes, name) for name in names}


def _json(ctx: BuildContext, name: str) -> Any:  # noqa: ANN401
    """Read one prepared JSON table at its declared shape."""
    return ctx.data(name)


def build(ctx: BuildContext) -> Scene:
    """Use the compiled timeline to deliver the storyboard."""
    return Scene("empress", ctx.canvas, ())


def build_timeline(ctx: BuildContext) -> Timeline:
    """Assemble the complete storyboard as one flat native timeline."""
    sizes: dict[str, Any] = _json(ctx, "data/texture_sizes.json")
    solo = Solo.load(_json(ctx, "data/solo.json"))
    character = Character.load(_json(ctx, "data/character.json"))
    panels = CastlePanels.load(_json(ctx, "data/panels.json"), character)
    geometry: dict[str, Any] = _json(ctx, "data/solo_geometry.json")
    overrides = anchors(_json(ctx, "data/map-anchors.json"))

    def tex(name: str) -> Texture:
        return texture(ctx, sizes, name)

    resolved = {name: texture(ctx, sizes, name) for name in sizes}
    compensation = {item.ref: item.compensation for item in resolved.values()}
    elements: list[Image | Text] = []
    matte = tex("black")
    elements.append(
        Image(
            "background-matte",
            (at_ms(0), at_ms(275537)),
            matte.width,
            matte.height,
            matte.ref,
            transform=Transform(position=(480.0, 270.0), scale=(854.0, 480.0)),
            order=-200,
        )
    )
    elements.extend(character.backdrop(tex("backdrop"), tex("vignette")))
    elements.extend(character.portrait(_textures(ctx, sizes, PORTRAIT_TEXTURES)))
    pulses = _textures(ctx, sizes, PULSE_TEXTURES)
    elements.extend(Auras(character).elements(pulses))
    elements.extend(PortraitPulses(character).elements(pulses))
    core = _textures(ctx, sizes, CORE_TEXTURES)
    elements.extend(CoreLights(character).elements(core))
    elements.extend(WorldApple(character).elements(core))
    elements.extend(EyeBreath(character).elements(core))
    elements.extend(AmbientSpokes(character).elements(core))
    energy: dict[str, Texture] = {}
    for family in ("crimson", "purple", "orange", "gold"):
        for shape in ("broken", "ring", "glow"):
            name = f"energy-{family}-{shape}"
            energy[name] = tex(name)
        ray = f"ray-{family}"
        energy[ray] = tex(ray)
    elements.extend(ChargeRelease(character).elements(energy))
    elements.extend(LeadFlow(character).elements(energy))
    elements.extend(_opening_dim(tex))
    for passage in score.CHAINS.passages:
        elements.extend(
            ChainPassage(passage).elements(tex("chain-link-red"), tex("chain-link-purple"))
        )
    elements.extend(FractureField().elements(tex("black"), tex("energy-purple-glow")))
    elements.extend(panels.elements(lambda index, suffix: tex(f"panel-{index:02d}{suffix}")))
    elements.extend(TwinCurrents().elements(tex("ribbon-purple"), tex("ribbon-orange")))
    elements.extend(FinalSeam().elements(tex("ribbon-purple")))
    elements.extend(SoloEntry().elements(tex("backdrop-flash")))
    elements.extend(SoloTides(character).elements(lambda band: tex(f"tide-{band}")))
    elements.extend(EdgeTravel().elements(tex("pulse-purple"), tex("pulse-orange")))
    elements.extend(FrameFault().elements(tex("ribbon-purple"), tex("ribbon-orange")))
    elements.extend(PentagramStack(solo, tex("pentagram-ring")).elements())
    elements.extend(
        AppleStack(solo, tex("apple-aura"), tex("apple-outline"), tex("apple-fill")).elements()
    )
    bullets = {0: tex("spark-solo-rim")}
    bullets.update(
        {index: tex(f"rim-{name}") for index, name in enumerate(solo.color_names) if index != 0}
    )
    elements.extend(BulletField(solo, float(geometry["apple_extent"]), bullets).elements())
    elements.extend(DevilWings(solo, tex("rim-white")).elements())
    sparks = {f"spark-{family}": tex(f"spark-{family}") for family in SPARK_FAMILIES}
    elements.extend(ChoirParticles(character).elements(sparks))
    elements.extend(LeadParticles(character).elements(sparks))
    elements.extend(RearAmbience(character).elements(sparks))
    elements.extend(
        PurpleFire(character).elements(
            {f"flame-purple-{index}": tex(f"flame-purple-{index}") for index in range(6)}
        )
    )
    elements.extend(ReverseTransitions(character).elements(tex("black")))
    elements.extend(
        Ending(character).elements(
            {"ending-context": tex("in_the_darkness"), "ending-expression": tex("eyes_and_mouth")}
        )
    )
    solo_textures = {
        f"ray-{family}": tex(f"ray-{family}")
        for family in ("red", "orange", "yellow", "green", "purple", "pink")
    }
    solo_textures["spark-solo-rim"] = tex("spark-solo-rim")
    elements.extend(SoloParticles(character).elements(solo_textures))
    elements.extend(lyric_elements(ctx, overrides, tex))
    return Timeline(
        ctx.canvas,
        tuple(_compensated(element, compensation) for element in elements),
        fidelity=HERO,
    )


def _compensated(element: Image | Text, compensation: dict[str, float]) -> Image | Text:
    """Draw a downscaled texture at its design size through the scale track."""
    if type(element) is not Image:
        return element
    factor = compensation.get(element.asset, 1.0)
    if factor == 1.0:
        return element
    scale = element.transform.scale
    scaled: tuple[float, float] | Curve
    if type(scale) is Curve:
        segments = tuple(
            tween(
                segment.start,
                segment.end,
                _scaled(segment.from_value, factor),
                _scaled(segment.to_value, factor),
                segment.ease,
            )
            if isinstance(segment, Tween)
            else step(segment.at, _scaled(segment.value, factor))
            for segment in scale.segments
        )
        scaled = curve(_scaled(scale.default, factor), segments)
    else:
        scaled = _scaled(scale, factor)
    return replace(element, transform=replace(element.transform, scale=scaled))


def _scaled(value: object, factor: float) -> tuple[float, float]:
    pair = cast(tuple[float, float], value)
    return (pair[0] * factor, pair[1] * factor)


def _opening_dim(tex: Callable[[str], Texture]) -> list[Image]:
    item = tex("black")
    return [
        Image(
            "opening-dim",
            (at_ms(24865), at_ms(28421)),
            item.width,
            item.height,
            item.ref,
            transform=Transform(position=(480.0, 270.0), scale=(854.0, 480.0)),
            opacity=curve(
                0,
                (
                    tween(at_ms(24865), at_ms(28420), 0, 0.62, Ease.IN_OUT_SINE),
                    tween(at_ms(28420), at_ms(28421), 0.62, 0),
                ),
            ),
            order=-47,
        )
    ]
