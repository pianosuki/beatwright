"""Regenerate derived Empress textures from the supplied artwork.

The source artwork includes the backdrop, portrait, wings, eyes, vignette
and two chain links. The remaining textures are generated deterministically.
"""

from __future__ import annotations

import colorsys
import math
from collections.abc import Callable
from pathlib import Path
from typing import cast

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter

type Saver = Callable[[Image.Image, str], None]

COLORS = {
    "crimson": (246, 43, 70),
    "purple": (193, 109, 255),
    "orange": (255, 151, 55),
    "gold": (255, 208, 114),
}
EXTRA_SPARKS = {
    "red": (255, 36, 48),
    "ember": (243, 65, 62),
    "scarlet": (255, 83, 109),
    "yellow": (255, 226, 53),
    "green": (100, 242, 103),
}
PANEL_COLORS = {"purple": (199, 132, 255), "orange": (255, 173, 83)}
CHAIN_SIZE = (128, 269)
PANEL_ROWS = [
    [(0, 0), (390, 0), (890, 0), (1430, 0), (1920, 0)],
    [(0, 390), (490, 270), (1050, 360), (1500, 260), (1920, 380)],
    [(0, 655), (385, 715), (945, 555), (1550, 645), (1920, 530)],
    [(0, 900), (510, 830), (1040, 925), (1420, 815), (1920, 885)],
    [(0, 1080), (440, 1080), (980, 1080), (1510, 1080), (1920, 1080)],
]


def generate(artwork: Path, output: Path) -> dict[str, tuple[int, int]]:
    """Write every derived texture and return the produced dimensions."""
    output.mkdir(parents=True, exist_ok=True)
    sizes: dict[str, tuple[int, int]] = {}

    def save(image: Image.Image, name: str) -> None:
        image.save(output / name, optimize=True, compress_level=9)
        sizes[name] = image.size

    backdrop = Image.open(artwork / "backdrop.jpg").convert("RGBA")
    for name in ("vignette.png", "in_the_darkness.png", "eyes_and_mouth.png", "eyes.png"):
        source = artwork / name
        (output / name).write_bytes(source.read_bytes())
        with Image.open(source) as opened:
            sizes[name] = opened.size

    _flandre(artwork, save)
    _wings(artwork, save)
    _portrait_derivatives(output, save)
    _body_lights(output, save)
    _eye_halos(artwork, save)
    _energy(save)
    _extra_rays(save)
    _pink_ray(output, save)
    _sparks(save)
    _apple_layers(output, save)
    _auras(output, save)
    _pulses(save)
    _ribbons(save)
    _panels(backdrop, save)
    _tides(backdrop, save)
    _flames(save)
    _solo_rim(save)
    _rims(output, save)
    _apple_masks(output, save)
    _pentagram(save)
    _chains(artwork, save)
    _wings(artwork, save)
    save(Image.new("RGB", (1, 1), "black"), "black.png")
    flash = ImageEnhance.Brightness(backdrop.convert("RGB")).enhance(2.2)
    flash.save(output / "backdrop-flash.jpg", quality=92, subsampling=0)
    sizes["backdrop-flash.jpg"] = flash.size
    return sizes


def _flandre(artwork: Path, save: Saver) -> None:
    core = (970, 761)
    with Image.open(artwork / "flandre.png") as original:
        image = original.convert("RGBA")
    image.putalpha(image.getchannel("A").point(lambda a: 0 if a < 5 else a))
    pixels = image.load()
    assert pixels is not None
    for y in range(image.height):
        for x in range(image.width):
            red, green, blue, alpha = cast("tuple[int, int, int, int]", pixels[x, y])
            radius = math.hypot((x - core[0]) / 470, (y - core[1]) / 370)
            falloff = max(0, 1 - radius * radius) ** 3
            strength = 0.22 * max(0, min(red, green, blue) - 95) / 160 * falloff
            pixels[x, y] = (
                round(red * (1 - strength)),
                round(green * (1 - strength)),
                round(blue * (1 - strength)),
                alpha,
            )
    save(image, "flandre.png")


