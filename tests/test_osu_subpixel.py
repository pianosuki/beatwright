"""Independent analytic checks for continuous storyboard rasterization."""

from __future__ import annotations

import math

from PIL import Image
from pytest import MonkeyPatch

from beatwright.targets.osu.raster import composite_sprite


def draw(
    texture: Image.Image,
    center: tuple[float, float] | tuple[int, float] | tuple[int, int],
    scale: tuple[float, int] | tuple[int, int] = (1, 1),
    angle: float = 0,
    color: tuple[int, int, int] = (255, 255, 255),
    opacity: float = 1,
) -> Image.Image:
    frame = Image.new("RGBA", (32, 32))
    composite_sprite(frame, texture, center, scale, angle, color, opacity)
    return frame


def test_fractional_quad_area_and_enlarged_solid() -> None:
    texture = Image.new("RGBA", (1, 1), "white")
    frame = draw(texture, (10.75, 20.5))
    assert frame.getpixel((10, 20)) == (255, 255, 255, 191)
    assert frame.getpixel((11, 20)) == (255, 255, 255, 64)
    assert draw(texture, (12, 12), (4, 4)).getpixel((10, 10)) == (255, 255, 255, 255)


def test_integer_identity_reflections_and_rotation() -> None:
    texture = Image.new("RGBA", (2, 2))
    colors = [(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255), (255, 255, 0, 255)]
    texture.putdata(colors)
    for scale, angle, expected in [
        ((1, 1), 0, colors),
        ((-1, 1), 0, [colors[1], colors[0], colors[3], colors[2]]),
        ((1, -1), 0, [colors[2], colors[3], colors[0], colors[1]]),
        ((1, 1), math.pi / 2, [colors[2], colors[0], colors[3], colors[1]]),
    ]:
        frame = draw(texture, (10, 10), scale, angle)
        assert [frame.getpixel((x, y)) for y in (9, 10) for x in (9, 10)] == expected


def test_transparent_color_and_opacity_are_premultiplied() -> None:
    texture = Image.new("RGBA", (2, 1))
    texture.putdata([(255, 0, 0, 0), (0, 0, 255, 255)])
    frame = draw(texture, (10.5, 10.5), opacity=0.5)
    red, green, blue, alpha = frame.getpixel((10, 10))
    assert (red, green) == (0, 0)
    assert blue == 255
    assert abs(alpha - 64) <= 1


def test_zero_scale_and_minified_stripes() -> None:
    texture = Image.new("RGBA", (16, 1))
    texture.putdata([(255, 255, 255, 255) if x % 2 else (0, 0, 0, 255) for x in range(16)])
    assert draw(texture, (10, 10), (0, 1)).getbbox() is None
    frame = draw(texture, (10, 10.5), (0.125, 1))
    assert all(abs(frame.getpixel((x, 10))[0] - 128) <= 6 for x in (9, 10))


def test_frame_work_prepares_a_texture_once_and_checks_before_allocation(
    monkeypatch: MonkeyPatch,
) -> None:
    import pytest

    from beatwright.targets.osu.raster import RasterWorkLedger

    texture = Image.new("RGBA", (3, 2), "white")
    frame = Image.new("RGBA", (32, 32))
    measured = RasterWorkLedger()
    composite_sprite(frame, texture, (10, 10), (1, 1), 0, (255, 255, 255), 1, ledger=measured)
    cost = measured.used
    assert cost > 0
    twice = RasterWorkLedger(limit=cost * 2)
    for _ in range(2):
        composite_sprite(frame, texture, (10, 10), (1, 1), 0, (255, 255, 255), 1, ledger=twice)
    # The second draw samples the planes the first one prepared.
    assert cost < twice.used < cost * 2
    short = RasterWorkLedger(limit=cost - 1)
    monkeypatch.setattr(Image.Image, "split", lambda _: pytest.fail("allocated before work check"))
    with pytest.raises(ValueError, match="work budget"):
        composite_sprite(frame, texture, (10, 10), (1, 1), 0, (255, 255, 255), 1, ledger=short)
    assert short.used == 0


