"""User art stays immutable at source and reaches every image consumer."""

import struct
import zlib
from pathlib import Path

import pytest
from PIL import Image

from beatwright.project import init_project
from beatwright.project.assets import import_image, list_assets, remove_asset


def _source(path: Path, image_format: str) -> bytes:
    image = Image.new("RGBA", (24, 16), (235, 74, 42, 255))
    image.putpixel((0, 0), (12, 180, 240, 255))
    if image_format == "JPEG":
        image = image.convert("RGB")
    image.save(path, format=image_format)
    return path.read_bytes()


def test_imported_art_rejects_invalid_source_and_duplicate_id(tmp_path: Path) -> None:
    project = tmp_path / "project"
    init_project(project, "Art")
    source = tmp_path / "photo.png"
    original = _source(source, "PNG")
    with pytest.raises(ValueError, match="Art ID"):
        import_image(project, 0, "bad id", source)
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not an image")
    with pytest.raises(ValueError, match="could not be decoded"):
        import_image(project, 0, "bad", bad)
    import_image(project, 0, "cover", source)
    with pytest.raises(ValueError, match="already exists"):
        import_image(project, 1, "cover", source)
    assert source.read_bytes() == original


def _png_header(width: int, height: int) -> bytes:
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    chunk = b"IHDR" + header
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", len(header))
        + chunk
        + struct.pack(">I", zlib.crc32(chunk))
        + b"\x00\x00\x00\x00IEND\xaeB`\x82"
    )


def test_imported_art_rejects_a_decompression_bomb(tmp_path: Path) -> None:
    project = tmp_path / "project"
    init_project(project, "Art")
    source = tmp_path / "bomb.png"
    source.write_bytes(_png_header(100_000, 100_000))
    with pytest.raises(ValueError, match="could not be decoded"):
        import_image(project, 0, "bomb", source)


