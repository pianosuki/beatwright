"""Register content-addressed artwork and fonts."""

from __future__ import annotations

import hashlib
import io
import os
import re
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from PIL import Image, ImageFont, ImageOps

from beatwright.model import JsonObject
from beatwright.model.limits import MAX_PNG_BYTES, MAX_PNG_PIXELS
from beatwright.project import ConflictError, _commit, load_project

MAX_IMPORTED_BYTES = 64 * 1024 * 1024
MAX_FONT_BYTES = 16 * 1024 * 1024
_ID = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]*$")
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def asset_path(directory: Path, digest: str) -> Path:
    """Find a project PNG by SHA-256 and verify the stored bytes."""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid asset hash")
    for folder in (".cache/assets", "assets/imported"):
        path = directory / folder / f"{digest}.png"
        if path.is_file():
            return _verified_path(path, digest, max_bytes=MAX_PNG_BYTES)
    raise FileNotFoundError("Unknown content-addressed image")


def _verified_path(path: Path, digest: str, *, max_bytes: int | None = None) -> Path:
    if not path.is_file():
        raise FileNotFoundError("Unknown or modified content-addressed asset")
    # Verification must not allocate the entire file before the consumer's
    # bounded read, including when an imported asset was replaced on disk.
    with path.open("rb") as handle:
        if max_bytes is None:
            actual = hashlib.file_digest(handle, "sha256").hexdigest()
        else:
            if os.fstat(handle.fileno()).st_size > max_bytes:
                raise ValueError("Content-addressed asset exceeds its byte limit")
            verification = hashlib.sha256()
            remaining = max_bytes
            while chunk := handle.read(min(256 * 1024, remaining + 1)):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError("Content-addressed asset exceeds its byte limit")
                verification.update(chunk)
            actual = verification.hexdigest()
    if actual != digest:
        raise FileNotFoundError("Unknown or modified content-addressed asset")
    return path


def font_path(directory: Path, digest: str) -> Path:
    """Find an imported single-face font by SHA-256 and verify the stored bytes."""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid font hash")
    for extension in ("ttf", "otf"):
        path = directory / "assets" / "imported" / f"{digest}.{extension}"
        if path.is_file():
            return _verified_path(path, digest, max_bytes=MAX_FONT_BYTES)
    raise FileNotFoundError("Unknown imported font")


def import_font(
    directory: Path,
    expected_revision: int,
    font_id: str,
    source_path: Path,
    *,
    replace: bool = False,
) -> JsonObject:
    """Register a local TTF or OTF under a project font ID."""
    source_path = source_path.resolve()
    if not source_path.is_file() or source_path.stat().st_size > MAX_FONT_BYTES:
        raise ValueError("Choose an existing TTF or OTF font of at most 16 MiB")
    return import_font_bytes(
        directory,
        expected_revision,
        font_id,
        source_path.read_bytes(),
        source_path=str(source_path),
        source_name=source_path.name,
        replace=replace,
    )


def import_font_bytes(
    directory: Path,
    expected_revision: int,
    font_id: str,
    data: bytes,
    *,
    source_path: str | None = None,
    source_name: str | None = None,
    replace: bool = False,
) -> JsonObject:
    """Validate a font, store it by hash, and add it to the expected project revision."""
    directory = directory.resolve()
    if not _ID.fullmatch(font_id):
        raise ValueError("Font ID must start with a letter and use letters, digits, _ or -")
    if len(data) > MAX_FONT_BYTES or data[:4] not in {b"\x00\x01\x00\x00", b"OTTO"}:
        raise ValueError("Choose a single-face TTF or OTF font of at most 16 MiB")
    try:
        font = ImageFont.truetype(io.BytesIO(data), size=64)
        family, style = font.getname()
        font.getmask("Aa")
    except (OSError, ValueError) as error:
        raise ValueError("The font could not be decoded") from error
    project, lyrics = load_project(directory)
    if project["revision"] != expected_revision:
        raise ConflictError(
            f"Expected revision {expected_revision}, current revision {project['revision']}"
        )
    fonts = project.setdefault("imported_fonts", {})
    if font_id in fonts and not replace:
        raise ValueError(f"Font ID {font_id} already exists")
    digest = hashlib.sha256(data).hexdigest()
    extension = "otf" if data[:4] == b"OTTO" else "ttf"
    output = directory / "assets" / "imported" / f"{digest}.{extension}"
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        _verified_path(output, digest)
    else:
        with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as temporary:
            temporary.write(data)
            staged = Path(temporary.name)
        try:
            os.replace(staged, output)
        finally:
            staged.unlink(missing_ok=True)
    record = {
        "id": font_id,
        "hash": digest,
        "ref": f"sha256:{digest}",
        "format": extension,
        "bytes": len(data),
        "family": family,
        "style": style,
        "source_sha256": digest,
        "source_path": source_path,
        "source_name": Path(source_name).name if source_name else None,
    }
    fonts[font_id] = record
    result = _commit(directory, project, lyrics, expected_revision, "import_font")
    return {**result, "font": record}


def import_image(
    directory: Path,
    expected_revision: int,
    asset_id: str,
    source_path: Path,
    *,
    replace: bool = False,
) -> JsonObject:
    """Copy a validated image and retain its original path and hash."""
    result = import_images(directory, expected_revision, [(asset_id, source_path)], replace=replace)
    return _single_image(result)


