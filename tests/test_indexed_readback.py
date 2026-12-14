"""Check indexed seeks against independent osu! storyboard readback."""

from __future__ import annotations

from collections.abc import Iterable
from copy import deepcopy

from beatwright.targets.osu import timeline_compare
from beatwright.targets.osu.readback import _active_texture, _Command, _Sprite, _track

_DEFAULTS: dict[str, tuple[float, ...]] = {
    "F": (1,),
    "M": (320, 240),
    "MX": (320,),
    "MY": (240,),
    "S": (1,),
    "V": (1, 1),
    "R": (0,),
    "C": (255, 255, 255),
}


def _animation() -> _Sprite:
    return _Sprite(
        layer="Foreground",
        path="beam.png",
        x=320,
        y=240,
        paths=("beam0.png", "beam1.png", "beam2.png"),
        frame_delay=7,
        commands=[
            ("MX", 30, 46, [40, 80], "4"),
            ("F", 5, 5, [0, 0], "0"),
            ("M", 20, 30, [20, 30, 40, 50], "12"),
            ("MX", 35, 60, [100, 150], "0"),
            ("MY", 25, 70, [60, 65], "0"),
            ("V", 20, 30, [1, 2, 3, 4], "13"),
            ("S", 20, 30, [1, 3], "17"),
            ("R", 20, 30, [0, 2], "0"),
            ("R", 31, 36, [2, 3], "0"),
            ("R", 38, 42, [3, 4], "0"),
            ("R", 27, 29, [4, 5], "0"),
            ("R", 45, 48, [5, 6], "0"),
            ("C", 20, 30, [0, 16, 32, 64, 80, 96], "4"),
            ("MX", 35, 35, [90, 91], "0"),
            ("MX", 35, 60, [100, 150], "0"),
            ("MY", 7, 7, [70, 75], "0"),
            ("F", 10, 20, [0.5, 1], "0"),
            ("F", 22, 22, [1, 0], "0"),
            ("F", 25, 25, [0, 0.75], "0"),
        ],
    )


def _assert_index_parity(sprites: tuple[_Sprite, ...], times: Iterable[int]) -> None:
    originals = deepcopy(sprites)
    indices = [timeline_compare._CommandIndex(sprite) for sprite in sprites]
    assert sprites == originals
    for time_ms in times:
        for index, original in zip(indices, originals, strict=True):
            result = index.at(time_ms)
            assert _active_texture(result, time_ms) == _active_texture(original, time_ms), time_ms
            for code, default in _DEFAULTS.items():
                assert _track(result, code, time_ms, default) == _track(
                    original, code, time_ms, default
                ), (code, time_ms)
        assert sprites == originals


def test_readback_order_easing_and_visibility() -> None:
    sprite = _animation()
    assert _track(sprite, "MY", 6, (240,)) == (60,)
    assert _track(sprite, "MY", 7, (240,)) == (75,)
    assert _track(sprite, "MY", 26, (240,)) == (75,)
    assert _track(sprite, "MX", 34, (320,)) == (57.5,)
    assert _track(sprite, "MX", 35, (320,)) == (100,)
    assert _track(sprite, "M", 25, (320, 240)) == (20.625, 30.625)
    assert _active_texture(sprite, 5) is None
    assert _active_texture(sprite, 11) == ("beam0.png", 0.55)
    assert _active_texture(sprite, 12) == ("beam1.png", 0.6)
    assert _active_texture(sprite, 19) == ("beam2.png", 0.95)
    assert _active_texture(sprite, 22) is None
    assert _active_texture(sprite, 70) == ("beam2.png", 0.75)
    assert _active_texture(sprite, 71) is None


def test_indexed_duplicate_declarations_match_readback() -> None:
    sprite, duplicate = _animation(), _animation()
    duplicate["commands"].append(("F", 25, 25, [0, 0.25], "0"))
    _assert_index_parity((sprite, duplicate), [70, 4, *range(71, 2, -1), 10, 70])


def test_indexed_empty_and_point_sprites_match_readback() -> None:
    empty = _Sprite(layer="Foreground", path="dot.png", x=320, y=240, commands=[])
    point = deepcopy(empty)
    point["commands"].append(("F", 10, 10, [0.25, 0.5], "0"))
    _assert_index_parity((empty, point), (11, 9, 10, -1, 10))


def test_indexed_long_track_matches_readback_during_out_of_order_seeks() -> None:
    starts = range(0, 2570, 10)
    commands: list[_Command] = [("R", start, start + 3, [start, -start], "13") for start in starts]
    sprite = _Sprite(layer="Foreground", path="beam.png", x=320, y=240, commands=commands)
    times = (start + offset for start in reversed(starts) for offset in (4, -1, 0, 1, 3))
    _assert_index_parity((sprite,), times)
