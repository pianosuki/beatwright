"""Captured PNG resources for shared-engine affine drawables.

Source PNG pixels are interpreted in stored row order, without applying colour
profiles or EXIF orientation. A metadata-free RGBA8 PNG is the render resource,
so browser and SVG consumers receive the same pixels and geometry.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, cast

from PIL import Image, UnidentifiedImageError

from beatwright.model.limits import MAX_PNG_BYTES as MAX_PNG_BYTES
from beatwright.model.limits import MAX_PNG_PIXELS as MAX_PNG_PIXELS

if TYPE_CHECKING:
    from beatwright.render.scene import ImageAsset

_REF = re.compile(r"sha256:([0-9a-f]{64})\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def _bounded_bytes(path: Path, max_bytes: int = MAX_PNG_BYTES) -> bytes:
    message = (
        "Shared-engine images require a PNG of at most 16 MiB"
        if max_bytes == MAX_PNG_BYTES
        else "Captured PNG exceeds the prepared coverage encoded byte limit"
    )
    if path.stat().st_size > max_bytes:
        raise ValueError(message)
    with path.open("rb") as handle:
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(message)
    return data


def _content_path(directory: Path, digest: str) -> Path:
    if type(digest) is not str or _DIGEST.fullmatch(digest) is None:
        raise ValueError("Invalid image content hash")
    for path in (
        directory / ".cache" / "assets" / f"{digest}.png",
        directory / "assets" / "imported" / f"{digest}.png",
    ):
        if path.is_file():
            return path
    raise ValueError("Shared-engine images require a captured static PNG from ctx.asset(...)")


def _content_bytes(directory: Path, digest: str, max_bytes: int = MAX_PNG_BYTES) -> bytes:
    data = _bounded_bytes(_content_path(directory, digest), max_bytes)
    if hashlib.sha256(data).hexdigest() != digest:
        raise FileNotFoundError("Unknown or modified content-addressed image")
    return data


def image_encoded_size(directory: Path, digest: str) -> int:
    """Measure a captured PNG for aggregate admission before any reads or decode."""
    return _content_path(directory, digest).stat().st_size


def _png(data: bytes) -> tuple[bytes, int, int]:
    if len(data) > MAX_PNG_BYTES or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Shared-engine images require a PNG of at most 16 MiB")
    position = 8
    while position + 12 <= len(data):
        size = int.from_bytes(data[position : position + 4], "big")
        if data[position + 4 : position + 8] == b"acTL":
            raise ValueError("Shared-engine images require a static PNG. APNG is unsupported")
        position += size + 12
    try:
        with Image.open(io.BytesIO(data)) as source:
            if (
                source.format != "PNG"
                or getattr(source, "n_frames", 1) != 1
                or getattr(source, "is_animated", False)
            ):
                raise ValueError("Shared-engine images require a static PNG. APNG is unsupported")
            width, height = source.size
            if (
                width < 1
                or height < 1
                or max(width, height) > 16_384
                or width * height > MAX_PNG_PIXELS
            ):
                raise ValueError("Shared-engine PNG exceeds the 4 Mi-pixel decoded limit")
            # A fresh image drops all metadata. Do not inherit source.info via convert().
            rgba = Image.frombytes("RGBA", source.size, source.convert("RGBA").tobytes())
            output = io.BytesIO()
            rgba.save(output, format="PNG", optimize=False, compress_level=9)
            result = output.getvalue()
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as error:
        raise ValueError("Shared-engine PNG could not be decoded") from error
    if len(result) > MAX_PNG_BYTES:
        raise ValueError("Canonical shared-engine PNG exceeds 16 MiB")
    return result, width, height


def capture_image(directory: Path, reference: str) -> ImageAsset:
    """Resolve from a leased input tree and return a content-bound descriptor."""
    from beatwright.render.scene import ImageAsset

    match = _REF.fullmatch(reference) if type(reference) is str else None
    if match is None:
        raise ValueError("Image asset requires a sha256 content reference from ctx.asset(...)")
    original = _content_bytes(directory, match[1])
    data, width, height = _png(original)
    digest = hashlib.sha256(data).hexdigest()
    destination = directory / ".cache" / "assets" / f"{digest}.png"
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not destination.is_file() or _bounded_bytes(destination) != data:
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as temporary:
            temporary.write(data)
            staged = Path(temporary.name)
        try:
            os.replace(staged, destination)
        finally:
            staged.unlink(missing_ok=True)
    return ImageAsset(reference, digest, width, height)


def read_image(
    directory: Path, descriptor: Mapping[str, object], *, max_bytes: int = MAX_PNG_BYTES
) -> bytes:
    """Verify leased bytes and header dimensions without per-frame re-encoding.

    Publication has already reproduced this digest from the captured source.
    The content hash protects the canonical encoding as well as its pixels.
    """
    digest = cast("str", descriptor["capture_sha256"])
    data = _content_bytes(directory, digest, min(max_bytes, MAX_PNG_BYTES))
    if (
        len(data) > MAX_PNG_BYTES
        or len(data) < 33
        or data[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        or int.from_bytes(data[16:20], "big") != descriptor["pixel_width"]
        or int.from_bytes(data[20:24], "big") != descriptor["pixel_height"]
        or data[24:29] != b"\x08\x06\x00\x00\x00"
    ):
        raise ValueError("Captured shared-engine PNG differs from its descriptor")
    return data