def test_frame_work_follows_the_drawn_area_not_the_texture() -> None:
    from beatwright.targets.osu.raster import RasterWorkLedger

    texture = Image.new("RGBA", (256, 256), "white")
    frame = Image.new("RGBA", (960, 540), (12, 21, 32, 255))
    whole = RasterWorkLedger()
    composite_sprite(frame, texture, (480, 270), (1, 1), 0, (255, 255, 255), 1, ledger=whole)
    cropped = RasterWorkLedger()
    composite_sprite(frame, texture, (0, 270), (1, 1), 0, (255, 255, 255), 1, ledger=cropped)
    small = RasterWorkLedger()
    composite_sprite(frame, texture, (480, 270), (0.05, 0.05), 0, (255, 255, 255), 1, ledger=small)
    assert small.used < cropped.used < whole.used


def test_a_frame_of_many_small_sprites_from_one_texture_fits_the_budget() -> None:
    from beatwright.targets.osu.raster import RasterWorkLedger

    frame = Image.new("RGBA", (960, 540), (12, 21, 32, 255))
    texture = Image.new("RGBA", (512, 512), (175, 63, 229, 255))
    ledger = RasterWorkLedger()
    for index in range(635):
        composite_sprite(
            frame,
            texture,
            (index % 960, (index * 7) % 540),
            (0.05, 0.05),
            index * 0.1,
            (255, 255, 255),
            1,
            ledger=ledger,
        )
    assert ledger.used <= ledger.limit


def test_offstage_rotated_quad_does_not_charge_aabb_overlap() -> None:
    from beatwright.targets.osu.raster import RasterWorkLedger

    ledger = RasterWorkLedger(limit=0)
    frame = Image.new("RGBA", (32, 32))
    texture = Image.new("RGBA", (20, 1), "white")
    composite_sprite(
        frame, texture, (-1, -1), (1, 1), -math.pi / 4, (255, 255, 255), 1, ledger=ledger
    )
    assert ledger.used == 0
    assert frame.getbbox() is None


def test_nonfinite_transform_fails_before_sampling() -> None:
    import pytest

    frame = Image.new("RGBA", (32, 32))
    texture = Image.new("RGBA", (1, 1), "white")
    with pytest.raises(ValueError, match="numeric bounds"):
        composite_sprite(frame, texture, (10, 10), (1, 1), math.inf, (255, 255, 255), 1)


def test_many_full_stage_solid_layers_fit_budget_and_blend() -> None:
    from beatwright.targets.osu.raster import RasterWorkLedger

    frame = Image.new("RGBA", (960, 540), (12, 21, 32, 255))
    source = Image.new("RGBA", (1, 1), (175, 63, 229, 81))
    ledger = RasterWorkLedger()
    for _ in range(12):
        composite_sprite(
            frame, source, (480, 270), (960, 540), 0, (255, 128, 255), 0.5, ledger=ledger
        )
    expected = Image.new("RGBA", (1, 1), (12, 21, 32, 255))
    for _ in range(12):
        expected.alpha_composite(Image.new("RGBA", (1, 1), (175, 32, 229, 41)))
    assert frame.getpixel((100, 100)) == expected.getpixel((0, 0))
    assert ledger.used <= ledger.limit


def test_solid_and_uniform_texture_paths_agree_at_low_alpha() -> None:
    color = (123, 207, 31, 3)
    solid = draw(Image.new("RGBA", (1, 1), color), (10.25, 10.5), (4, 2), opacity=0.5)
    uniform = draw(Image.new("RGBA", (2, 2), color), (10.25, 10.5), (2, 1), opacity=0.5)
    assert solid.tobytes() == uniform.tobytes()