def _portrait_derivatives(output: Path, save: Saver) -> None:
    for name in ("flandre", "wing_l", "wing_r"):
        with Image.open(output / f"{name}.png") as opened:
            image = opened.convert("RGBA")
        silhouette = Image.new("RGBA", image.size)
        silhouette.putalpha(image.getchannel("A"))
        save(silhouette, f"{name}-occlusion.png")
        flash = ImageEnhance.Brightness(image).enhance(1.55)
        save(flash, f"{name}-flash.png")


def _body_lights(output: Path, save: Saver) -> None:
    with Image.open(output / "flandre.png") as image:
        alpha, luminance = image.getchannel("A"), image.convert("L")
    for family, reverse in (("crimson", False), ("purple", False), ("orange", True)):
        ramp = Image.new("L", (1920, 1))
        ramp.putdata([round(210 * (x / 1919 if reverse else 1 - x / 1919)) for x in range(1920)])
        mask = ImageChops.multiply(ImageChops.multiply(alpha, luminance), ramp.resize((1920, 1080)))
        light = Image.new("RGBA", alpha.size, (*COLORS[family], 0))
        light.putalpha(mask)
        save(light, f"body-light-{family}.png")


def _eye_halos(artwork: Path, save: Saver) -> None:
    with Image.open(artwork / "eyes.png") as image:
        eyes = image.convert("RGBA")
    for index, box in enumerate(((770, 280, 940, 415), (960, 260, 1110, 405))):
        crop = eyes.crop(box)
        padded = Image.new("RGBA", (crop.width + 100, crop.height + 100))
        padded.alpha_composite(crop, (50, 50))
        glow = Image.new("RGBA", padded.size, (255, 32, 65, 0))
        glow.putalpha(padded.getchannel("A").filter(ImageFilter.GaussianBlur(12)))
        save(glow, f"eye-halo-{index}.png")


def _energy(save: Saver) -> None:
    for family, color in COLORS.items():
        for shape in ("glow", "apple", "ring", "broken"):
            image = Image.new("RGBA", (1024, 1024))
            draw = ImageDraw.Draw(image)
            if shape == "glow":
                for radius in range(496, 0, -1):
                    draw.ellipse(
                        (512 - radius, 512 - radius, 512 + radius, 512 + radius),
                        fill=(*color, round(200 * (1 - radius / 496) ** 2)),
                    )
            elif shape == "apple":
                points = _apple_points()
                draw.line(points, fill=(*color, 235), width=6, joint="curve")
                draw.line(
                    [(512, 300), (507, 229), (470, 191)], fill=(*color, 230), width=7, joint="curve"
                )
                draw.line([(509, 228), (488, 211), (470, 209)], fill=(*color, 130), width=3)
            else:
                arcs = (
                    [(0, 360)] if shape == "ring" else [(8, 82), (113, 190), (220, 281), (312, 346)]
                )
                for start, stop in arcs:
                    draw.arc((138, 138, 886, 886), start, stop, fill=(*color, 235), width=5)
            glow = image.filter(ImageFilter.GaussianBlur(6))
            glow.alpha_composite(image)
            save(glow.resize((512, 512), Image.Resampling.LANCZOS), f"energy-{family}-{shape}.png")
        image = Image.new("RGBA", (512, 64))
        draw = ImageDraw.Draw(image)
        draw.polygon([(24, 32), (150, 20), (488, 32), (150, 44)], fill=(*color, 220))
        hot = tuple(round(c + (255 - c) * 0.82) for c in color)
        draw.polygon([(32, 32), (150, 28), (480, 32), (150, 36)], fill=(*hot, 255))
        halo = image.filter(ImageFilter.GaussianBlur(5))
        halo.alpha_composite(image)
        save(halo.resize((256, 32), Image.Resampling.LANCZOS), f"ray-{family}.png")


def _apple_points() -> list[tuple[float, float]]:
    points = []
    for index in range(721):
        theta = index * math.pi / 360
        radius = 292 * (1 - 0.12 * math.cos(2 * theta))
        points.append(
            (
                512 + radius * math.sin(theta),
                512
                - radius * math.cos(theta)
                + 46 * math.exp(-((math.sin(theta) / 0.23) ** 2)) * max(0, math.cos(theta)),
            )
        )
    return points


