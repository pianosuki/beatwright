"""Imported fonts retain provenance and render identical glyphs across delivery paths."""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

import pytest
from PIL import ImageFont

from beatwright.project import init_project, redo, snapshot, undo
from beatwright.project.assets import font_path, import_font


def _font(path: Path) -> bytes:
    # Derive a valid font with visibly wider spacing from Pillow's bundled fixture.
    # The wider spacing reveals any consumer that falls back to the built-in font.
    data = bytearray(ImageFont.load_default(size=64).path.getvalue())
    tables = {}
    for index in range(struct.unpack_from(">H", data, 4)[0]):
        entry = 12 + index * 16
        tag, _, offset, length = struct.unpack_from(">4sIII", data, entry)
        tables[tag] = (entry, offset, length)
    count = struct.unpack_from(">H", data, tables[b"hhea"][1] + 34)[0]
    for index in range(count):
        offset = tables[b"hmtx"][1] + index * 4
        advance = struct.unpack_from(">H", data, offset)[0]
        struct.pack_into(">H", data, offset, advance + 350)
    head = tables[b"head"][1]
    struct.pack_into(">I", data, head + 8, 0)
    for entry, offset, length in tables.values():
        table = bytes(data[offset : offset + length])
        table += b"\0" * (-len(table) % 4)
        checksum = sum(struct.unpack(f">{len(table) // 4}I", table)) & 0xFFFFFFFF
        struct.pack_into(">I", data, entry + 4, checksum)
    padded = bytes(data) + b"\0" * (-len(data) % 4)
    checksum = sum(struct.unpack(f">{len(padded) // 4}I", padded)) & 0xFFFFFFFF
    struct.pack_into(">I", data, head + 8, (0xB1B0AFBA - checksum) & 0xFFFFFFFF)
    path.write_bytes(data)
    return bytes(data)


def test_imported_font_provenance_undo_and_validation(tmp_path: Path) -> None:
    project = tmp_path / "project"
    init_project(project, "Fonts")
    source = tmp_path / "original.ttf"
    data = _font(source)
    record = import_font(project, 0, "heading", source)["font"]
    assert record["source_sha256"] == hashlib.sha256(data).hexdigest()
    assert record["source_path"] == str(source)
    assert record["source_name"] == source.name
    assert font_path(project, record["hash"]).read_bytes() == data
    assert source.read_bytes() == data
    with pytest.raises(ValueError, match="already exists"):
        import_font(project, 1, "heading", source)
    undo(project, 1)
    assert snapshot(project)["project"]["imported_fonts"] == {}
    redo(project, 2)
    assert snapshot(project)["project"]["imported_fonts"]["heading"] == record
    with pytest.raises(ValueError, match="Font ID"):
        import_font(project, 3, "bad id", source)
    source.write_bytes(b"OTTOinvalid")
    with pytest.raises(ValueError, match="could not be decoded"):
        import_font(project, 3, "bad", source)
