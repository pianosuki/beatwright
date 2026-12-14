"""Content and metadata for a captured project."""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, Self, TypedDict, cast

from beatwright.model.paths import parts

if TYPE_CHECKING:
    from beatwright.model.context import DataValue

type _JsonValue = bool | int | float | str | list[_JsonValue] | dict[str, _JsonValue] | None
type _EntryKind = Literal["file", "directory", "absent"]
type _FileIdentity = tuple[int, int, int]
type _FileVersion = tuple[int, int, int, int, int, int]


class _EntryRecord(TypedDict):
    path: str
    kind: _EntryKind
    sha256: str | None
    bytes: int


class SnapshotManifest(TypedDict):
    """Canonical inputs, file records, and tool versions that identify a capture."""

    snapshot_version: int
    roots: list[str]
    required_paths: list[str]
    entries: list[_EntryRecord]
    canonical_inputs: _JsonValue
    versions: dict[str, str]


SNAPSHOT_VERSION = 2
_TRANSIENT = {errno.ENOENT, errno.ENOTDIR, errno.EISDIR, errno.ELOOP, errno.ESTALE}


class SnapshotCancelled(RuntimeError):
    """The build owner requested cancellation between capture operations."""


class _InputChanged(Exception):
    pass


class _PathIndex:
    """Validate component identities, even when only a descendant was declared."""

    def __init__(self: Self, max_entries: int, max_depth: int) -> None:
        self.names: dict[tuple[str, ...], str] = {}
        self.max_entries, self.max_depth = max_entries, max_depth

    def add(self: Self, name: str) -> None:
        components = parts(name)
        if len(components) > self.max_depth:
            raise ValueError(f"Snapshot path exceeds depth {self.max_depth}: {name}")
        for length in range(1, len(components) + 1):
            prefix = components[:length]
            spelling = "/".join(prefix)
            key = tuple(part.casefold() for part in prefix)
            previous = self.names.setdefault(key, spelling)
            if previous != spelling:
                raise ValueError(f"Snapshot case collision between {previous} and {spelling}")
            if len(self.names) > self.max_entries:
                raise ValueError(f"Snapshot exceeds {self.max_entries} entry budget at {name}")


def _declarations(names: Sequence[str]) -> tuple[str, ...]:
    if not isinstance(names, (tuple, list)):
        raise ValueError("Snapshot declarations must be a sequence of logical paths")
    for name in names:
        parts(name)
    return tuple(sorted(set(names)))