def _extra_rays(save: Saver) -> None:
    for family, color in {
        "red": (255, 36, 48),
        "yellow": (255, 226, 53),
        "green": (100, 242, 103),
    }.items():
        ray = Image.new("RGBA", (256, 32))
        draw = ImageDraw.Draw(ray)
        draw.polygon([(12, 16), (75, 10), (244, 16), (75, 22)], fill=(*color, 240))
        glow = ray.filter(ImageFilter.GaussianBlur(2))
        glow.alpha_composite(ray)
        save(glow, f"ray-{family}.png")


def _pink_ray(output: Path, save: Saver) -> None:
    with Image.open(output / "ray-purple.png") as opened:
        source = opened.convert("RGBA")
    image = Image.new("RGBA", source.size)
    pixels = []
    for red, green, blue, alpha in cast(
        "tuple[tuple[int, int, int, int], ...]", source.get_flattened_data()
    ):
        _, saturation, brightness = colorsys.rgb_to_hsv(red / 255, green / 255, blue / 255)
        out = colorsys.hsv_to_rgb(0.925, min(1.0, saturation * 0.88), brightness)
        pixels.append((*[round(channel * 255) for channel in out], alpha))
    image.putdata(pixels)
    save(image, "ray-pink.png")


def _opaque_core(dot: Image.Image) -> Image.Image:
    """Make the spark centre opaque while keeping the radial fade and clear edge.

    The source gradient peaks at about 0.9 alpha. An opaque centre keeps the
    spark visible as a solid dot at the authored opacity.
    """
    alpha = dot.getchannel("A")
    maximum = max(alpha.get_flattened_data())
    remapped = alpha.point(
        lambda value, m=maximum: round(255 * (value / m) ** 0.72) if value else 0
    )
    box = alpha.getbbox()
    if box is None:
        return dot
    radius = max(1, min(box[2] - box[0], box[3] - box[1]) / 2)
    centre_x, centre_y = dot.width / 2, dot.height / 2
    radial = Image.new("L", dot.size)
    pixels = radial.load()
    assert pixels is not None
    for y in range(dot.height):
        for x in range(dot.width):
            distance = math.hypot(x + 0.5 - centre_x, y + 0.5 - centre_y) / radius
            pixels[x, y] = round(255 * max(0.0, 1 - distance * distance) ** 1.35)
    dot.putalpha(ImageChops.lighter(remapped, radial))
    return dot


def _sparks(save: Saver) -> None:
    for family, color in COLORS.items():
        dot = Image.new("RGBA", (64, 64))
        draw = ImageDraw.Draw(dot)
        for radius in range(27, 0, -1):
            draw.ellipse(
                (32 - radius, 32 - radius, 32 + radius, 32 + radius),
                fill=(*color, round(240 * (1 - radius / 27) ** 1.4)),
            )
        save(_opaque_core(dot), f"spark-{family}.png")
    for family, color in EXTRA_SPARKS.items():
        dot = Image.new("RGBA", (64, 64))
        draw = ImageDraw.Draw(dot)
        for radius in range(27, 0, -1):
            draw.ellipse(
                (32 - radius, 32 - radius, 32 + radius, 32 + radius),
                fill=(*color, round(250 * (1 - radius / 27) ** 1.2)),
            )
        save(_opaque_core(dot), f"spark-{family}.png")


def _apple_layers(output: Path, save: Saver) -> None:
    template = Image.open(output / "energy-crimson-apple.png").convert("RGBA")
    colors = ((255, 20, 38), (255, 100, 112), (255, 186, 192), (255, 242, 244))
    for index, color in enumerate(colors):
        image = Image.new("RGBA", template.size, (*color, 0))
        image.putalpha(template.getchannel("A"))
        save(image, f"apple-layer-{index}.png")


