"""Check strict storyboard readback against separate pixel area, symmetry and composition calculations."""

from __future__ import annotations

import math
from collections.abc import Callable
from functools import wraps
from pathlib import Path

import pytest
from PIL import Image, ImageChops
from pytest import MonkeyPatch

from beatwright.model import JsonObject
from beatwright.targets.osu.readback import load_delivery, render_loaded_frame

STAGE = (960, 540)
BACKGROUND = (12, 21, 32)
UNIT = 8 / 9
WHITE = (255, 255, 255)


def osu_position(x: float, y: float) -> tuple[float, float]:
    return (320 + (x - 480) * UNIT, y * UNIT)


def sprite(
    center: tuple[float, float] | tuple[int, float] | tuple[int, int],
    scale: tuple[float, float] | tuple[float, int] | tuple[int, int] = (1, 1),
    angle: float = 0,
    tint: tuple[int, int, int] = WHITE,
    opacity: float = 1,
    path: str = "ink",
) -> JsonObject:
    x, y = osu_position(*center)
    commands = []
    for name, values in (
        ("V", [axis * UNIT for axis in scale]),
        ("R", [angle]),
        ("C", list(tint)),
        ("F", [opacity]),
    ):
        commands.append((name, 0, 100, values * 2, "0"))
    return {"path": path, "x": x, "y": y, "commands": commands}


def render(
    texture: Image.Image,
    center: tuple[float, float] | tuple[int, float] | tuple[int, int],
    **kwargs: object,
) -> Image.Image:
    return render_loaded_frame([sprite(center, **kwargs)], {"ink": texture}, 0)


def blend(
    rgb: tuple[int, int, int], alpha: float, background: tuple[int, int, int] = BACKGROUND
) -> tuple[int, int, int]:
    return tuple(
        round(channel * alpha + base * (1 - alpha))
        for channel, base in zip(rgb, background, strict=True)
    )


def assert_pixel(
    image: Image.Image, xy: tuple[int, int], rgb: tuple[int, int, int], tolerance: int = 1
) -> None:
    assert image.getpixel(xy) == pytest.approx((*rgb, 255), abs=tolerance), xy


def changed_box(frame: Image.Image) -> tuple[int, ...] | None:
    return ImageChops.difference(
        frame.convert("RGB"), Image.new("RGB", STAGE, BACKGROUND)
    ).getbbox()


def test_signed_anisotropic_quarter_turn_places_six_distinct_centers() -> None:
    # The top source row becomes the right output column, in reverse vertical order.
    colors = [(240, 0, 0), (0, 230, 0), (0, 0, 220), (0, 210, 210), (200, 0, 200), (190, 190, 0)]
    pattern = Image.new("RGBA", (3, 2))
    pattern.putdata([(*color, 255) for color in colors])
    frame = render(pattern, (100, 100.5), scale=(-3, 1), angle=math.pi / 2)
    for y, (left, right) in zip((97, 100, 103), ((5, 2), (4, 1), (3, 0)), strict=True):
        assert_pixel(frame, (99, y), colors[left])
        assert_pixel(frame, (100, y), colors[right])
    assert changed_box(frame) == (99, 96, 101, 105)


@pytest.mark.parametrize("radius,center", [(1, (32.5, 40.5)), (0.5, (32, 40))])
def test_white_diamond_has_analytic_triangle_coverage(
    radius: float, center: tuple[float, float] | tuple[int, int]
) -> None:
    width = radius * math.sqrt(2)
    frame = render(
        Image.new("RGBA", (1, 1), "white"), center, scale=(width, width), angle=math.pi / 4
    )
    if radius == 1:
        # The diamond covers the central square and four 1 by 1/2 triangles.
        assert_pixel(frame, (32, 40), WHITE)
        for adjacent in [(31, 40), (33, 40), (32, 39), (32, 41)]:
            assert_pixel(frame, adjacent, blend(WHITE, 0.25))
        assert changed_box(frame) == (31, 39, 34, 42)
    else:
        # Each quadrant receives one triangle with legs of length 1/2.
        for x in (31, 32):
            for y in (39, 40):
                assert_pixel(frame, (x, y), blend(WHITE, 0.125))
        assert changed_box(frame) == (31, 39, 33, 41)


@pytest.mark.parametrize("width", [0, -0.0, 1e-5, -1e-5])
def test_collapsing_opaque_rotated_strip_disappears_at_pixel_precision(width: float) -> None:
    frame = render(Image.new("RGBA", (1, 1), "white"), (476.5, 255.5), scale=(width, 40), angle=0.3)
    assert changed_box(frame) is None