def _canonical(value: object, depth: int = 0) -> _JsonValue:
    if depth > 64:
        raise ValueError("Canonical inputs exceed 64 levels of nesting")
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise ValueError("Canonical input mappings require string keys")
        return {key: _canonical(item, depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(item, depth + 1) for item in value]
    if value is None or type(value) is str or type(value) is int or type(value) is bool:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    raise ValueError(f"Unsupported canonical input value of type {type(value).__name__}")


def _json_bytes(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _freeze(value: _JsonValue) -> DataValue:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _pairs(pairs: list[tuple[str, _JsonValue]]) -> dict[str, _JsonValue]:
    result: dict[str, _JsonValue] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate canonical input key {key}")
        result[key] = value
    return result


def _document(data: bytes) -> tuple[_JsonValue, bytes]:
    if type(data) is not bytes:
        raise ValueError("Canonical input documents must be UTF-8 bytes")
    value = _canonical(json.loads(data, object_pairs_hook=_pairs))
    return value, _json_bytes(value)


@dataclass(frozen=True)
class SnapshotEntry:
    """A logical path and the captured bytes if it names a regular file."""

    path: str
    kind: _EntryKind
    content: bytes | None = field(default=None, repr=False)
    digest: str | None = field(init=False)

    def __post_init__(self: Self) -> None:
        parts(self.path)
        if self.kind not in {"file", "directory", "absent"}:
            raise ValueError(f"Unknown snapshot entry kind {self.kind}")
        if (self.kind == "file" and type(self.content) is not bytes) or (
            self.kind != "file" and self.content is not None
        ):
            raise ValueError(f"Snapshot entry content does not match its kind at {self.path}")
        object.__setattr__(
            self,
            "digest",
            hashlib.sha256(self.content).hexdigest() if self.content is not None else None,
        )


def _validate_entries(
    entries: Sequence[SnapshotEntry], roots: Sequence[str], required: Sequence[str]
) -> None:
    depth = max((len(parts(item.path)) for item in entries), default=1)
    index = _PathIndex(
        sum(len(parts(item.path)) for item in entries)
        + sum(len(parts(name)) for name in (*roots, *required)),
        depth,
    )
    by_name: dict[str, SnapshotEntry] = {}
    for entry in entries:
        if not isinstance(entry, SnapshotEntry):
            raise ValueError("Snapshot manifests require typed entries")
        index.add(entry.path)
        if entry.path in by_name:
            raise ValueError(f"Duplicate snapshot entry for {entry.path}")
        by_name[entry.path] = entry
    for name in (*roots, *required):
        index.add(name)
        if name not in by_name:
            raise ValueError(f"Snapshot omits declared input {name}")
    for entry in entries:
        components = parts(entry.path)
        for length in range(1, len(components)):
            name = "/".join(components[:length])
            parent = by_name.get(name)
            if (
                parent is None
                or parent.kind == "file"
                or (parent.kind == "absent" and entry.kind != "absent")
            ):
                raise ValueError(
                    f"Snapshot has incompatible or missing ancestor {name}: {entry.path}"
                )
    if any(by_name[name].kind == "directory" for name in required):
        raise ValueError("Snapshot required file is a directory")


def _identity(info: os.stat_result) -> _FileIdentity:
    return info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode)


def _version(info: os.stat_result) -> _FileVersion:
    return *_identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _opened_matches(info: os.stat_result, opened: os.stat_result) -> bool:
    if os.name != "nt":
        return _version(info) == _version(opened)
    # Windows path stat can expose creation time as ctime while fstat exposes ChangeTime.
    # Compare the fields with the same meaning here. Below, each API supplies its own full
    # before/after version, including the descriptor's ChangeTime.
    if (
        _identity(info) != _identity(opened)
        or info.st_size != opened.st_size
        or info.st_mtime_ns != opened.st_mtime_ns
    ):
        return False
    birth = getattr(info, "st_birthtime_ns", None)
    opened_birth = getattr(opened, "st_birthtime_ns", None)
    return birth is None or opened_birth is None or birth == opened_birth


def _redirect(info: os.stat_result) -> bool:
    tags = {
        value
        for name in ("IO_REPARSE_TAG_SYMLINK", "IO_REPARSE_TAG_MOUNT_POINT")
        if (value := getattr(stat, name, None)) is not None
    }
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", None) in tags


def _ancestors(directory: Path, components: tuple[str, ...]) -> list[_FileIdentity]:
    result = []
    for length in range(1, len(components)):
        path = directory.joinpath(*components[:length])
        info = path.lstat()
        if _redirect(info):
            raise ValueError(
                f"Snapshot symlinks and junctions require explicit captured inputs for {path}"
            )
        if not stat.S_ISDIR(info.st_mode):
            raise _InputChanged()
        result.append(_identity(info))
    return result


def _file_bytes(directory: Path, name: str, info: os.stat_result, remaining: int) -> bytes:
    components = parts(name)
    before_parents = _ancestors(directory, components)
    path = directory / name
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or not _opened_matches(info, opened):
            raise _InputChanged()
        data = stream.read(remaining + 1)
        if _version(os.fstat(stream.fileno())) != _version(opened):
            raise _InputChanged()
    if (
        _version(path.lstat()) != _version(info)
        or _ancestors(directory, components) != before_parents
    ):
        raise _InputChanged()
    return data


@dataclass(frozen=True)
class CompilationSnapshot:
    """An immutable set of declared inputs captured for one compilation."""

    roots: tuple[str, ...]
    required_paths: tuple[str, ...]
    entries: tuple[SnapshotEntry, ...]
    canonical_json: bytes
    versions_json: bytes
    _inputs: DataValue = field(init=False, repr=False, compare=False)
    _manifest_json: bytes = field(init=False, repr=False, compare=False)
    _signature: str = field(init=False, repr=False, compare=False)

    def __post_init__(self: Self) -> None:
        if any(not isinstance(item, SnapshotEntry) for item in self.entries):
            raise ValueError("Snapshot manifests require typed entries")
        roots, required = _declarations(self.roots), _declarations(self.required_paths)
        entries = tuple(sorted(self.entries, key=lambda item: item.path))
        _validate_entries(entries, roots, required)
        inputs, canonical = _document(self.canonical_json)
        versions, version_data = _document(self.versions_json)
        if not isinstance(versions, dict) or not all(
            type(value) is str for value in versions.values()
        ):
            raise ValueError("Snapshot tool versions must be named strings")
        object.__setattr__(self, "roots", roots)
        object.__setattr__(self, "required_paths", required)
        object.__setattr__(self, "entries", entries)
        object.__setattr__(self, "canonical_json", canonical)
        object.__setattr__(self, "versions_json", version_data)
        object.__setattr__(self, "_inputs", _freeze(inputs))
        manifest = {
            "snapshot_version": SNAPSHOT_VERSION,
            "roots": list(roots),
            "required_paths": list(required),
            "entries": [
                {
                    "path": item.path,
                    "kind": item.kind,
                    "sha256": item.digest,
                    "bytes": len(item.content) if item.content is not None else 0,
                }
                for item in entries
            ],
            "canonical_inputs": inputs,
            "versions": versions,
        }
        serialized = _json_bytes(manifest)
        object.__setattr__(self, "_manifest_json", serialized)
        object.__setattr__(self, "_signature", hashlib.sha256(serialized).hexdigest())

    @classmethod
    def capture(
        cls: type[Self],
        directory: Path,
        *,
        roots: tuple[str, ...],
        required_paths: tuple[str, ...] = (),
        canonical_inputs: Mapping[str, object],
        versions: dict[str, str],
        max_bytes: int = 64 * 1024 * 1024,
        max_entries: int = 10000,
        max_depth: int = 64,
        max_canonical_bytes: int = 1024 * 1024,
        attempts: int = 3,
        cancelled: Callable[[], bool] | None = None,
    ) -> Self:
        """Capture two matching observations within the file and byte budgets.

        Raises:
            SnapshotCancelled: The caller cancelled the capture.
            ValueError: Inputs violate a limit or keep changing across retries.
        """
        limits = (max_bytes, max_entries, max_canonical_bytes)
        if (
            any(type(limit) is not int or limit < 0 for limit in limits)
            or type(attempts) is not int
            or attempts < 1
            or type(max_depth) is not int
            or max_depth < 1
        ):
            raise ValueError(
                "Snapshot budgets must be nonnegative. Attempts and depth must be positive"
            )
        directory = directory.resolve(strict=True)
        if not directory.is_dir():
            raise ValueError("Snapshot root must be a directory")
        roots, required = _declarations(roots), _declarations(required_paths)
        canonical, version_data = (
            _json_bytes(_canonical(canonical_inputs)),
            _json_bytes(_canonical(versions)),
        )
        if len(canonical) + len(version_data) > max_canonical_bytes:
            raise ValueError("Snapshot canonical inputs exceed their byte budget")

        def check_cancelled() -> None:
            if cancelled is not None and cancelled():
                raise SnapshotCancelled("Snapshot capture cancelled")

        def observe() -> tuple[SnapshotEntry, ...]:
            check_cancelled()
            index = _PathIndex(max_entries, max_depth)
            for name in (*roots, *required):
                index.add(name)
            pending = list(roots)
            visited = set()
            while pending:
                check_cancelled()
                name = pending.pop()
                if name in visited:
                    continue
                visited.add(name)
                path = directory / name
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                _ancestors(directory, parts(name))
                if _redirect(info):
                    raise ValueError(
                        f"Snapshot symlinks require explicit captured inputs for {name}"
                    )
                if stat.S_ISDIR(info.st_mode):
                    with os.scandir(path) as children:
                        for child in children:
                            check_cancelled()
                            logical = name + "/" + child.name
                            index.add(logical)
                            if child.is_symlink():
                                raise ValueError(
                                    f"Snapshot symlinks require explicit captured inputs for {logical}"
                                )
                            if child.is_dir(follow_symlinks=False):
                                pending.append(logical)
            result, total = [], 0
            seen: dict[str, SnapshotEntry] = {}
            for name in sorted(index.names.values()):
                check_cancelled()
                components = parts(name)
                for length in range(1, len(components)):
                    parent = seen.get("/".join(components[:length]))
                    if parent is not None and parent.kind == "file":
                        raise _InputChanged(
                            f"Snapshot file replaced an inventoried directory at {parent.path}"
                        )
                path = directory / name
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    entry = SnapshotEntry(name, "absent")
                else:
                    _ancestors(directory, components)
                    if _redirect(info):
                        raise ValueError(
                            f"Snapshot symlinks require explicit captured inputs for {name}"
                        )
                    if stat.S_ISDIR(info.st_mode):
                        entry = SnapshotEntry(name, "directory")
                    elif stat.S_ISREG(info.st_mode):
                        content = _file_bytes(directory, name, info, max_bytes - total)
                        total += len(content)
                        if total > max_bytes:
                            raise ValueError(f"Snapshot exceeds {max_bytes} byte budget at {name}")
                        entry = SnapshotEntry(name, "file", content)
                    else:
                        raise ValueError(
                            f"Snapshot input {name} must be a regular file or directory"
                        )
                result.append(entry)
                seen[name] = entry
            _validate_entries(result, roots, required)
            return tuple(result)

        for _ in range(attempts):
            try:
                first = observe()
                if first == observe():
                    result = cls(roots, required, first, canonical, version_data)
                    check_cancelled()
                    return result
            except _InputChanged:
                continue
            except OSError as error:
                if error.errno not in _TRANSIENT:
                    raise
        raise ValueError("Project inputs changed during snapshot capture. Retry the build")

    @property
    def inputs(self: Self) -> DataValue:
        """Return the immutable canonical input values used by the build."""
        return self._inputs

    def manifest(self: Self) -> SnapshotManifest:
        """Return a fresh copy of the manifest used to compute the signature."""
        return cast(SnapshotManifest, json.loads(self._manifest_json))

    @property
    def signature(self: Self) -> str:
        """Return the SHA-256 of the canonical manifest."""
        return self._signature

    def materialize(self: Self, directory: Path) -> None:
        """Write the captured files into a new build directory."""
        directory.mkdir(parents=True, exist_ok=False)
        for entry in self.entries:
            path = directory / entry.path
            if entry.kind == "directory":
                path.mkdir()
            elif entry.kind == "file":
                assert entry.content is not None
                path.write_bytes(entry.content)