def _auras(output: Path, save: Saver) -> None:
    for name in ("wing_l", "wing_r", "flandre"):
        original = Image.open(output / f"{name}.png").convert("RGBA")
        pad = 64
        mask = Image.new("L", (original.width + pad * 2, original.height + pad * 2))
        mask.paste(original.getchannel("A"), (pad, pad))
        edge = ImageChops.subtract(mask.filter(ImageFilter.MaxFilter(19)), mask)
        soft = edge.filter(ImageFilter.GaussianBlur(13))
        aura = Image.new("RGBA", mask.size, (203, 115, 255, 0))
        aura.putalpha(soft.point(lambda a: min(255, round(a * 2.6))))
        fine = Image.new("RGBA", mask.size, (255, 165, 203, 0))
        fine.putalpha(edge.filter(ImageFilter.GaussianBlur(3)).point(lambda a: round(a * 0.35)))
        aura.alpha_composite(fine)
        save(aura, f"aura-{name}.png")


def _pulses(save: Saver) -> None:
    for family, color in {"purple": (241, 224, 255), "orange": (255, 239, 213)}.items():
        image = Image.new("RGBA", (576, 128))
        draw = ImageDraw.Draw(image)
        for radius in range(100, 0, -1):
            u = radius / 100
            draw.ellipse(
                (288 - 246 * u, 64 - 20 * u, 288 + 246 * u, 64 + 20 * u),
                fill=(*color, round(245 * (1 - u) ** 0.65)),
            )
        bloom = image.filter(ImageFilter.GaussianBlur(7))
        bloom.alpha_composite(image.filter(ImageFilter.GaussianBlur(2)))
        save(bloom, f"pulse-{family}.png")


def _ribbons(save: Saver) -> None:
    for family, color in PANEL_COLORS.items():
        image = Image.new("RGBA", (2048, 512))
        draw = ImageDraw.Draw(image)
        for x in range(48, 2000):
            u = (x - 48) / 1952
            y = 256 + 6 * math.sin(u * math.tau)
            width = 24 + 12 * math.sin(math.pi * u)
            fade = min(1, (x - 48) / 168, (2000 - x) / 168)
            draw.line((x, y - width, x, y + width), fill=(*color, round(185 * fade)))
            draw.line((x, y - 6.4, x, y + 6.4), fill=(255, 243, 235, round(245 * fade)))
        image = image.resize((512, 128), Image.Resampling.LANCZOS)
        glow = image.filter(ImageFilter.GaussianBlur(7))
        glow.alpha_composite(image)
        padded = Image.new("RGBA", (576, 128))
        padded.alpha_composite(glow, (32, 0))
        save(padded, f"ribbon-{family}.png")


def panel_records() -> list[dict[str, object]]:
    """The sixteen panel boxes, depths and families the solo rig transforms."""
    records: list[dict[str, object]] = []
    for row in range(4):
        for col in range(4):
            index = row * 4 + col
            polygon = [
                PANEL_ROWS[row][col],
                PANEL_ROWS[row][col + 1],
                PANEL_ROWS[row + 1][col + 1],
                PANEL_ROWS[row + 1][col],
            ]
            mask = Image.new("L", (1920, 1080))
            ImageDraw.Draw(mask).polygon(polygon, fill=255)
            mask = mask.filter(ImageFilter.MaxFilter(3))
            bounds = mask.getbbox()
            assert bounds is not None
            box = (bounds[0] - 24, bounds[1] - 24, bounds[2] + 24, bounds[3] + 24)
            depth = 2 if index in {4, 11, 14} else 0 if index in {0, 1, 2, 3, 6} else 1
            records.append(
                {
                    "id": index,
                    "polygon": polygon,
                    "box": list(box),
                    "depth": depth,
                    "center": [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2],
                    "family": "purple" if (row + col) % 2 else "orange",
                }
            )
    return records