def test_filtered_transparent_rgb_is_unobservable_through_tint_fade_and_layering() -> None:
    backdrop = Image.new("RGBA", (1, 1), (80, 40, 20, 255))
    sprites = [
        sprite((125.5, 54.5), (10, 4), path="base"),
        sprite((125.5, 54.5), (4, 3), tint=(255, 240, 128), opacity=0.5),
    ]
    frames = []
    for hidden in [(255, 0, 0), (0, 255, 255)]:
        stripe = Image.new("RGBA", (2, 1))
        stripe.putdata([(*hidden, 0), (0, 0, 255, 255)])
        frames.append(render_loaded_frame(sprites, {"base": backdrop, "ink": stripe}, 0))
    assert frames[0].tobytes() == frames[1].tobytes()
    assert_pixel(frames[0], (125, 54), blend((0, 0, 128), 0.25, (80, 40, 20)))


@pytest.mark.parametrize(
    "center,delta",
    [
        ((-0.25, 53.125), (32, 0)),
        ((959.75, 53.125), (-32, 0)),
        ((300.75, -0.375), (0, 32)),
        ((300.75, 539.625), (0, -32)),
    ],
)
def test_stage_clipping_matches_translation_of_whole_rotated_sprite(
    center: tuple[float, float], delta: tuple[int, ...]
) -> None:
    pattern = Image.new("RGBA", (3, 2))
    pattern.putdata(
        [
            (255, 0, 0, 0),
            (10, 250, 20, 200),
            (200, 10, 30, 255),
            (10, 20, 190, 120),
            (30, 55, 85, 80),
            (255, 255, 0, 255),
        ]
    )
    dx, dy = delta
    transform = {"scale": (-3.5, 2.75), "angle": -0.61}
    clipped = render(pattern, center, **transform)
    whole = render(pattern, (center[0] + dx, center[1] + dy), **transform)
    box = (
        max(0, int(center[0]) - 10),
        max(0, int(center[1]) - 10),
        min(960, int(center[0]) + 11),
        min(540, int(center[1]) + 11),
    )
    ref = whole.crop((box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy))
    assert changed_box(clipped) is not None
    diff = ImageChops.difference(clipped.crop(box), ref)
    assert all(high <= 1 for _, high in diff.getextrema())


def test_corner_of_oversized_quad_only_draws_two_partially_covered_pixels(
    monkeypatch: MonkeyPatch,
) -> None:
    texture = Image.new("RGBA", (1, 1), "white")

    def bounded(method: Callable[..., Image.Image]) -> Callable[..., Image.Image]:
        @wraps(method)
        def checked(
            first: str, size: tuple[int, int], *args: object, **kwargs: object
        ) -> Image.Image:
            assert size[0] <= STAGE[0] and size[1] <= STAGE[1], size
            return method(first, size, *args, **kwargs)

        return checked

    for owner, name in [(Image, "new"), (Image.Image, "resize"), (Image.Image, "transform")]:
        monkeypatch.setattr(owner, name, bounded(getattr(owner, name)))
    frame = render(texture, (958.75 + 6000, 539.5 + 6000), scale=(12000, 12000))
    assert changed_box(frame) == (958, 539, 960, 540)
    assert_pixel(frame, (958, 539), blend(WHITE, 0.125))
    assert_pixel(frame, (959, 539), blend(WHITE, 0.5))
    assert changed_box(render(texture, (-6010, -6010), scale=(12000, 12000))) is None


@pytest.mark.parametrize("sign", [1, -1])
def test_unrepresentable_inverse_has_a_targeted_error(sign: int) -> None:
    with pytest.raises(ValueError, match=r"(?i)(finite|inverse|represent|precision)"):
        render(Image.new("RGBA", (1, 1), "white"), (150.5, 120.5), scale=(sign * 1e-320, 40))


@pytest.mark.parametrize("phase", [0, 1 / 16, 1 / 8, 5 / 16])
def test_minifying_alternating_columns_keeps_independent_enlarged_row_colors(phase: float) -> None:
    stripe = Image.new("RGBA", (192, 3))
    row_colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255)]
    stripe.putdata(
        [(*rgb, 255) if x % 2 else (0, 0, 0, 255) for rgb in row_colors for x in range(192)]
    )
    frame = render(stripe, (240 + phase, 150.5), scale=(1 / 8, 3))
    for y, rgb in zip((147, 150, 153), row_colors, strict=True):
        for x in range(231, 249):
            assert_pixel(frame, (x, y), tuple(round(channel / 2) for channel in rgb), tolerance=2)