def import_images(
    directory: Path,
    expected_revision: int,
    sources: Iterable[tuple[str, Path]],
    *,
    replace: bool = False,
) -> JsonObject:
    """Register (ID, path) pairs in order as one undoable project edit."""

    def read_sources() -> Iterator[tuple[str, bytes, str, None]]:
        for asset_id, path in sources:
            path = path.resolve()
            if not path.is_file():
                raise ValueError("Imported art source must be an existing image file")
            with path.open("rb") as handle:
                yield asset_id, handle.read(MAX_IMPORTED_BYTES + 1), str(path), None

    return _import_images(directory, expected_revision, read_sources(), replace)


def import_image_bytes(
    directory: Path,
    expected_revision: int,
    asset_id: str,
    data: bytes,
    *,
    source_path: str | None = None,
    source_name: str | None = None,
    replace: bool = False,
) -> JsonObject:
    """Register PNG or JPEG artwork as a static PNG."""
    sources = [(asset_id, data, source_path, source_name)]
    return _single_image(_import_images(directory, expected_revision, sources, replace))


def _single_image(result: JsonObject) -> JsonObject:
    result["asset"] = result.pop("assets")[0]
    return result


def _import_images(
    directory: Path,
    expected_revision: int,
    sources: Iterable[tuple[str, bytes, str | None, str | None]],
    replace: bool,
) -> JsonObject:
    directory = directory.resolve()
    project, lyrics = load_project(directory)
    if project["revision"] != expected_revision:
        raise ConflictError(
            f"Expected revision {expected_revision}, current revision {project['revision']}"
        )
    imported = project.setdefault("imported_assets", {})
    records: dict[str, JsonObject] = {}
    target = directory / "assets" / "imported"
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target, prefix=".art-") as temporary:
        staged = Path(temporary)
        for asset_id, data, path, name in sources:
            if not _ID.fullmatch(asset_id):
                raise ValueError("Art ID must start with a letter and use letters, digits, _ or -")
            if asset_id in records:
                raise ValueError(f"Duplicate art ID {asset_id} in batch")
            if asset_id in imported and not replace:
                raise ValueError(f"Art ID {asset_id} already exists")
            records[asset_id] = _stage_image(staged, asset_id, data, path, name)
            del data
        if not records:
            raise ValueError("Provide at least one image")
        imported.update(records)
        result = _commit(
            directory,
            project,
            lyrics,
            expected_revision,
            "import_art",
            staged_art=_install_images(directory, staged),
        )
    return {**result, "assets": list(records.values())}


@contextmanager
def _install_images(directory: Path, staged: Path) -> Iterator[None]:
    """Publish under the revision lock. Keep committed files for journal recovery."""
    installed: list[Path] = []
    try:
        for source in staged.iterdir():
            output = staged.parent / source.name
            if output.is_symlink():
                raise ValueError("Imported art copy must not be a symlink")
            if output.exists():
                try:
                    _verified_path(output, source.stem, max_bytes=MAX_PNG_BYTES)
                except FileNotFoundError as error:
                    raise ValueError("Existing imported art copy has changed") from error
            else:
                source.rename(output)
                installed.append(output)
        yield
    except BaseException:
        if not (directory / ".transaction.json").exists():
            for output in installed:
                output.unlink(missing_ok=True)
        raise


def _stage_image(
    staged: Path, asset_id: str, data: bytes, source_path: str | None, source_name: str | None
) -> JsonObject:
    if len(data) > MAX_IMPORTED_BYTES:
        raise ValueError("Imported art must be at most 64 MiB")
    source_digest = hashlib.sha256(data).hexdigest()
    try:
        with Image.open(io.BytesIO(data)) as image:
            format_name = image.format
            width, height = image.size
            if (
                format_name not in {"PNG", "JPEG"}
                or getattr(image, "is_animated", False)
                or not (1 <= width <= 4096 and 1 <= height <= 4096)
                or width * height > MAX_PNG_PIXELS
            ):
                raise ValueError("Choose a static PNG or JPEG of at most 4 Mi-pixels")
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            if format_name == "JPEG":
                frame = ImageOps.exif_transpose(image).convert("RGB")
                width, height = frame.size
                encoded = io.BytesIO()
                frame.save(encoded, format="PNG")
                data = encoded.getvalue()
    except (OSError, SyntaxError, Image.DecompressionBombError) as error:
        raise ValueError("Imported art could not be decoded as PNG or JPEG") from error
    if len(data) > MAX_PNG_BYTES:
        raise ValueError("Imported artwork exceeds 16 MiB as PNG")
    digest = hashlib.sha256(data).hexdigest()
    path = staged / f"{digest}.png"
    if not path.exists():
        path.write_bytes(data)
    return {
        "id": asset_id,
        "hash": digest,
        "ref": f"sha256:{digest}",
        "source_path": source_path,
        "source_name": Path(source_name).name if source_name else None,
        "source_sha256": source_digest,
        "format": "png",
        "width": width,
        "height": height,
        "bytes": len(data),
    }


def list_assets(directory: Path) -> JsonObject:
    """List the project's registered artwork and fonts with their content hashes."""
    project, _ = load_project(directory)
    return {
        "assets": sorted(project["imported_assets"].values(), key=lambda r: str(r["id"])),
        "fonts": sorted(project["imported_fonts"].values(), key=lambda r: str(r["id"])),
    }


def remove_asset(directory: Path, expected_revision: int, kind: str, asset_id: str) -> JsonObject:
    """Drop an artwork or font registration. The scene build checks its uses again."""
    if kind not in ("art", "font"):
        raise ValueError("Removal kind must be art or font")
    project, lyrics = load_project(directory)
    registry = project.setdefault("imported_assets" if kind == "art" else "imported_fonts", {})
    if asset_id not in registry:
        raise ValueError(f"No registered {kind} named {asset_id!r}")
    record = registry.pop(asset_id)
    result = _commit(directory, project, lyrics, expected_revision, f"remove_{kind}")
    return {**result, "removed": record}