def _panels(backdrop: Image.Image, save: Saver) -> None:
    for row in range(4):
        for col in range(4):
            index = row * 4 + col
            polygon = [
                PANEL_ROWS[row][col],
                PANEL_ROWS[row][col + 1],
                PANEL_ROWS[row + 1][col + 1],
                PANEL_ROWS[row + 1][col],
            ]
            mask = Image.new("L", backdrop.size)
            ImageDraw.Draw(mask).polygon(polygon, fill=255)
            mask = mask.filter(ImageFilter.MaxFilter(3))
            bounds = mask.getbbox()
            assert bounds is not None
            box = (bounds[0] - 24, bounds[1] - 24, bounds[2] + 24, bounds[3] + 24)
            alpha = mask.crop(box)
            image = backdrop.crop(box)
            image.putalpha(alpha)
            save(image, f"panel-{index:02d}.png")
            underlay = Image.new("RGBA", image.size)
            underlay.putalpha(alpha)
            save(underlay, f"panel-{index:02d}-black.png")
            edge = ImageChops.subtract(
                alpha.filter(ImageFilter.MaxFilter(7)), alpha.filter(ImageFilter.MinFilter(5))
            )
            family = "purple" if (row + col) % 2 else "orange"
            glow = Image.new("RGBA", image.size, (*PANEL_COLORS[family], 0))
            glow.putalpha(edge.filter(ImageFilter.GaussianBlur(4)))
            hot = Image.new("RGBA", image.size, (255, 239, 230, 0))
            hot.putalpha(edge.point(lambda a: round(a * 0.72)))
            glow.alpha_composite(hot)
            save(glow, f"panel-{index:02d}-edge.png")


def _tides(backdrop: Image.Image, save: Saver) -> None:
    light = ImageEnhance.Brightness(backdrop).enhance(1.9)
    for band in range(8):
        mask = Image.new("L", backdrop.size)
        draw = ImageDraw.Draw(mask)
        center = 1030 - band * 145
        for y in range(max(0, center - 170), min(1080, center + 170)):
            strength = max(0, 1 - abs(y - center) / 170) ** 2
            draw.line((0, y, 1920, y), fill=round(230 * strength))
        image = light.copy()
        image.putalpha(mask)
        save(image, f"tide-{band}.png")


def _flames(save: Saver) -> None:
    for variant in range(6):
        width, height = 192, 384
        image = Image.new("RGBA", (width, height))
        draw = ImageDraw.Draw(image)
        for band, color in (
            (1, (124, 24, 221, 120)),
            (0.67, (178, 53, 255, 175)),
            (0.32, (231, 137, 255, 205)),
        ):
            left, right = [], []
            for step in range(141):
                u = step / 140
                y = 344 - u * 312
                center = (
                    96
                    + 28 * math.sin(u * 5.4 + variant) * u
                    + 19 * math.sin(u * 11 + variant * 0.8) * u * u
                )
                half = 56 * (1 - u) ** 0.72 * band * (0.70 + 0.30 * math.sin(u * 16 + variant))
                left.append((center - half, y))
                right.append((center + half, y))
            draw.polygon(left + right[::-1], fill=color)
        glow = image.filter(ImageFilter.GaussianBlur(8))
        glow.alpha_composite(image.filter(ImageFilter.GaussianBlur(1.2)))
        save(glow, f"flame-purple-{variant}.png")


def _solo_rim(save: Saver) -> None:
    rim = Image.new("RGBA", (128, 128))
    draw = ImageDraw.Draw(rim)
    for radius in range(32, 0, -1):
        draw.ellipse(
            (64 - radius, 64 - radius, 64 + radius, 64 + radius),
            fill=(
                255,
                40 + round(65 * (1 - radius / 32)),
                65 + round(55 * (1 - radius / 32)),
                round(220 * (1 - radius / 32) ** 1.1),
            ),
        )
    draw.ellipse((47, 47, 81, 81), outline=(255, 156, 181, 245), width=4)
    glow = rim.filter(ImageFilter.GaussianBlur(6))
    glow.alpha_composite(rim)
    save(glow, "spark-solo-rim.png")