def test_animation_selection_with_move_vector_rotation_tint_fade_and_background(
    tmp_path: Path,
) -> None:
    base = "a" * 64
    anim = "b" * 64
    assets = tmp_path / "sb"
    assets.mkdir()
    background = (80, 24, 60)
    Image.new("RGBA", (1, 1), (*background, 255)).save(assets / f"{base}.png")
    for i, rgb in enumerate([(240, 0, 0), (0, 240, 0)]):
        img = Image.new("RGBA", (2, 1))
        img.putdata([(*rgb, 255), (0, 0, 255, 255)])
        img.save(assets / f"{anim}{i}.png")
    x1, y1 = osu_position(440.5, 200)
    x2, y2 = osu_position(444.5, 200)
    (tmp_path / "main.osb").write_text(
        "\n".join(
            [
                "[Events]",
                f'Sprite,Foreground,Centre,"sb/{base}.png",{x1},{y1}',
                f" V,0,0,60,{24 * UNIT},{8 * UNIT}",
                f'Animation,Foreground,Centre,"sb/{anim}.png",0,0,2,10,LoopOnce',
                f" M,0,20,40,{x1},{y1},{x2},{y2}",
                f" V,0,20,40,{-UNIT},{UNIT}",
                f" R,0,20,40,{math.pi / 2}",
                " C,0,20,40,128,128,255",
                " F,0,20,40,0.5",
            ]
        ),
        encoding="utf-8",
    )
    sprites, textures = load_delivery(tmp_path)
    for t, x, rgb in [(20, 440, (120, 0, 0)), (30, 442, (0, 120, 0)), (40, 444, (0, 120, 0))]:
        frame = render_loaded_frame(sprites, textures, t)
        assert_pixel(frame, (x, 200), blend(rgb, 0.5, background))
        assert_pixel(frame, (x, 199), blend((0, 0, 255), 0.5, background))
    for t in (19, 41):
        assert_pixel(render_loaded_frame(sprites, textures, t), (442, 200), background)


def test_nearly_horizontal_strip_has_partial_coverage_across_many_columns() -> None:
    angle = math.atan(1 / 32)
    # The vertical cross-section is 1/2 pixel wide. Its midpoint rises by
    # 1/32 pixel per column. Throughout each tested pixel the overlapping
    # height is linear, so its mean is exactly the height at the midpoint.
    frame = render(
        Image.new("RGBA", (1, 1), "white"),
        (100.5, 80.5),
        scale=(80, 0.5 * math.cos(angle)),
        angle=angle,
    )
    for x in range(94, 107):
        assert_pixel(frame, (x, 80), blend(WHITE, 0.5))
    for x in range(111, 124):
        crossing = 0.5 + (x - 100) / 32 + 0.25 - 1
        assert_pixel(frame, (x, 80), blend(WHITE, 0.5 - crossing))
        assert_pixel(frame, (x, 81), blend(WHITE, crossing))


def test_slightly_over_two_texels_per_pixel_cannot_generate_strong_stripe_beating() -> None:
    stripe = Image.new("RGBA", (768, 1))
    stripe.putdata([(255 * (x % 2),) * 3 + (255,) for x in range(stripe.width)])
    frame = render(stripe, (320.125, 50.5), scale=(32 / 65, 1))
    # Each interior pixel spans a complete black/white pair plus 1/32 texel.
    # Its exact average is in [255*32/65, 255*33/65], at every phase.
    low = math.floor(255 * 32 / 65)
    high = math.ceil(255 * 33 / 65)
    for x in range(140, 501):
        value = frame.getpixel((x, 50))[0]
        assert low <= value <= high, (x, value)


def test_bilinear_low_alpha_pattern_matches_encoded_source_over_at_varying_weights() -> None:
    texture = Image.new("RGBA", (2, 2))
    pixels = [(48, 45, 219, 7), (245, 217, 82, 16), (17, 234, 28, 55), (60, 200, 229, 149)]
    texture.putdata(pixels)
    tint = (123, 210, 93)
    fade = 0.71
    frame = render(texture, (100.5, 90.5), scale=(4, 4), tint=tint, opacity=fade)
    for x in range(98, 103):
        for y in range(88, 93):
            h = (x - 98) / 4
            v = (y - 88) / 4
            weights = [(1 - h) * (1 - v), h * (1 - v), (1 - h) * v, h * v]
            opacity = [w * pixel[3] / 255 * fade for w, pixel in zip(weights, pixels, strict=True)]
            expected = [
                round(
                    base * (1 - sum(opacity))
                    + tint[channel]
                    / 255
                    * sum(a * pixel[channel] for a, pixel in zip(opacity, pixels, strict=True))
                )
                for channel, base in enumerate(BACKGROUND)
            ]
            assert_pixel(frame, (x, y), expected)
