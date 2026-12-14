"""Package and verify an imported osu! mapset with a Beatwright storyboard."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import struct
import tempfile
import warnings
import zipfile
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from beatwright.model import JsonObject
from beatwright.project import _project_lock, _read_json, _reject_symlinks, media_path
from beatwright.targets.delivery import check_osu_sources, source_signature
from beatwright.targets.osu.set_budget import _check_name, file_digest, write_archive

_BLOCK_SIZE = 1024 * 1024
_LOCAL_HEADER = struct.Struct("<4s5H3L2H")


@dataclass(frozen=True, slots=True)
class _File:
    path: Path
    version: os.stat_result
    sha256: str | None = None


@dataclass(frozen=True, slots=True)
class _Package:
    files: dict[str, _File]
    omitted: list[str]
    storyboard: str
    manifest: bytes
    signature: str


def _resolve(path: Path) -> Path:
    try:
        return path.resolve()
    except (OSError, RuntimeError) as error:
        raise ValueError(f"Cannot resolve path {path}: {error}") from error


def _mapset(directory: Path) -> Path:
    _reject_symlinks(directory)
    journal = directory / ".transaction.json"
    if journal.exists():
        raise ValueError("Project has an interrupted transaction. Complete it before packaging")
    project = _read_json(directory / "project.json")
    source = project.get("source")
    if isinstance(source, dict) and source.get("adapter") == "osu":
        value = source.get("source_path")
        if isinstance(value, str) and value:
            path = _resolve(media_path(value, directory))
            if path.suffix.lower() == ".osu" and path.is_file():
                return path.parent
    raise ValueError("Packaging requires a project imported from an available .osu beatmap")


def _output_path(output: Path, mapset: Path, delivery: Path) -> Path:
    if output.suffix.lower() != ".osz":
        raise ValueError("Package output must end in .osz")
    if output.exists(follow_symlinks=False):
        raise ValueError("Package output already exists. Choose a new filename")
    for parent in output.absolute().parents:
        if parent.exists(follow_symlinks=False):
            if not parent.is_dir():
                raise ValueError(f"Package output parent {parent} is not a directory")
            break
    output = _resolve(output)
    if (
        output.is_relative_to(mapset)
        or output.is_relative_to(delivery)
        or delivery.is_relative_to(output)
    ):
        raise ValueError("Package output must be outside the source mapset and delivery folder")
    return output


def _member_parts(name: str) -> list[str]:
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Unsafe archive member path {name!r}")
    for part in parts:
        _check_name(part)
    return parts


def _check_collisions(names: Iterable[str]) -> None:
    paths: dict[str, tuple[str, bool]] = {}
    for name in names:
        parts = _member_parts(name)
        for index in range(1, len(parts) + 1):
            prefix = "/".join(parts[:index])
            key = prefix.casefold()
            is_file = index == len(parts)
            prior = paths.get(key)
            if prior is not None and (prior != (prefix, False) or is_file):
                raise ValueError(
                    f"Archive has colliding filenames or folders at {prior[0]!r}, {name!r}"
                )
            paths[key] = (prefix, is_file)


def _source_files(
    mapset: Path, replace_source_storyboard: bool
) -> tuple[dict[str, _File], list[str]]:
    files: dict[str, _File] = {}
    omitted: list[str] = []
    pending = [mapset]
    while pending:
        for path in pending.pop().iterdir():
            name = path.relative_to(mapset).as_posix()
            version = path.lstat()
            if stat.S_ISDIR(version.st_mode):
                pending.append(path)
            elif not stat.S_ISREG(version.st_mode):
                raise ValueError(f"Source mapset contains a linked or special path at {path}")
            elif path.suffix.lower() == ".osb":
                if not replace_source_storyboard:
                    raise ValueError(
                        "Source mapset contains an .osb. Use replace_source_storyboard to omit it from the archive"
                    )
                omitted.append(name)
            else:
                files[name] = _File(path, version)
    if not any(name.lower().endswith(".osu") for name in files):
        raise ValueError("Source mapset contains no .osu beatmap")
    return files, sorted(omitted)


def _json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f"osu! delivery manifest contains a duplicate key {name!r}")
        result[name] = value
    return result


def _manifest_bytes(delivery: Path) -> bytes:
    path = delivery / "manifest.json"
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f"Expected a regular osu! delivery manifest at {path}")
    return path.read_bytes()


def _built_files(delivery: Path, manifest: JsonObject) -> tuple[dict[str, _File], str]:
    files: dict[str, _File] = {}
    for name, record in manifest["files"].items():
        parts = _member_parts(name)
        if not isinstance(record, dict):
            raise ValueError(f"Invalid osu! delivery file record for {name!r}")
        path = delivery / name
        if any(
            not stat.S_ISDIR((delivery.joinpath(*parts[:index])).lstat().st_mode)
            for index in range(1, len(parts))
        ):
            raise ValueError(f"Missing or linked delivery folder for {name}")
        version = path.lstat()
        if not stat.S_ISREG(version.st_mode):
            raise ValueError(f"Missing or linked delivery file {name}")
        digest = record.get("sha256")
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest)
        ):
            raise ValueError(f"Invalid osu! delivery SHA-256 for {name}")
        size = record.get("bytes", version.st_size)
        if type(size) is not int or size != version.st_size:
            raise ValueError(f"Delivery file changed since build at {name} (size mismatch)")
        files[name] = _File(path, version, digest)
    storyboards = [name for name in files if name.lower().endswith(".osb")]
    if len(storyboards) != 1:
        raise ValueError("Delivery must contain exactly one storyboard file")
    return files, storyboards[0]


def _package_inputs(
    directory: Path, delivery: Path, mapset: Path, replace_source_storyboard: bool
) -> _Package:
    manifest_bytes = _manifest_bytes(delivery)
    try:
        manifest = json.loads(manifest_bytes, object_pairs_hook=_json_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError(f"Invalid osu! delivery manifest: {error}") from error
    if (
        not isinstance(manifest, dict)
        or manifest.get("target") != "osu"
        or not isinstance(manifest.get("files"), dict)
    ):
        raise ValueError("Delivery is not a Beatwright osu! build")
    signature = source_signature(directory, _locked=True)
    check_osu_sources(manifest, signature, "packaging or checking")
    built, storyboard = _built_files(delivery, manifest)
    originals, omitted = _source_files(mapset, replace_source_storyboard)
    _check_collisions([*originals, *built])
    return _Package({**originals, **built}, omitted, storyboard, manifest_bytes, signature)


def _version(info: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _assert_current(directory: Path, delivery: Path, package: _Package) -> None:
    with _project_lock(directory):
        if (directory / ".transaction.json").exists() or source_signature(
            directory, _locked=True
        ) != package.signature:
            raise ValueError("Source changed during archive processing. Retry")
    if _manifest_bytes(delivery) != package.manifest:
        raise ValueError("Delivery manifest changed during archive processing. Retry")
    for name, entry in package.files.items():
        if _version(entry.version) != _version(entry.path.lstat()):
            raise ValueError(f"Archive input changed during processing at {name}")


def preflight_package(
    directory: Path,
    delivery: Path,
    output: Path,
    *,
    replace_source_storyboard: bool = False,
) -> None:
    """Check the archive destination and source mapset before a delivery build."""
    try:
        mapset = _mapset(_resolve(directory))
        _output_path(output, mapset, _resolve(delivery))
        originals, _ = _source_files(mapset, replace_source_storyboard)
        _check_collisions(originals)
    except OSError as error:
        raise ValueError(f"Cannot preflight osu! package: {error}") from error


def package_osu(
    directory: Path,
    delivery: Path,
    output: Path,
    replace_source_storyboard: bool = False,
) -> JsonObject:
    """Create a deterministic archive from the source mapset and verified delivery."""
    directory, delivery = _resolve(directory), _resolve(delivery)
    stage = None
    try:
        with _project_lock(directory):
            mapset = _mapset(directory)
            output = _output_path(output, mapset, delivery)
            package = _package_inputs(directory, delivery, mapset, replace_source_storyboard)
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            prefix=".beatwright-osz-", suffix=".tmp", dir=output.parent, delete=False
        ) as temporary:
            stage = Path(temporary.name)
        records = write_archive({name: entry.path for name, entry in package.files.items()}, stage)
        for name, entry in package.files.items():
            if entry.sha256 is not None and records[name][2] != entry.sha256:
                raise ValueError(f"Delivery file changed since build at {name}")
        size, digest = stage.stat().st_size, file_digest(stage)
        _assert_current(directory, delivery, package)
        os.link(stage, output)
    except FileExistsError as error:
        raise ValueError("Package output already exists. Choose a new filename") from error
    except OSError as error:
        raise ValueError(f"Cannot package osu! archive: {error}") from error
    finally:
        if stage is not None:
            stage.unlink(missing_ok=True)
    return {
        "output": str(output),
        "bytes": size,
        "files": len(package.files),
        "source_storyboards_omitted": package.omitted,
        "sha256": digest,
    }


def _archive_members(archive: zipfile.ZipFile, expected: dict[str, _File]) -> list[zipfile.ZipInfo]:
    members = archive.infolist()
    names: set[str] = set()
    offsets: set[int] = set()
    for member in members:
        name = member.orig_filename
        _member_parts(name)
        if name in names:
            raise ValueError(f"Duplicate archive member {name!r}")
        if name != member.filename or member.header_offset in offsets:
            raise ValueError(f"Aliased archive member {name!r}")
        names.add(name)
        offsets.add(member.header_offset)
        mode = stat.S_IFMT(member.external_attr >> 16)
        if mode not in (0, stat.S_IFREG) or member.external_attr & 0x10:
            raise ValueError(f"Archive member must be a regular file (got {name!r})")
        if member.compress_type == zipfile.ZIP_STORED and member.compress_size != member.file_size:
            raise ValueError(f"Corrupt stored archive member {name!r}")
    _check_collisions(member.orig_filename for member in members)
    if extra := names - expected.keys():
        raise ValueError(f"Unexpected archive member {min(extra)!r}")
    if missing := expected.keys() - names:
        raise ValueError(f"Missing archive member {min(missing)!r}")
    return members


def _verify_member(archive: zipfile.ZipFile, member: zipfile.ZipInfo, entry: _File) -> None:
    name = member.filename
    if member.file_size != entry.version.st_size:
        raise ValueError(f"Archive member size mismatch for {name!r}")
    digest = hashlib.sha256() if entry.sha256 is not None else None
    try:
        with archive.open(member) as packed, entry.path.open("rb") as current:
            remaining = member.file_size
            while chunk := packed.read(_BLOCK_SIZE):
                if chunk != current.read(len(chunk)):
                    raise ValueError(f"Archive member differs from current file at {name!r}")
                if digest is not None:
                    digest.update(chunk)
                remaining -= len(chunk)
            if remaining or current.read(1):
                raise ValueError(f"Archive member size mismatch for {name!r}")
    except (OSError, EOFError, RuntimeError, zipfile.BadZipFile, zlib.error) as error:
        raise ValueError(f"Cannot read archive member {name!r}: {error}") from error
    if digest is not None and digest.hexdigest() != entry.sha256:
        raise ValueError(f"Delivery file changed since build at {name}")


def _verify_zip(handle: BinaryIO, package: _Package) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)
        with zipfile.ZipFile(handle) as archive:
            for member in _archive_members(archive, package.files):
                _check_local_header(handle, member)
                _verify_member(archive, member, package.files[member.filename])


def _check_local_header(handle: BinaryIO, member: zipfile.ZipInfo) -> None:
    # ZipFile.open checks the local filename and CRC of the decoded bytes. Check
    # local metadata too so a reader using the local headers sees the same file.
    handle.seek(member.header_offset)
    data = handle.read(_LOCAL_HEADER.size)
    if len(data) != _LOCAL_HEADER.size:
        raise ValueError(f"Truncated local ZIP header for {member.filename!r}")
    magic, _, flags, method, _, _, crc, compressed, size, _, _ = _LOCAL_HEADER.unpack(data)
    if magic != b"PK\x03\x04" or flags != member.flag_bits or method != member.compress_type:
        raise ValueError(f"Corrupt local ZIP header for {member.filename!r}")
    # A data descriptor supplies these values after the payload. ZIP64 stores
    # sizes that do not fit in this header in its extra field.
    if not flags & 8 and (
        crc != member.CRC
        or compressed not in (member.compress_size, 0xFFFFFFFF)
        or size not in (member.file_size, 0xFFFFFFFF)
    ):
        raise ValueError(f"Corrupt local ZIP sizes or CRC for {member.filename!r}")


def check_archive(
    directory: Path,
    delivery: Path,
    archive: Path,
    *,
    replace_source_storyboard: bool = False,
) -> JsonObject:
    """Verify that an existing .osz contains the current mapset and osu! delivery bytes."""
    if archive.suffix.lower() != ".osz":
        raise ValueError("Archive path must end in .osz")
    directory, delivery, archive = (_resolve(path) for path in (directory, delivery, archive))
    try:
        version = archive.stat()
        if not stat.S_ISREG(version.st_mode):
            raise ValueError(f"Expected a regular .osz archive at {archive}")
        with _project_lock(directory):
            mapset = _mapset(directory)
            package = _package_inputs(directory, delivery, mapset, replace_source_storyboard)
        with archive.open("rb") as handle:
            _verify_zip(handle, package)
            handle.seek(0)
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
            if _version(os.fstat(handle.fileno())) != _version(version):
                raise ValueError("Archive changed during verification. Retry")
        _assert_current(directory, delivery, package)
        if _version(archive.stat()) != _version(version):
            raise ValueError("Archive changed during verification. Retry")
    except (
        OSError,
        EOFError,
        RuntimeError,
        UnicodeError,
        UserWarning,
        zipfile.BadZipFile,
        zlib.error,
    ) as error:
        raise ValueError(f"Cannot verify osu! archive {archive}: {error}") from error
    return {
        "archive": str(archive),
        "verified": True,
        "bytes": version.st_size,
        "files": len(package.files),
        "sha256": digest,
        "storyboard_sha256": package.files[package.storyboard].sha256,
        "source_storyboards_omitted": package.omitted,
    }
