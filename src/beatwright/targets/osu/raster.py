"""Bounded continuous sprite sampling and exact quad coverage."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Self, cast

from PIL import Image, ImageDraw, ImageMath

_MAX_SOURCE_PIXELS = 32 * 1024 * 1024
# Work is measured in pixel-plane operations, including float planes. Scratch
# is a conservative byte estimate and excludes the already decoded textures.
_MAX_FRAME_WORK = 128 * 1024 * 1024
_MAX_SCRATCH_BYTES = 256 * 1024 * 1024


@dataclass
class RasterWorkLedger:
    """Track compositing work across all sprites in a frame.

    A frame is charged for the area it draws. A texture region is prepared once
    per frame, however many sprites sample it, and each sprite then pays for its
    own sampling and compositing.
    """

    limit: int = _MAX_FRAME_WORK
    used: int = 0
    retained: int = 0
    prepared: dict[
        tuple[int, tuple[int, int, int, int], int],
        tuple[Image.Image, tuple[Image.Image, ...]],
    ] = field(default_factory=dict)

    def charge(self: Self, work: int, scratch_bytes: int) -> None:
        """Admit sprite work and scratch space before allocating its buffers."""
        if scratch_bytes > _MAX_SCRATCH_BYTES:
            raise ValueError("Sprite exceeds readback scratch memory budget")
        if self.used + work > self.limit:
            raise ValueError("Frame exceeds readback raster work budget")
        self.used += work

    def retain(self: Self, scratch_bytes: int) -> None:
        """Admit planes this frame keeps for the sprites that follow."""
        if self.retained + scratch_bytes > _MAX_SCRATCH_BYTES:
            raise ValueError("Frame exceeds readback scratch memory budget")
        self.retained += scratch_bytes


def _prepare_cost(source: int, working: int, reads_source: bool) -> tuple[int, int]:
    # Channel split, alpha conversion and three premultiplied planes over the
    # working region, plus one read of the source when it is copied or reduced.
    read = 4 * source if reads_source else 0
    return read + 14 * working, read + 40 * working


def _sample_cost(
    working: int, filtered: int, padded: int, output: int, rows: int, resizing: bool
) -> tuple[int, int]:
    # Four filter/transform passes, straight conversion, coverage and compositing.
    work = (4 * (working + filtered) if resizing else 0) + 8 * padded + 32 * output
    # Peak assumes the resized and padded planes and the output temporaries.
    scratch = 12 * filtered + 8 * padded + 96 * output + 128 * rows
    return work, scratch


# Preserve subpixel precision during clipping and keep Pillow affine inputs bounded.
_MAX_COORDINATE = 1e12


def _clip(
    poly: list[tuple[float, float]], axis: int, bound: float, above: bool
) -> list[tuple[float, float]]:
    result = []
    for a, b in zip(poly, poly[1:] + poly[:1], strict=True):
        ain = a[axis] >= bound if above else a[axis] <= bound
        bin_ = b[axis] >= bound if above else b[axis] <= bound
        if ain != bin_:
            t = (bound - a[axis]) / (b[axis] - a[axis])
            result.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
        if bin_:
            result.append(b)
    return result


def _area(poly: list[tuple[float, float]], x: int, y: int) -> float:
    for axis, bound, above in ((0, x, True), (0, x + 1, False), (1, y, True), (1, y + 1, False)):
        if not poly:
            return 0.0
        poly = _clip(poly, axis, bound, above)
    # Translate first to avoid cancellation for large stage coordinates.
    return min(
        1.0,
        abs(
            sum(
                (a[0] - x) * (b[1] - y) - (a[1] - y) * (b[0] - x)
                for a, b in zip(poly, poly[1:] + poly[:1], strict=True)
            )
        )
        / 2,
    )


def _coverage(quad: list[tuple[float, float]], box: tuple[int, int, int, int]) -> Image.Image:
    left, top, right, bottom = box
    mask = Image.new("L", (right - left, bottom - top))
    draw = ImageDraw.Draw(mask)
    for y in range(top, bottom):
        # Clipping to a pixel-height strip gives both a conservative span and
        # the fully covered interior. Only pixels near the edges need clipping.
        strip = _clip(_clip(quad, 1, y, True), 1, y + 1, False)
        if not strip:
            continue
        lo = max(left, math.floor(min(p[0] for p in strip)))
        hi = min(right, math.ceil(max(p[0] for p in strip)))
        # A convex polygon covers a whole pixel when all four corners lie in it.
        # Find edge candidates from the strip's vertices and intersections.
        boundary = {lo, hi - 1}
        for a, b in zip(quad, quad[1:] + quad[:1], strict=True):
            if max(a[1], b[1]) < y or min(a[1], b[1]) > y + 1:
                continue
            if a[1] == b[1]:
                edge_x = (a[0], b[0])
            else:
                t0 = max(0.0, min(1.0, (y - a[1]) / (b[1] - a[1])))
                t1 = max(0.0, min(1.0, (y + 1 - a[1]) / (b[1] - a[1])))
                edge_x = (a[0] + t0 * (b[0] - a[0]), a[0] + t1 * (b[0] - a[0]))
            start = max(lo, math.floor(min(edge_x)))
            end = min(hi, math.ceil(max(edge_x)))
            boundary.update(range(start, end))
        candidates = sorted(x for x in boundary if lo <= x < hi)
        last = lo
        for x in candidates:
            if last < x:
                draw.line((last - left, y - top, x - 1 - left, y - top), fill=255)
            value = round(255 * _area(quad, x, y))
            if value:
                draw.point((x - left, y - top), fill=value)
            last = x + 1
        if last < hi:
            draw.line((last - left, y - top, hi - 1 - left, y - top), fill=255)
    return mask


def _padded(image: Image.Image, padx: int, pady: int) -> Image.Image:
    # Replicate boundary samples so the affine sampler clamps to the texture.
    src = image
    w, h = src.size
    if (w + 2 * padx) * (h + 2 * pady) > _MAX_SOURCE_PIXELS:
        raise ValueError("Sprite padded source exceeds readback raster pixel budget")
    dst = Image.new(image.mode, (w + 2 * padx, h + 2 * pady))
    dst.paste(src, (padx, pady))
    dst.paste(src.crop((0, 0, 1, h)).resize((padx, h), Image.Resampling.NEAREST), (0, pady))
    dst.paste(
        src.crop((w - 1, 0, w, h)).resize((padx, h), Image.Resampling.NEAREST), (padx + w, pady)
    )
    dst.paste(src.crop((0, 0, w, 1)).resize((w, pady), Image.Resampling.NEAREST), (padx, 0))
    dst.paste(
        src.crop((0, h - 1, w, h)).resize((w, pady), Image.Resampling.NEAREST), (padx, pady + h)
    )
    for x, sx in ((0, 0), (padx + w, w - 1)):
        for y, sy in ((0, 0), (pady + h, h - 1)):
            ImageDraw.Draw(dst).rectangle(
                (x, y, x + padx - 1, y + pady - 1), fill=src.getpixel((sx, sy))
            )
    return dst


def composite_sprite(
    frame: Image.Image,
    image: Image.Image,
    center: tuple[float, float],
    scale: tuple[float, float],
    angle: float,
    color: tuple[float, float, float],
    opacity: float,
    *,
    ledger: RasterWorkLedger | None = None,
) -> None:
    """Transform, tint, and composite one sprite onto the destination frame."""
    w, h = image.size
    if not all(math.isfinite(value) for value in (*center, *scale, angle, *color, opacity)):
        raise ValueError("Sprite transform or modulation exceeds readback numeric bounds")
    if w * h > _MAX_SOURCE_PIXELS:
        raise ValueError("Sprite source exceeds readback raster pixel budget")
    dx, dy = scale
    if dx == 0 or dy == 0:
        return
    try:
        inverse_scales = (1 / dx, 1 / dy)
    except (OverflowError, ZeroDivisionError) as exc:
        raise ValueError("Sprite inverse transform exceeds readback numeric bounds") from exc
    if not all(math.isfinite(v) and abs(v) <= _MAX_COORDINATE for v in inverse_scales):
        raise ValueError("Sprite inverse transform exceeds readback numeric bounds")
    c, s = math.cos(angle), math.sin(angle)
    cx, cy = center
    quad = [
        (cx + c * dx * x - s * dy * y, cy + s * dx * x + c * dy * y)
        for x, y in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2))
    ]
    if not all(math.isfinite(v) and abs(v) <= _MAX_COORDINATE for p in quad for v in p):
        raise ValueError("Sprite transform exceeds readback numeric bounds")
    left = max(0, math.floor(min(p[0] for p in quad)))
    top = max(0, math.floor(min(p[1] for p in quad)))
    right = min(frame.width, math.ceil(max(p[0] for p in quad)))
    bottom = min(frame.height, math.ceil(max(p[1] for p in quad)))
    if left >= right or top >= bottom:
        return
    visible = quad
    for axis, bound, above in (
        (0, 0, True),
        (0, frame.width, False),
        (1, 0, True),
        (1, frame.height, False),
    ):
        if not visible:
            return
        visible = _clip(visible, axis, bound, above)
    if len(visible) < 3:
        return
    origin = visible[0]
    if not sum(
        (a[0] - origin[0]) * (b[1] - origin[1]) - (a[1] - origin[1]) * (b[0] - origin[0])
        for a, b in zip(visible, visible[1:] + visible[:1], strict=True)
    ):
        return
    left = max(left, math.floor(min(p[0] for p in visible)))
    top = max(top, math.floor(min(p[1] for p in visible)))
    right = min(right, math.ceil(max(p[0] for p in visible)))
    bottom = min(bottom, math.ceil(max(p[1] for p in visible)))
    if image.size == (1, 1):
        roi_width, roi_height = right - left, bottom - top
        output = roi_width * roi_height
        # Clipping can visit each edge pixel individually. A convex quad's
        # clipped perimeter bounds those visits even for a thin diagonal.
        edge_pixels = min(output, 2 * (roi_width + roi_height) + 8)
        (ledger if ledger is not None else RasterWorkLedger()).charge(
            5 * output + 24 * edge_pixels + 1,
            16 * output + 128 * (roi_width + roi_height),
        )
        red, green, blue, alpha_byte = cast("tuple[int, int, int, int]", image.getpixel((0, 0)))
        tinted = tuple(
            math.floor(channel * max(0.0, min(1.0, tint / 255)) + 0.5)
            for channel, tint in zip((red, green, blue), color, strict=True)
        )
        alpha_factor = alpha_byte * max(0.0, min(1.0, opacity)) / 255
        alpha = _coverage(quad, (left, top, right, bottom)).point(
            lambda value: math.floor(value * alpha_factor + 0.5)
        )
        tile = Image.new("RGBA", (right - left, bottom - top), (*tinted, 0))
        tile.putalpha(alpha)
        frame.alpha_composite(tile, (left, top))
        return
    # Prefilter each shrinking source axis independently before point sampling.
    # The reduced texture represents the same continuous quad.
    target_w = max(1, min(w, math.ceil(w * abs(dx))))
    target_h = max(1, min(h, math.ceil(h * abs(dy))))
    dx *= w / target_w
    dy *= h / target_h
    source_size = (w, h)
    w, h = target_w, target_h
    resizing = (w, h) != source_size
    try:
        # A pixel centre may fall outside the quad while the pixel still has
        # coverage. Replicate enough texels to clamp that sample to the edge.
        padx = 1 if w == 1 else max(1, math.ceil((abs(c / dx) + abs(s / dx)) / 2) + 1)
        pady = 1 if h == 1 else max(1, math.ceil((abs(s / dy) + abs(c / dy)) / 2) + 1)
        if padx > 512 or pady > 512:
            raise ValueError("Sprite inverse transform exceeds readback halo bound")
    except (OverflowError, ZeroDivisionError) as exc:
        raise ValueError("Sprite inverse transform exceeds readback numeric bounds") from exc

    # Work the texels the clipped region samples. The margins cover the affine
    # and prefilter footprints, so a cropped sprite draws what the whole one does.
    scale_x, scale_y = source_size[0] / w, source_size[1] / h
    margin_x = math.ceil(max(1.0, scale_x)) + 2
    margin_y = math.ceil(max(1.0, scale_y)) + 2
    corners = [
        ((c * (x - cx) + s * (y - cy)) / dx + w / 2, (-s * (x - cx) + c * (y - cy)) / dy + h / 2)
        for x in (left, right)
        for y in (top, bottom)
    ]
    tu0 = max(0, math.floor(min(u for u, _ in corners)) - 2)
    tu1 = min(w, math.ceil(max(u for u, _ in corners)) + 2)
    tv0 = max(0, math.floor(min(v for _, v in corners)) - 2)
    tv1 = min(h, math.ceil(max(v for _, v in corners)) + 2)
    if tu1 <= tu0 or tv1 <= tv0:
        tu0, tu1, tv0, tv1 = 0, w, 0, h
    ix0 = max(0, math.floor(tu0 * scale_x) - margin_x)
    iy0 = max(0, math.floor(tv0 * scale_y) - margin_y)
    ix1 = min(source_size[0], math.ceil(tu1 * scale_x) + margin_x)
    iy1 = min(source_size[1], math.ceil(tv1 * scale_y) + margin_y)
    box = (tu0 * scale_x - ix0, tv0 * scale_y - iy0, tu1 * scale_x - ix0, tv1 * scale_y - iy0)
    crop_w, crop_h = tu1 - tu0, tv1 - tv0

    try:
        xcoeff = (
            (0, 0, 1.5)
            if w == 1
            else (
                c / dx,
                s / dx,
                w / 2 - tu0 + padx + (c * (left - cx) + s * (top - cy)) / dx,
            )
        )
        ycoeff = (
            (0, 0, 1.5)
            if h == 1
            else (
                -s / dy,
                c / dy,
                h / 2 - tv0 + pady + (-s * (left - cx) + c * (top - cy)) / dy,
            )
        )
        coeff = xcoeff + ycoeff
    except (OverflowError, ZeroDivisionError) as exc:
        raise ValueError("Sprite inverse transform exceeds readback numeric bounds") from exc
    if not all(math.isfinite(v) and abs(v) <= _MAX_COORDINATE for v in coeff):
        raise ValueError("Sprite inverse transform exceeds readback numeric bounds")
    padded_pixels = (crop_w + 2 * padx) * (crop_h + 2 * pady)
    if padded_pixels > _MAX_SOURCE_PIXELS:
        raise ValueError("Sprite padded source exceeds readback raster pixel budget")
    # Box-reduce a sprite drawn far smaller than its texture. That makes per-channel work depend
    # on the drawn size independently of texture size.
    reduction = int(min(scale_x, scale_y))
    crop_box = (ix0, iy0, ix1, iy1)
    whole_texture = crop_box == (0, 0, source_size[0], source_size[1])
    reducing = reduction >= 2
    source_pixels = (ix1 - ix0) * (iy1 - iy0)
    working_pixels = math.ceil((ix1 - ix0) / reduction) * math.ceil((iy1 - iy0) / reduction)
    ledger = ledger if ledger is not None else RasterWorkLedger()
    # Keep the texture alive so Python cannot reuse its ID while the entry is cached.
    key = (id(image), crop_box, reduction)
    entry = ledger.prepared.get(key)
    planes = entry[1] if entry is not None else None
    work, scratch = _sample_cost(
        working_pixels,
        crop_w * crop_h,
        padded_pixels,
        (right - left) * (bottom - top),
        crop_h + (crop_h + 2 * pady) + (bottom - top) + (right - left),
        resizing,
    )
    if planes is None:
        prepare_work, prepare_scratch = _prepare_cost(
            source_pixels, working_pixels, reducing or not whole_texture
        )
        work, scratch = work + prepare_work, scratch + prepare_scratch
    ledger.charge(work, scratch)
    if planes is None:
        ledger.retain(scratch)
        cropped = image if whole_texture else image.crop(crop_box)
        if reducing:
            cropped = cropped.reduce(reduction)
        split = cropped.split()
        source_alpha = split[3].convert("F")
        planes = (
            source_alpha,
            *(
                ImageMath.lambda_eval(
                    lambda v: v["convert"](v["channel"], "F") * v["alpha"] / 255,
                    channel=split[index],
                    alpha=source_alpha,
                )
                for index in range(3)
            ),
        )
        ledger.prepared[key] = (image, planes)
    source_alpha = planes[0]
    working_box = cast(
        "tuple[float, float, float, float]", tuple(value / reduction for value in box)
    )

    def sample(plane: Image.Image) -> Image.Image:
        if resizing:
            plane = plane.resize((crop_w, crop_h), Image.Resampling.BILINEAR, box=working_box)
        elif (ix0, iy0) != (tu0, tv0):
            plane = plane.crop((tu0 - ix0, tv0 - iy0, tu1 - ix0, tv1 - iy0))
        return _padded(plane, padx, pady).transform(
            (right - left, bottom - top),
            Image.Transform.AFFINE,
            coeff,
            resample=Image.Resampling.BILINEAR,
        )

    sampled_alpha = sample(source_alpha)

    def tint_channel(plane: Image.Image, alpha: Image.Image, factor: float) -> Image.Image:
        tinted: Image.Image = ImageMath.lambda_eval(
            lambda v: v["convert"](
                v["filtered"] * (255 * factor) / (v["alpha"] + (v["alpha"] == 0)) + 0.5, "L"
            ),
            filtered=plane,
            alpha=alpha,
        )
        return tinted

    channels = []
    for i in range(3):
        filtered = sample(planes[i + 1])
        factor = max(0.0, min(1.0, color[i] / 255))
        channels.append(tint_channel(filtered, sampled_alpha, factor))
    coverage = _coverage(quad, (left, top, right, bottom)).convert("F")
    opaque = max(0.0, min(1.0, opacity))
    channels.append(
        ImageMath.lambda_eval(
            lambda v: v["convert"](v["alpha"] * v["coverage"] * (opaque / 255) + 0.5, "L"),
            alpha=sampled_alpha,
            coverage=coverage,
        )
    )
    frame.alpha_composite(Image.merge("RGBA", channels), (left, top))
