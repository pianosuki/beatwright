"""Image capture has explicit pixel semantics and owns its derived bytes."""

from __future__ import annotations

import hashlib
import io
import struct
import zlib
from dataclasses import asdict
from pathlib import Path

import pytest
from PIL import Image, PngImagePlugin
from pytest import MonkeyPatch

from beatwright.render.images import _png, capture_image, read_image


def png(*, metadata: bool = False) -> bytes:
    image = Image.new("RGBA", (3, 2))
    image.putdata(
        [
            (255, 0, 0, 255),
            (0, 255, 0, 255),
            (0, 0, 255, 0),
            (0, 0, 255, 255),
            (255, 255, 0, 127),
            (255, 255, 255, 255),
        ]
    )
    info = PngImagePlugin.PngInfo()
    if metadata:
        info.add_text("Comment", "原画像")
        info.add(b"gAMA", struct.pack(">I", 45455))
    output = io.BytesIO()
    image.save(output, format="PNG", pnginfo=info)
    return output.getvalue()


def test_canonical_pixels_metadata_and_idempotence() -> None:
    original = png(metadata=True)
    canonical, width, height = _png(original)
    assert (width, height) == (3, 2)
    assert canonical != original
    assert _png(canonical) == (canonical, width, height)
    with Image.open(io.BytesIO(original)) as source, Image.open(io.BytesIO(canonical)) as result:
        assert result.mode == "RGBA" and result.info == {}
        assert result.tobytes() == source.tobytes()


def test_derived_capture_survives_original_removal_and_verifies_bytes(tmp_path: Path) -> None:
    original = png(metadata=True)
    digest = hashlib.sha256(original).hexdigest()
    imported = tmp_path / "assets" / "imported"
    imported.mkdir(parents=True)
    path = imported / f"{digest}.png"
    path.write_bytes(original)
    descriptor = capture_image(tmp_path, f"sha256:{digest}")
    assert path.read_bytes() == original
    assert descriptor.source_ref == f"sha256:{digest}"
    assert descriptor.capture_sha256 != digest
    path.unlink()
    canonical = read_image(tmp_path, asdict(descriptor))
    assert hashlib.sha256(canonical).hexdigest() == descriptor.capture_sha256
    with pytest.raises(ValueError, match="descriptor"):
        read_image(tmp_path, {**asdict(descriptor), "pixel_width": 4})
    (tmp_path / ".cache" / "assets" / f"{descriptor.capture_sha256}.png").write_bytes(b"bad")
    with pytest.raises(FileNotFoundError, match="modified"):
        read_image(tmp_path, asdict(descriptor))


def test_apng_single_frame_declaration_is_refused() -> None:
    original = png()
    payload = struct.pack(">II", 1, 0)
    chunk = b"acTL" + payload
    animated = (
        original[:33]
        + struct.pack(">I", len(payload))
        + chunk
        + struct.pack(">I", zlib.crc32(chunk))
        + original[33:]
    )
    with pytest.raises(ValueError, match="APNG"):
        _png(animated)


def test_input_and_decoded_admission_before_pixel_allocation(monkeypatch: MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="PNG"):
        _png(b"not png")
    with pytest.raises(ValueError, match="16 MiB"):
        _png(b"\x89PNG\r\n\x1a\n" + b"x" * (16 * 1024 * 1024))
    monkeypatch.setattr("beatwright.render.images.MAX_PNG_PIXELS", 5)
    with pytest.raises(ValueError, match="decoded limit"):
        _png(png())


def test_svg_uses_full_map_and_stretches_captured_pixels(tmp_path: Path) -> None:
    from beatwright.render.frames import render_draw_frames_svg

    original = png()
    digest = hashlib.sha256(original).hexdigest()
    imported = tmp_path / "assets" / "imported"
    imported.mkdir(parents=True)
    (imported / f"{digest}.png").write_bytes(original)
    descriptor = capture_image(tmp_path, f"sha256:{digest}")
    row = {
        "id": "tile",
        "kind": "image",
        "width": 96.0,
        "height": 48.0,
        "opacity": 0.5,
        "map": {"a": 1.0, "b": 0.5, "c": -0.25, "d": 2.0, "tx": 100.0, "ty": 80.0},
        "asset": asdict(descriptor),
    }
    svg = render_draw_frames_svg(320, 180, [{"drawables": [row]}], directory=tmp_path)
    assert "matrix(1.0 0.5 -0.25 2.0 100.0 80.0)" in svg
    assert 'preserveAspectRatio="none"' in svg
    assert 'x="-48.0" y="-24.0"' in svg
    import base64
    import re

    embedded = base64.b64decode(re.search(r"base64,([^\"]+)", svg)[1])
    assert hashlib.sha256(embedded).hexdigest() == descriptor.capture_sha256
    with pytest.raises(ValueError, match="captured build"):
        render_draw_frames_svg(320, 180, [{"drawables": [row]}])
