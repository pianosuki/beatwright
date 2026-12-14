"""Measure unpacked files and a deterministic OSZ as separate delivery budgets."""

from __future__ import annotations

import hashlib
import os
import stat
import tempfile
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from beatwright.targets.osu.stream import estimate_save

if TYPE_CHECKING:
    from beatwright.model import JsonObject

_MAX_ENTRIES = 16_384
_MAX_BYTES = 1024 * 1024 * 1024
_DEVICES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{prefix}{digit}" for prefix in ("COM", "LPT") for digit in "123456789¹²³"
}


@dataclass(frozen=True, slots=True)
class _Entry:
    path: Path
    size: int
    modified: int
    inode: int
    device: int
    changed: int


def _entry(path: Path, meta: os.stat_result) -> _Entry:
    return _Entry(path, meta.st_size, meta.st_mtime_ns, meta.st_ino, meta.st_dev, meta.st_ctime_ns)


def _check_name(name: str) -> None:
    if (
        name.endswith((".", " "))
        or name.partition(".")[0].rstrip().upper() in _DEVICES
        or any(c in '\\:<>"|?*' or ord(c) < 32 for c in name)
    ):
        raise ValueError(f"Unsafe mapset filename {name!r}")


def _scan(roots: tuple[Path, ...]) -> dict[str, _Entry]:
    entries = {}
    names: dict[str, str] = {}
    count = total = 0
    for root in roots:
        pending = [root]
        while pending:
            for path in pending.pop().iterdir():
                if path.name.startswith("."):
                    continue
                count += 1
                if count > _MAX_ENTRIES:
                    raise ValueError("Mapset exceeds 16384 entries")
                name = path.relative_to(root).as_posix()
                _check_name(path.name)
                if len(name.encode("utf-8")) > 1024:
                    raise ValueError("Mapset path exceeds 1024 bytes")
                status = path.lstat()
                key = name.casefold()
                if key in names and (
                    names[key] != name or key in entries or not stat.S_ISDIR(status.st_mode)
                ):
                    raise ValueError(f"Mapset name collision at {name!r}")
                names[key] = name
                if stat.S_ISDIR(status.st_mode):
                    pending.append(path)
                elif stat.S_ISREG(status.st_mode):
                    total += status.st_size
                    if total > _MAX_BYTES:
                        raise ValueError("Mapset exceeds 1 GiB of unpacked files")
                    entries[key] = _entry(path, status)
                else:
                    raise ValueError(f"Cannot archive linked or special file {name!r}")
    files = {names[key]: value for key, value in entries.items()}
    if not any(n.lower().endswith(".osu") and "/" not in n for n in files):
        raise ValueError("A mapset needs a top-level .osu file")
    if sum(n.lower().endswith(".osb") for n in files) > 1:
        raise ValueError("Use a clean mapset with at most one storyboard")
    return files


def file_digest(path: Path) -> str:
    """Hash a regular file in bounded blocks."""
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write_archive(files: dict[str, Path], target: Path) -> dict[str, tuple[int, int, str]]:
    """Stream a prechecked inventory to a temporary file. Return raw and DEFLATE lengths and hashes."""
    records = {}
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name, path in sorted(files.items()):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.compress_type = zipfile.ZIP_DEFLATED
            info.compress_level = 6
            info.external_attr = 0o100644 << 16
            digest = hashlib.sha256()
            with path.open("rb") as src:
                meta = os.fstat(src.fileno())
                if not stat.S_ISREG(meta.st_mode):
                    raise ValueError(f"Expected regular file {name!r}")
                info.file_size = meta.st_size
                with archive.open(info, "w") as out:
                    remaining = meta.st_size
                    while remaining:
                        chunk = src.read(min(remaining, 1024 * 1024))
                        if not chunk:
                            raise ValueError(f"Mapset changed during compression at {name!r}")
                        out.write(chunk)
                        digest.update(chunk)
                        remaining -= len(chunk)
                    if src.read(1) or _entry(path, os.fstat(src.fileno())) != _entry(path, meta):
                        raise ValueError(f"Mapset changed during compression at {name!r}")
            records[name] = (info.file_size, info.compress_size, digest.hexdigest())
    return records


