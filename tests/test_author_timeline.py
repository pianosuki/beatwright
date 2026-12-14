"""Timeline authoring records compile flat image and baked-text drawables."""

from __future__ import annotations

import dataclasses

import pytest

from beatwright.author import Canvas, Image, Timeline, Transform, at_ms, srgb


def image(id: str = "i", *, order: int = 0) -> Image:
    return Image(
        id,
        (at_ms(0), at_ms(1000)),
        20,
        10,
        "sha256:" + "0" * 64,
        Transform((10, 10)),
        order=order,
    )


def test_timeline_admits_flat_images_in_list_order() -> None:
    timeline = Timeline(Canvas(960, 540), (image("a"), image("b")))
    assert (timeline.canvas.width, timeline.canvas.height) == (960, 540)
    assert [item.id for item in timeline.items] == ["a", "b"]


def test_timeline_rejects_the_scene_node_vocabulary() -> None:
    with pytest.raises(TypeError, match="Image or Text"):
        Timeline(Canvas(960, 540), (image(), object()))  # type: ignore[arg-type]


def test_timeline_rejects_duplicate_ids() -> None:
    with pytest.raises(ValueError, match="unique"):
        Timeline(Canvas(960, 540), (image("a"), image("a")))


def test_timeline_rejects_local_times_and_declared_order() -> None:
    from beatwright.author import lms

    local = Image(
        "a",
        (lms(0), lms(1000)),
        20,
        10,
        "sha256:" + "0" * 64,
        Transform((10, 10)),
    )
    with pytest.raises(TypeError, match="at_ms"):
        Timeline(Canvas(960, 540), (local,))
    timeline = Timeline(Canvas(960, 540), (image("a", order=3), image("b")))
    assert [item.id for item in timeline.items] == ["a", "b"]


def test_timeline_rejects_reference_text_and_curved_ink() -> None:
    from beatwright.author import Text, curve, step

    curved = Text(
        "w",
        (at_ms(0), at_ms(100)),
        text="word",
        ink=curve(srgb("#ffffff"), (step(at_ms(50), srgb("#000000")),)),
    )
    with pytest.raises(ValueError, match="static color"):
        Timeline(Canvas(960, 540), (curved,))


def test_timeline_is_frozen() -> None:
    timeline = Timeline(Canvas(960, 540), (image(),))
    with pytest.raises(dataclasses.FrozenInstanceError):
        timeline.canvas = Canvas(320, 180)  # type: ignore[misc]