def test_jpeg_import_produces_a_renderable_png(tmp_path: Path) -> None:
    from beatwright.project.assets import asset_path
    from beatwright.render.images import capture_image

    project = tmp_path / "project"
    init_project(project, "Artwork")
    source = tmp_path / "cover.jpg"
    original = _source(source, "JPEG")
    record = import_image(project, 0, "cover", source)["asset"]
    prepared = capture_image(project, record["ref"])

    assert record["hash"] != record["source_sha256"]
    assert (prepared.pixel_width, prepared.pixel_height) == (24, 16)
    assert asset_path(project, record["hash"]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert source.read_bytes() == original


def test_art_and_fonts_replace_list_and_remove(tmp_path: Path) -> None:
    from beatwright.project import load_project

    def revision(directory: Path) -> int:
        return load_project(directory)[0]["revision"]

    project = tmp_path / "project"
    init_project(project, "Assets")
    source = tmp_path / "photo.png"
    _source(source, "PNG")
    import_image(project, 0, "cover", source)
    with pytest.raises(ValueError, match="already exists"):
        import_image(project, 1, "cover", source)
    grown = tmp_path / "grown.png"
    Image.new("RGBA", (32, 16), (1, 2, 3, 255)).save(grown)
    record = import_image(project, revision(project), "cover", grown, replace=True)["asset"]
    assert (record["width"], record["height"]) == (32, 16)

    inventory = list_assets(project)
    assert [asset["id"] for asset in inventory["assets"]] == ["cover"]
    assert inventory["fonts"] == []

    removed = remove_asset(project, revision(project), "art", "cover")["removed"]
    assert removed["id"] == "cover"
    assert list_assets(project)["assets"] == []
    with pytest.raises(ValueError, match="No registered art"):
        remove_asset(project, revision(project), "art", "cover")
    with pytest.raises(ValueError, match="kind must be"):
        remove_asset(project, revision(project), "video", "cover")


def test_batch_replaces_and_deduplicates_in_one_edit(tmp_path: Path) -> None:
    from beatwright.project import redo, undo
    from beatwright.project.assets import import_images

    project = tmp_path / "project"
    init_project(project, "Art")
    original = tmp_path / "original.png"
    photo = tmp_path / "cover.jpg"
    _source(original, "PNG")
    data = _source(photo, "JPEG")
    first = import_image(project, 0, "first", original)["asset"]
    sources = [("second", photo), ("first", photo)]
    with pytest.raises(ValueError, match="already exists"):
        import_images(project, 1, sources)
    assert list_assets(project)["assets"] == [first]
    receipt = import_images(project, 1, iter(sources), replace=True)
    assert receipt["revision"] == 2
    second, replacement = receipt["assets"]
    assert (second["id"], replacement["id"]) == ("second", "first")
    assert second["hash"] == replacement["hash"] != first["hash"]
    assert photo.read_bytes() == data
    assert len(list((project / "assets/imported").iterdir())) == 2
    undo(project, 2)
    assert list_assets(project)["assets"] == [first]
    redo(project, 3)
    assert list_assets(project)["assets"] == [replacement, second]


def test_bad_batch_leaves_no_partial_edit(tmp_path: Path) -> None:
    from beatwright.project import load_project
    from beatwright.project.assets import import_images

    project = tmp_path / "project"
    init_project(project, "Art")
    original = load_project(project)
    source = tmp_path / "photo.png"
    _source(source, "PNG")
    with pytest.raises(ValueError, match="at least one"):
        import_images(project, 0, [])
    with pytest.raises(ValueError, match="Duplicate"):
        import_images(project, 0, [("one", source), ("one", source)], replace=True)
    with pytest.raises(ValueError, match="could not be decoded"):
        import_images(project, 0, [("one", source), ("two", project / "project.json")])
    assert load_project(project) == original
    assert not list((project / "assets/imported").iterdir())


def test_an_edit_during_image_staging_wins(tmp_path: Path) -> None:
    from collections.abc import Iterator

    from beatwright.project import ConflictError, load_project
    from beatwright.project.assets import import_images

    project = tmp_path / "project"
    init_project(project, "Art")
    source = tmp_path / "photo.png"
    _source(source, "PNG")

    def sources() -> Iterator[tuple[str, Path]]:
        yield "first", source
        import_image(project, 0, "winner", source)
        yield "last", source

    with pytest.raises(ConflictError, match="current revision 1"):
        import_images(project, 0, sources())
    saved, _ = load_project(project)
    assert list(saved["imported_assets"]) == ["winner"]
    assert len(list((project / "assets/imported").iterdir())) == 1


@pytest.mark.parametrize("failure", [".transaction.json", "lyrics.json"])
def test_batch_recovery_preserves_committed_images(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from beatwright import project
    from beatwright.model import JsonObject
    from beatwright.project.assets import asset_path, import_images

    folder = tmp_path / "project"
    init_project(folder, "Art")
    old, new = tmp_path / "old.png", tmp_path / "new.jpg"
    _source(old, "PNG")
    _source(new, "JPEG")
    import_image(folder, 0, "original", old)
    write = project._write_json

    def fail(path: Path, data: JsonObject, *, compact: bool = False) -> None:
        if path.name == failure:
            raise OSError("interrupted")
        write(path, data, compact=compact)

    with monkeypatch.context() as patch:
        patch.setattr(project, "_write_json", fail)
        with pytest.raises(OSError, match="interrupted"):
            import_images(folder, 1, [("alias", old), ("new", new)])
    saved, _ = project.load_project(folder)
    committed = failure == "lyrics.json"
    assert saved["revision"] == (2 if committed else 1)
    assert set(saved["imported_assets"]) == (
        {"original", "alias", "new"} if committed else {"original"}
    )
    assert set((folder / "assets/imported").iterdir()) == {
        asset_path(folder, item["hash"]) for item in saved["imported_assets"].values()
    }


def test_batch_never_overwrites_a_modified_blob(tmp_path: Path) -> None:
    from beatwright.project.assets import import_images

    project = tmp_path / "project"
    init_project(project, "Art")
    source = tmp_path / "photo.png"
    _source(source, "PNG")
    record = import_image(project, 0, "first", source)["asset"]
    output = project / "assets/imported" / (record["hash"] + ".png")
    output.write_bytes(b"replaced")
    with pytest.raises(ValueError, match="copy has changed"):
        import_images(project, 1, [("second", source)])
    assert output.read_bytes() == b"replaced"
    assert list_assets(project)["assets"] == [record]