def _category(name: str) -> str:
    ext = Path(name).suffix.lower()
    if ext == ".osu":
        return "maps"
    if ext == ".osb":
        return "storyboard"
    if ext in {".ogg", ".mp3", ".wav", ".flac"}:
        return "audio"
    if ext in {".jpg", ".jpeg", ".png", ".webp"}:
        return "sprites" if name.casefold().startswith("sb/") else "images"
    return "other"


def _measure(size: int, limit: int | None) -> JsonObject:
    return {
        "bytes": size,
        "limit_bytes": limit,
        "margin_bytes": None if limit is None else limit - size,
    }


def measure_set(
    mapset: Path,
    *,
    delivery: Path | None = None,
    output: Path | None = None,
    raw_limit: int | None = None,
    archive_limit: int | None = None,
    project_save: bool = False,
) -> JsonObject:
    """Measure a trusted staged mapset. Optionally include a separate sprite directory.

    No project or client runs. The caller supplies any budgets. An optional
    output must be a fresh file outside both input directories.
    """
    if any(type(n) is not int or n < 0 for n in (raw_limit, archive_limit) if n is not None):
        raise ValueError("Use nonnegative byte limits")
    paths = (mapset,) if delivery is None else (mapset, delivery)
    if any(p.is_symlink() for p in paths):
        raise ValueError("Mapset and delivery must be real directories")
    roots = tuple(p.resolve(strict=True) for p in paths)
    if any(a.is_relative_to(b) for i, a in enumerate(roots) for j, b in enumerate(roots) if i != j):
        raise ValueError("Use separate mapset and delivery directories")
    entries = _scan(roots)
    if delivery is not None:
        for name, item in entries.items():
            if item.path.is_relative_to(roots[1]) and not (
                ("/" not in name and name.lower().endswith(".osb"))
                or (name.casefold().startswith("sb/") and name.lower().endswith(".png"))
            ):
                raise ValueError(f"Unexpected file in the sprite delivery at {name!r}")
        if not any(
            item.path.parent == roots[1] and n.lower().endswith(".osb")
            for n, item in entries.items()
        ):
            raise ValueError("The delivery needs a top-level .osb")
    projection: JsonObject | None = None
    if project_save:
        board = next(
            (item.path for name, item in entries.items() if name.lower().endswith(".osb")), None
        )
        if board is None:
            raise ValueError("Save estimates need one original .osb file")
        projection = estimate_save(board)
    if output is not None:
        if output.suffix.lower() != ".osz" or output.exists() or output.is_symlink():
            raise ValueError("Choose a new .osz path")
        if any(output.resolve().is_relative_to(root) for root in roots):
            raise ValueError("Keep the OSZ outside the input directories")
        output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent if output else None) as folder:
        temp = Path(folder) / "measure.osz"
        inventory = write_archive({name: item.path for name, item in entries.items()}, temp)
        if _scan(roots) != entries:
            raise ValueError("Mapset changed during compression")
        size = temp.stat().st_size
        digest = file_digest(temp)
        if output is not None:
            os.link(temp, output)
    by_kind: dict[str, int] = defaultdict(int)
    # Pin names and contents separately from the local compressor version.
    content = hashlib.sha256(b"beatwright-set-v1\0")
    for name, (raw, _, sha) in sorted(inventory.items()):
        by_kind[_category(name)] += raw
        content.update(name.encode("utf-8") + b"\0")
        content.update(bytes.fromhex(sha))
    size_raw = sum(by_kind.values())
    if projection is not None:
        projected = size_raw - projection["source_bytes"] + projection["projected_bytes"]
        projection["raw"] = _measure(projected, raw_limit)
        projection["model"] = "stable_linear_v1"
    return {
        "content_sha256": content.hexdigest(),
        "save_projection": projection,
        "files": len(entries),
        "raw": _measure(size_raw, raw_limit),
        "archive": {
            **_measure(size, archive_limit),
            "sha256": digest,
            "path": str(output) if output else None,
        },
        "raw_by_kind": dict(by_kind),
        "fits": (raw_limit is None or size_raw <= raw_limit)
        and (archive_limit is None or size <= archive_limit),
        "members": {
            name: {"bytes": raw, "compressed_bytes": packed, "sha256": sha}
            for name, (raw, packed, sha) in inventory.items()
        },
    }