def _rims(output: Path, save: Saver) -> None:
    template = Image.open(output / "spark-solo-rim.png").convert("RGBA")
    palette = {
        "dark-blue": (40, 70, 200),
        "green": (60, 220, 120),
        "light-blue": (90, 200, 255),
        "orange": (255, 151, 55),
        "pink": (255, 120, 180),
        "purple": (193, 109, 255),
        "white": (255, 255, 255),
        "yellow": (255, 226, 53),
    }
    for name, rgb in palette.items():
        hue, target_saturation, _ = colorsys.rgb_to_hsv(*(channel / 255 for channel in rgb))
        pixels = []
        for red, green, blue, alpha in cast(
            "tuple[tuple[int, int, int, int], ...]", template.get_flattened_data()
        ):
            _, saturation, value = colorsys.rgb_to_hsv(red / 255, green / 255, blue / 255)
            if target_saturation == 0:
                # Drop the template's saturation for a white rim. Hue 0 is red,
                # so retaining saturation would tint the rim red.
                saturation = 0.0
            pixels.append(
                (
                    *[
                        round(channel * 255)
                        for channel in colorsys.hsv_to_rgb(hue, saturation, value)
                    ],
                    alpha,
                )
            )
        image = Image.new("RGBA", template.size)
        image.putdata(pixels)
        save(image, f"rim-{name}.png")


def _apple_masks(output: Path, save: Saver) -> None:
    fill = Image.new("L", (1024, 1024))
    draw = ImageDraw.Draw(fill)
    draw.polygon(_apple_points(), fill=255)
    draw.line([(512, 300), (507, 229), (470, 191)], fill=255, width=9, joint="curve")
    outline = Image.new("L", fill.size)
    draw = ImageDraw.Draw(outline)
    draw.line(_apple_points(), fill=255, width=7, joint="curve")
    draw.line([(512, 300), (507, 229), (470, 191)], fill=255, width=7, joint="curve")
    for name, alpha in (
        ("fill", fill),
        ("outline", outline),
        ("aura", fill.filter(ImageFilter.GaussianBlur(28))),
    ):
        image = Image.new("RGBA", fill.size, (255, 255, 255, 255))
        image.putalpha(alpha)
        save(image.resize((512, 512), Image.Resampling.LANCZOS), f"apple-{name}.png")
    mask = Image.new("RGBA", (512, 512), (255, 255, 255, 0))
    with Image.open(output / "energy-crimson-apple.png") as apple:
        mask.putalpha(apple.getchannel("A"))
    save(mask, "apple-outline-mask.png")


def _pentagram(save: Saver) -> None:
    scale, size = 4, 512
    canvas = Image.new("RGBA", (size * scale, size * scale))
    draw = ImageDraw.Draw(canvas)
    center = size * scale / 2
    star_radius = 208 * scale
    rim_radius = 210 * scale
    points = [
        (
            center + star_radius * math.cos(-math.pi / 2 + index * math.tau / 5),
            center + star_radius * math.sin(-math.pi / 2 + index * math.tau / 5),
        )
        for index in range(5)
    ]
    draw.line(
        [points[index] for index in (0, 2, 4, 1, 3, 0)],
        fill=(255, 255, 255, 245),
        width=6 * scale,
        joint="curve",
    )
    draw.ellipse(
        (center - rim_radius, center - rim_radius, center + rim_radius, center + rim_radius),
        outline=(255, 255, 255, 245),
        width=5 * scale,
    )
    save(canvas.resize((size, size), Image.Resampling.LANCZOS), "pentagram-ring.png")


def _chains(artwork: Path, save: Saver) -> None:
    for source, target in (
        ("chain_link_red.png", "chain-link-red.png"),
        ("chain_link_purple.png", "chain-link-purple.png"),
    ):
        with Image.open(artwork / source) as opened:
            prepared = opened.convert("RGBA").resize(CHAIN_SIZE, Image.Resampling.LANCZOS)
        save(prepared, target)


def _wings(artwork: Path, save: Saver) -> None:
    for name, offset in (("wing_l.png", 0), ("wing_r.png", 960)):
        with Image.open(artwork / name) as opened:
            replacement = opened.convert("RGBA")
        if replacement.size != (960, 1080):
            raise ValueError(f"Unexpected owner wing dimensions: {name} {replacement.size}")
        canvas = Image.new("RGBA", (1920, 1080))
        canvas.alpha_composite(replacement, (offset, 0))
        save(canvas, name)
