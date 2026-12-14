"""Check sprite timing, affine geometry and captured bytes against independent references."""

from __future__ import annotations

import hashlib
import io
import math
from dataclasses import asdict
from fractions import Fraction
from io import BufferedReader
from pathlib import Path
from typing import IO, Self

import pytest
from PIL import Image as PILImage
from pytest import MonkeyPatch

from beatwright.author import (
    Canvas,
    Clip,
    Group,
    Rect,
    Scene,
    Transform,
    at_ms,
    curve,
    lms,
    ms,
    rad,
    step,
    tween,
)
from beatwright.model.curves import Angle, Vec2
from beatwright.model.ir.signals import Constant, Ref
from beatwright.render.images import capture_image, read_image


def test_group_clock_inside_repeated_clip_uses_original_origin() -> None:
    property_ = curve((0, 0), (tween(lms(0), lms(80), (0, 0), (80, 0)),))
    alpha = curve(0, (tween(lms(0), lms(80), 0, 1),))
    art = Rect("leaf / 筆", (lms(0), lms(99)), 2, 3, "#102030", opacity=alpha)
    group = Group("arm / 手", (lms(20), lms(60)), (art,), Transform(position=property_), 0.5)
    clip = Clip(ms(100), (group,))
    origins = (Fraction(1001, 2), Fraction(2001, 2))
    draw = Scene(
        "twice",
        Canvas(320, 180),
        tuple(clip.place(id=f"take{i}", at=at_ms(origin)) for i, origin in enumerate(origins)),
    ).lower()
    sample = draw.program.prepare()
    for index, (row, origin) in enumerate(zip(draw.rects, origins, strict=True)):
        assert row.source_path == (f"take{index}", "arm / 手", "leaf / 筆")
        assert row.exact_window == (origin + 20, origin + 60)
        values = sample.at(origin + 30, outputs=(row.map_ref, row.opacity_ref))
        assert values[row.map_ref.id].matrix.tx == 30
        assert values[row.opacity_ref.id].value == 0.1875
    assert draw.rects[0].local_space != draw.rects[1].local_space


def test_hidden_group_conflict_still_names_author_leaf() -> None:
    disagree = curve(0, (tween(lms(0), lms(20), 0, 1), step(lms(10), 0)))
    leaf = Rect("invisible", (lms(0), lms(30)), 1, 1, "#123456", opacity=disagree)
    group = Group("gate", (lms(50), lms(60)), (leaf,))
    clip = Clip(ms(100), (group,))
    with pytest.raises(ValueError, match=r"invisible.*opacity.*Overlapping"):
        Scene("hidden", Canvas(90, 90), (clip.place(id="instance", at=at_ms(0)),)).lower()


@pytest.mark.parametrize("field", ["pivot", "rotation", "shear"])
def test_signed_zero_new_component_survives_lowering(field: str) -> None:
    component = rad(-0.0) if field == "rotation" else (-0.0, 0.0)
    transform = Transform(**{field: component})
    rect = Rect("r", (at_ms(0), at_ms(2)), 1, 1, "#123456", transform)
    draw = Scene("bits", Canvas(2, 2), (rect,)).lower()
    assert draw.version == 3
    signals = {node.id: node.operation for node in draw.program.signals}
    components = signals[draw.rects[0].map_ref.id]
    operand = getattr(components, "angle" if field == "rotation" else field)
    assert type(operand) is Ref
    value = signals[operand.id]
    assert type(value) is Constant
    assert type(value.value) in (Angle, Vec2)
    first = value.value.radians if field == "rotation" else value.value.x
    assert math.copysign(1.0, first) == -1.0


def test_read_image_rejects_same_dimensions_wrong_canonical_bytes(tmp_path: Path) -> None:
    def png(color: tuple[int, ...]) -> bytes:
        out = io.BytesIO()
        PILImage.new("RGBA", (2, 3), color).save(out, format="PNG", compress_level=9)
        return out.getvalue()

    imported = tmp_path / "assets" / "imported"
    imported.mkdir(parents=True)
    original = png((0, 0, 255, 255))
    digest = hashlib.sha256(original).hexdigest()
    (imported / f"{digest}.png").write_bytes(original)
    desc = asdict(capture_image(tmp_path, f"sha256:{digest}"))
    cached = tmp_path / ".cache" / "assets" / (desc["capture_sha256"] + ".png")
    cached.write_bytes(png((255, 0, 0, 255)))
    with pytest.raises((ValueError, FileNotFoundError)):
        read_image(tmp_path, desc)


def test_captured_read_owns_bytes_even_if_original_path_changes_on_close(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from pathlib import Path

    def png(color: str) -> bytes:
        output = io.BytesIO()
        PILImage.new("RGBA", (3, 2), color).save(output, format="PNG", compress_level=9)
        return output.getvalue()

    original, replacement = png("blue"), png("red")
    digest = hashlib.sha256(original).hexdigest()
    imported = tmp_path / "assets" / "imported"
    imported.mkdir(parents=True)
    (imported / f"{digest}.png").write_bytes(original)
    desc = asdict(capture_image(tmp_path, f"sha256:{digest}"))
    cached = tmp_path / ".cache" / "assets" / (desc["capture_sha256"] + ".png")
    canonical = cached.read_bytes()
    old_open = Path.open

    class ReplaceOnClose:
        def __init__(self: Self, handle: BufferedReader) -> None:
            self.handle = handle

        def __enter__(self: Self) -> BufferedReader:
            return self.handle.__enter__()

        def __exit__(self: Self, *args: object) -> None:
            self.handle.__exit__(*args)
            with old_open(cached, "wb") as target:
                target.write(replacement)

    def replacing_open(
        path: Path, *args: object, **kwargs: object
    ) -> IO[str] | IO[bytes] | ReplaceOnClose:
        handle = old_open(path, *args, **kwargs)
        if path == cached and (args[:1] == ("rb",) or kwargs.get("mode") == "rb"):
            return ReplaceOnClose(handle)
        return handle

    monkeypatch.setattr(Path, "open", replacing_open)
    assert read_image(tmp_path, desc) == canonical
    with old_open(cached, "rb") as file:
        assert file.read() == replacement


def test_shared_opacity_dag_depth_refused_before_native_open(monkeypatch: MonkeyPatch) -> None:
    from dataclasses import replace

    from beatwright.model.ir.signals import Arithmetic, ScalarMath, Signal
    from beatwright.targets.osu.commands import DrawOsuUnsupported, plan_draw_osu

    rect = Rect("art", (at_ms(0), at_ms(2)), 2, 2, "#123456", Transform(scale=(2, 3)))
    original = Scene("deep", Canvas(100, 100), (rect,)).lower()
    current = original.rects[0].opacity_ref
    nodes = list(original.program.signals)
    for i in range(90):
        identifier = f"sq{i}"
        nodes.append(Signal(identifier, ScalarMath(Arithmetic.MULTIPLY, current, current)))
        current = Ref(identifier)
    program = replace(original.program, signals=tuple(nodes))
    row = replace(original.rects[0], opacity_ref=current)
    draw = replace(original, program=program, rects=(row,))
    monkeypatch.setattr(
        "beatwright.targets.osu.affine.open_native", lambda _: pytest.fail("opened before proof")
    )
    with pytest.raises(DrawOsuUnsupported, match="64 levels"):
        plan_draw_osu(draw.to_dict(), {"canvas": {"width": 100, "height": 100}})
