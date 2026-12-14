"""Direct target proof for static, positive axis-aligned affine drawables."""

from __future__ import annotations

import hashlib
import io
import json
from dataclasses import asdict
from fractions import Fraction
from pathlib import Path
from typing import cast

from PIL import Image

from beatwright.model import JsonObject
from beatwright.render.images import read_image
from beatwright.runtime.scene import AffineDrawable, ValidatedDrawScene, open_native
from beatwright.targets.osu.canvas import canvas_projection
from beatwright.targets.osu.commands import (
    MAX_DIRECT_COMMANDS,
    DrawOsuUnsupported,
    StoryboardCommands,
    _command,
    _integer,
    _number,
    _opacity_commands,
    _row_proof,
)
from beatwright.targets.osu.opacity import OpacityProof


def plan_affine_osu(
    scene: ValidatedDrawScene,
    project: JsonObject,
    *,
    directory: Path | None = None,
    refusals: dict[str, str] | None = None,
) -> StoryboardCommands:
    """Prove representable affine drawables and emit their direct storyboard commands."""
    rows = [row for row in scene.rects if isinstance(row, AffineDrawable)]
    if len(rows) != len(scene.rects):
        raise DrawOsuUnsupported("Direct affine export requires affine drawables")
    for row in rows:
        if row.kind == "text":
            raise DrawOsuUnsupported(
                f"Text run {row.source_path!r}: direct osu! export is not supported. Use video"
            )
    projection = canvas_projection(project)
    if (scene.canvas_width, scene.canvas_height) != (
        projection["source_width"],
        projection["source_height"],
    ):
        raise DrawOsuUnsupported("Scene canvas differs from project canvas")
    plan = json.loads(scene.plan)
    slots = plan["instructions"]
    by_id = {row["id"]: row for row in slots}
    opacity_proof = OpacityProof(plan)

    def operands(node: JsonObject) -> dict[str, JsonObject]:
        return {row["address"]: slots[row["slot"]] for row in node["operands"]}

    constant_slots = {}

    def constant(node: JsonObject, depth: int = 0) -> bool:
        key = node["slot"]
        if key not in constant_slots:
            opacity_proof.admit(depth)
            constant_slots[key] = node["op"] == "constant_v1" or (
                node["op"]
                in ("affine_components_v1", "affine_coefficients_v1", "affine_compose_v1")
                and all(constant(child, depth + 1) for child in operands(node).values())
            )
        return constant_slots[key]

    proofs = []
    for row in rows:
        with _row_proof(row.id, refusals):
            if not constant(by_id[row.map_ref.id]):
                raise DrawOsuUnsupported(
                    f"Drawable {row.id!r}: animated maps have no direct osu! proof. "
                    "A compiled timeline delivers this directly"
                )
            window = cast("tuple[Fraction, Fraction]", row.exact_window)
            start, end = (_integer(time, "Drawable anchor") for time in window)
            opacity = opacity_proof.track(row.opacity_ref.id, start, end)
            proofs.append((row, start, end, opacity))
    if not proofs:
        return [], {}, 0

    # Constancy is a graph proof. Numerical matrix evaluation stays in Rust.
    session = open_native(scene)
    frames = {}
    try:
        for _, start, _, _ in proofs:
            if start not in frames:
                frames[start] = {
                    row["id"]: row
                    for row in cast("list[JsonObject]", session.sample(start)["drawables"])
                }
    finally:
        session.close()

    buffer = io.BytesIO()
    Image.new("RGBA", (1, 1), "white").save(buffer, format="PNG", compress_level=9)
    white = buffer.getvalue()
    lines, assets, count = [], {}, 0
    target_scale = projection["scale"] * 480 / 540
    for row, start, end, opacity in proofs:
        with _row_proof(row.id, refusals):
            sampled = frames[start].get(row.id)
            if sampled is None:
                raise DrawOsuUnsupported(f"Drawable {row.id!r}: no active native map at start")
            matrix = sampled["map"]
            if matrix["b"] != 0 or matrix["c"] != 0 or matrix["a"] <= 0 or matrix["d"] <= 0:
                raise DrawOsuUnsupported(
                    f"Drawable {row.id!r}: direct osu! export requires a positive axis-aligned map. "
                    "Maps with rotation, shear, reflection or collapsed geometry require a later delivery plan"
                )
            half_x, half_y = row.width / 2 * matrix["a"], row.height / 2 * matrix["d"]
            x, y = matrix["tx"], matrix["ty"]
            if not (
                0 <= x - half_x <= x + half_x <= scene.canvas_width
                and 0 <= y - half_y <= y + half_y <= scene.canvas_height
            ):
                raise DrawOsuUnsupported(f"Drawable {row.id!r}: transformed corners leave canvas")
            if row.kind == "image":
                if directory is None:
                    raise DrawOsuUnsupported("Image export requires its captured build directory")
                asset = row.asset
                if asset is None:
                    raise DrawOsuUnsupported(f"Drawable {row.source_path!r}: missing asset")
                try:
                    data = read_image(directory, asdict(asset))
                except (ValueError, OSError) as error:
                    raise DrawOsuUnsupported(f"Drawable {row.source_path!r}: {error}") from error
                pixel_width, pixel_height = asset.pixel_width, asset.pixel_height
            else:
                data, pixel_width, pixel_height = white, 1, 1
            path = f"sb/{hashlib.sha256(data).hexdigest()}.png"
            assets[path] = data
            px = 320 + (x * projection["scale"] + projection["offset_x"] - 480) * 480 / 540
            py = (y * projection["scale"] + projection["offset_y"]) * 480 / 540
            item = [f'Sprite,Foreground,Centre,"{path}",{_number(px)},{_number(py)}']
            item.extend(
                [
                    _command("MX", start, start, px),
                    _command("MY", start, start, py),
                    _command(
                        "V",
                        start,
                        start,
                        row.width * matrix["a"] * target_scale / pixel_width,
                        row.height * matrix["d"] * target_scale / pixel_height,
                    ),
                ]
            )
            if row.kind == "rect":
                fill = row.fill
                if fill is None:
                    raise DrawOsuUnsupported(f"Drawable {row.id!r}: rect fill is required")
                item.append(
                    _command("C", start, start, *(int(fill[i : i + 2], 16) for i in (1, 3, 5)))
                )
            item.extend(_opacity_commands(opacity, start, end))
            count += len(item) - 1
            lines.extend(item)
        if count > MAX_DIRECT_COMMANDS:
            raise DrawOsuUnsupported("Direct storyboard command count exceeds 4096")
    return lines, assets, count
