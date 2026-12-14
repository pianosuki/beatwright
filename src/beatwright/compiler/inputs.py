"""Capture project inputs and lease a filesystem copy for the scene worker."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.metadata
import json
import os
import stat
import sys
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal, NotRequired, Self, TypedDict, cast

from beatwright.compiler.snapshot import (
    CompilationSnapshot,
    SnapshotManifest,
    _FileVersion,
    _PathIndex,
    _redirect,
    _version,
)
from beatwright.model.encoding import encoded
from beatwright.project import (
    CapturedSources,
    MissingMedia,
    _load_unlocked,
    _project_lock,
    media_path,
)
from beatwright.project.scene_build import CodeBuildConfig, python_dependency_name

PYTHON_DEPENDENCY_ROOT = "media/python"


class _ExternalDirectory(TypedDict):
    path: str
    kind: Literal["directory"]
    origin: NotRequired[str]


class _ExternalFile(TypedDict):
    path: str
    kind: Literal["file"]
    origin: str
    sha256: str
    bytes: int


type _ExternalRecord = _ExternalDirectory | _ExternalFile
type _MetadataRecord = tuple[str, *_FileVersion] | tuple[str, str]
type MetadataToken = tuple[_MetadataRecord, ...]


class CaptureManifest(SnapshotManifest):
    """A source snapshot plus external inputs and the logical paths of media."""

    external: list[_ExternalRecord]
    media_mapping: dict[str, str]


def digest(path: Path) -> str:
    """Return the SHA-256 of a file without loading it into memory."""
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def python_source_identity() -> str:
    """Hash the Python package sources, excluding bytecode caches."""
    package = Path(__file__).parents[1]
    sources = {
        path.relative_to(package).as_posix(): digest(path)
        for path in package.rglob("*.py")
        if "__pycache__" not in path.relative_to(package).parts
    }
    return hashlib.sha256(encoded(sources)).hexdigest()


def native_source_identity() -> str:
    """Identify the verified engine without loading the Python extension."""
    from beatwright.runtime.engine import engine_bundle

    try:
        return engine_bundle().native_sha256
    except OSError, ValueError:
        # An author-only installation can inspect sources. A missing or
        # invalid engine cannot match a published native build.
        return "unavailable"


@lru_cache(maxsize=1)
def versions() -> dict[str, str]:
    """Identify the compiler sources, interpreter, and installed distributions."""
    dependencies = sorted(
        (item.metadata.get("Name", ""), item.version) for item in importlib.metadata.distributions()
    )
    return {
        "compiler": "beatwright.captured_scene_v1",
        "python": sys.version,
        "sources": python_source_identity(),
        "native_sha256": native_source_identity(),
        "dependencies": hashlib.sha256(encoded(dependencies)).hexdigest(),
    }


def external_roots(
    project: Mapping[str, object], directory: Path
) -> tuple[dict[str, Path], dict[str, str]]:
    """Resolve declared media and assign each input a path in the capture."""
    result: dict[str, Path] = {}
    mapping: dict[str, str] = {}
    source_fields = cast(Mapping[str, str | None], project.get("source", {}))
    source = source_fields.get("source_path")
    if source and source_fields.get("adapter") == "osu":
        try:
            file = media_path(source, directory).resolve(strict=True)
        except FileNotFoundError as error:
            raise MissingMedia("source", media_path(source, directory)) from error
        if not file.is_file():
            raise ValueError("Imported source beatmap must be an existing regular file")
        folder = file.parent
        # An archive can contain several song folders. Only the selected
        # difficulty's own folder belongs in the build snapshot.
        root = directory.resolve()
        managed = root / "sources" / "mapset"
        if root.is_relative_to(folder) or (
            folder.is_relative_to(root) and not folder.is_relative_to(managed)
        ):
            raise ValueError("Imported mapset must not overlap the Beatwright project")
        result["media/mapset"] = folder
        mapping["source"] = "media/mapset/" + file.name
    media = cast(Mapping[str, str | None], project.get("media", {}))
    for role in ("audio_path", "background_path"):
        value = media.get(role)
        if not value:
            continue
        try:
            path = media_path(value, directory).resolve(strict=True)
        except FileNotFoundError as error:
            raise MissingMedia(role, media_path(value, directory)) from error
        if not path.is_file():
            raise ValueError(f"Project {role} must be an existing regular file")
        if "media/mapset" in result and path.is_relative_to(result["media/mapset"]):
            mapping[role] = "media/mapset/" + path.relative_to(result["media/mapset"]).as_posix()
        else:
            logical = "media/" + role + path.suffix.lower()
            result[logical] = path
            mapping[role] = logical
    return result, mapping


def capture_audio(
    project: Mapping[str, object], directory: Path, lease: Path
) -> tuple[Path, str] | tuple[None, None]:
    """Copy declared audio into the lease and return its path and content hash."""
    media = cast(Mapping[str, str | None], project["media"])
    audio = media.get("audio_path")
    if not audio:
        return None, None
    source = media_path(audio, directory).resolve(strict=True)
    if not source.is_file():
        raise ValueError("Project audio must be a regular file")
    name = f"media/audio{source.suffix.lower()}"
    records, _ = external_capture({name: source}, lease, CodeBuildConfig.external_bytes)
    return lease / name, next(
        item["sha256"] for item in records if item["kind"] == "file" and item["path"] == name
    )


def _python_dependency_roots(directory: Path, config: CodeBuildConfig) -> dict[str, Path]:
    """Resolve explicit import artifacts without importing them."""
    roots: dict[str, Path] = {}
    for declaration in config.python_dependencies:
        path = directory / declaration
        name = python_dependency_name(path)
        if path.is_symlink():
            raise ValueError(f"Python dependency {path} must not be a symlink")
        try:
            source = path.resolve(strict=True)
        except FileNotFoundError as error:
            raise ValueError(f"Missing Python dependency {path}") from error
        if source.is_relative_to(directory) or directory.is_relative_to(source):
            raise ValueError(f"Python dependency {path} overlaps the project. Use source roots")
        if source.name == name:
            if not (source / "__init__.py").is_file():
                raise ValueError(f"Python dependency package {path} needs __init__.py")
        elif not source.is_file():
            raise ValueError(f"Python dependency {path} must be a module file")
        roots[f"{PYTHON_DEPENDENCY_ROOT}/{source.name}"] = source
    return roots


def external_capture(
    roots: Mapping[str, Path],
    target: Path | None,
    budget: int,
    *,
    skip_dependency_bytecode: bool = False,
) -> tuple[list[_ExternalRecord], int]:
    """Hash external inputs, optionally copy them, and return their total bytes."""
    records: dict[str, _ExternalRecord] = {}
    total = 0
    index = _PathIndex(10000, 64)
    skipped = 0

    def visit(source: Path, logical: str) -> None:
        nonlocal total, skipped
        index.add(logical)
        before = source.lstat()
        if _redirect(before):
            raise ValueError(f"External input {source} contains a link or junction")
        if stat.S_ISDIR(before.st_mode):
            records[logical] = {"path": logical, "kind": "directory", "origin": str(source)}
            if target:
                (target / logical).mkdir(parents=True, exist_ok=True)
            with os.scandir(source) as children:
                for child in children:
                    if (
                        skip_dependency_bytecode
                        and logical.startswith(PYTHON_DEPENDENCY_ROOT + "/")
                        and (child.name == "__pycache__" or child.name.endswith((".pyc", ".pyo")))
                    ):
                        skipped += 1
                        if skipped > index.max_entries:
                            raise ValueError(f"Too many Python bytecode entries at {source}")
                        continue
                    visit(source / child.name, logical + "/" + child.name)
            if _version(source.lstat()) != _version(before):
                raise ValueError(f"External directory {source} changed during capture")
            return
        if not stat.S_ISREG(before.st_mode):
            raise ValueError(f"External input {source} is not a regular file")
        if total + before.st_size > budget:
            raise ValueError(f"External inputs exceed {budget} byte budget at {source}")
        hasher, size = hashlib.sha256(), 0
        output = None
        try:
            if target:
                destination = target / logical
                destination.parent.mkdir(parents=True, exist_ok=True)
                output = destination.open("xb")
            flags = (
                os.O_RDONLY
                | getattr(os, "O_BINARY", 0)
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0)
            )
            with os.fdopen(os.open(source, flags), "rb") as handle:
                if _version(os.fstat(handle.fileno())) != _version(before):
                    raise ValueError(f"External input {source} changed before opening")
                while chunk := handle.read(1024 * 1024):
                    size += len(chunk)
                    if total + size > budget:
                        raise ValueError(f"External inputs exceed {budget} byte budget at {source}")
                    hasher.update(chunk)
                    if output:
                        output.write(chunk)
                if _version(os.fstat(handle.fileno())) != _version(before):
                    raise ValueError(f"External input {source} changed while reading")
            if _version(source.lstat()) != _version(before):
                raise ValueError(f"External input {source} was replaced while reading")
        finally:
            if output:
                output.close()
        total += size
        records[logical] = {
            "path": logical,
            "kind": "file",
            "origin": str(source),
            "sha256": hasher.hexdigest(),
            "bytes": size,
        }

    for logical, source in sorted(roots.items()):
        visit(source, logical)
    # Logical ancestors use the same portable namespace as native captured entries.
    for name in index.names.values():
        records.setdefault(name, {"path": name, "kind": "directory"})
    return sorted(records.values(), key=lambda item: item["path"]), total


@dataclass
class CapturedInputs:
    """A consistent project snapshot and the optional lease that owns its files."""

    original: Path
    snapshot: CompilationSnapshot
    config: CodeBuildConfig
    external: list[_ExternalRecord]
    media_mapping: dict[str, str]
    storage: tempfile.TemporaryDirectory[str] | None
    external_bytes: int
    materialized_signature: str | None = None

    @property
    def root(self: Self) -> Path:
        """Return the leased input directory for a materialized capture."""
        if self.storage is None:
            raise ValueError(
                "This operation requires a materialized build. This capture records input identity only"
            )
        return Path(self.storage.name) / "inputs"

    @property
    def signature(self: Self) -> str:
        """Return the identity of the inputs before path rebasing."""
        return self.snapshot.signature

    def manifest(self: Self) -> CaptureManifest:
        """Describe the capture and the logical paths assigned to its media."""
        return {
            **self.snapshot.manifest(),
            "external": self.external,
            "media_mapping": self.media_mapping,
        }

    def project_data(self: Self) -> tuple[dict[str, object], dict[str, object]]:
        """Read fresh project and lyric records and rebase media into the lease."""
        value = json.loads(self.snapshot.canonical_json)
        project: dict[str, object] = value["project"]
        lyrics: dict[str, object] = value["lyrics"]
        for role, logical in self.media_mapping.items():
            if role == "source":
                cast(dict[str, object], project["source"])["source_path"] = str(self.root / logical)
            else:
                cast(dict[str, object], project["media"])[role] = str(self.root / logical)
        return project, lyrics

    def verify_materialized(self: Self) -> None:
        """Reject a build if its scene changed a captured file or media item."""
        current = CompilationSnapshot.capture(
            self.root,
            roots=self.snapshot.roots,
            required_paths=self.snapshot.required_paths,
            canonical_inputs=json.loads(self.snapshot.canonical_json),
            versions=versions(),
            max_bytes=self.config.input_bytes,
            max_canonical_bytes=max(self.config.input_bytes, 1024 * 1024),
        )
        if current.signature != self.materialized_signature:
            raise ValueError(
                "Scene code modified captured inputs. Write generated data to ctx.output_dir"
            )
        media = self.root / "media"
        roots = {"media": media} if media.exists() or media.is_symlink() else {}
        observed, _ = external_capture(roots, None, self.config.external_bytes)
        expected = [{k: v for k, v in item.items() if k != "origin"} for item in self.external]
        actual = [{k: v for k, v in item.items() if k != "origin"} for item in observed]
        if actual != expected:
            raise ValueError(
                "Scene code modified captured media or Python dependencies. Use ctx.output_dir"
            )


def _cap(name: str, default: float) -> float:
    raw = os.environ.get(name)
    try:
        value = float(raw) if raw is not None else float(default)
    except ValueError as error:
        raise ValueError(f"{name} must be a positive number") from error
    if not value > 0:
        raise ValueError(f"{name} must be a positive number")
    return value


def operator_config(document: object) -> CodeBuildConfig:
    """Clamp project-declared build limits to the operator's hard caps."""
    config = CodeBuildConfig.parse(document)
    mib = 1024 * 1024
    return CodeBuildConfig(
        config.entries,
        config.roots,
        input_bytes=min(config.input_bytes, int(_cap("BEATWRIGHT_INPUT_MIB", 1024) * mib)),
        external_bytes=min(config.external_bytes, int(_cap("BEATWRIGHT_EXTERNAL_MIB", 4096) * mib)),
        leased_bytes=min(config.leased_bytes, int(_cap("BEATWRIGHT_LEASED_MIB", 8192) * mib)),
        timeout_seconds=min(config.timeout_seconds, _cap("BEATWRIGHT_TIMEOUT_SECONDS", 1800)),
        python_dependencies=config.python_dependencies,
    )


def capture_sources(directory: Path, *, _locked: bool = False) -> CapturedSources:
    """Capture the declared inputs and return the identity staleness compares."""
    inputs = capture_inputs(directory, materialize=False, _locked=_locked)
    return {"signature": inputs.signature, "manifest": dict(inputs.manifest())}


def capture_inputs(
    directory: Path, *, materialize: bool = True, _locked: bool = False
) -> CapturedInputs:
    """Capture the declared build inputs and optionally lease a copy for the worker."""
    directory = directory.resolve()
    storage = tempfile.TemporaryDirectory(prefix="beatwright-build-") if materialize else None
    try:
        with contextlib.nullcontext() if _locked else _project_lock(directory):
            project, lyrics = _load_unlocked(directory)
            config = operator_config(project.get("scene_build"))
            roots, mapping = external_roots(project, directory)
            roots.update(_python_dependency_roots(directory, config))
            target = Path(storage.name) / "inputs" if storage else None
            if target:
                target.mkdir()
            external, size = external_capture(
                roots, target, config.external_bytes, skip_dependency_bytecode=True
            )
            canonical = {
                "project": project,
                "lyrics": lyrics,
                "external": external,
                "media_mapping": mapping,
            }
            snapshot = CompilationSnapshot.capture(
                directory,
                roots=tuple(sorted(set(config.roots) | {"assets/imported"})),
                required_paths=("project.json", "lyrics.json", "uv.lock", "requirements.lock"),
                canonical_inputs=canonical,
                versions=versions(),
                max_bytes=config.input_bytes,
                max_canonical_bytes=max(config.input_bytes, 1024 * 1024),
            )
            files = {entry.path: entry for entry in snapshot.entries}
            project_bytes, lyrics_bytes = (
                files["project.json"].content,
                files["lyrics.json"].content,
            )
            if (
                project_bytes is None
                or lyrics_bytes is None
                or json.loads(project_bytes) != project
                or json.loads(lyrics_bytes) != lyrics
            ):
                raise ValueError("Canonical files changed during captured revision. Retry")
        result = CapturedInputs(directory, snapshot, config, external, mapping, storage, size)
        if target:
            # Materialize native files next to streamed external media, without rereading originals.
            for entry in snapshot.entries:
                path = target / entry.path
                if entry.kind == "directory":
                    path.mkdir(parents=True, exist_ok=True)
                elif entry.kind == "file":
                    path.parent.mkdir(parents=True, exist_ok=True)
                    assert entry.content is not None
                    path.write_bytes(entry.content)
            project, lyrics = result.project_data()
            (target / "project.json").write_bytes(encoded(project))
            (target / "lyrics.json").write_bytes(encoded(lyrics))
            frozen = CompilationSnapshot.capture(
                target,
                roots=snapshot.roots,
                required_paths=snapshot.required_paths,
                canonical_inputs=canonical,
                versions=versions(),
                max_bytes=config.input_bytes,
                max_canonical_bytes=max(config.input_bytes, 1024 * 1024),
            )
            result.materialized_signature = frozen.signature
        return result
    except BaseException:
        if storage:
            storage.cleanup()
        raise


def watch_inputs(
    directory: Path,
    previous_roots: Iterable[str] = (),
    previous_externals: Iterable[Path] = (),
) -> tuple[tuple[str, ...], tuple[Path, ...]]:
    """Find the declared paths to watch, retaining prior paths on read failure."""
    roots, externals = set(previous_roots), set(previous_externals)
    try:
        with (directory / "project.json").open("rb") as handle:
            project = json.loads(handle.read(1024 * 1024))
        externals = set()
        with contextlib.suppress(ValueError, TypeError):
            config = CodeBuildConfig.parse(project.get("scene_build"))
            roots = set(config.roots)
            for declaration in config.python_dependencies:
                path = directory / declaration
                externals.update((path, path.resolve()))
        source = project.get("source", {})
        values = [project.get("media", {}).get(role) for role in ("audio_path", "background_path")]
        if source.get("adapter") == "osu" and source.get("source_path"):
            path = media_path(source["source_path"], directory)
            values.append(str(path))
            # Never recursively watch a mapset overlapping the project/output tree.
            for parent in (path.parent, path.parent.resolve(), path.resolve().parent):
                physical = parent.resolve()
                if not (physical.is_relative_to(directory) or directory.is_relative_to(physical)):
                    externals.add(parent)
        for value in values:
            if isinstance(value, str) and value:
                path = media_path(value, directory)
                externals.update((path, path.resolve()))
    except OSError, ValueError, TypeError, AttributeError:
        pass
    return tuple(sorted(roots)), tuple(sorted(externals))


def metadata_token(
    directory: Path, roots: Iterable[str], externals: Iterable[Path]
) -> MetadataToken:
    """Bound the metadata scan used to detect changes. Publication and export compare content hashes."""
    pending = [
        (directory / name, name, 0)
        for name in sorted(
            set(roots)
            | {
                "project.json",
                "lyrics.json",
                ".transaction.json",
                "assets/imported",
                "uv.lock",
                "requirements.lock",
            }
        )
    ]
    pending.extend((path, "external:" + str(path), 0) for path in externals)
    result: list[_MetadataRecord] = []
    remaining = 25000
    while pending and remaining:
        path, label, depth = pending.pop()
        remaining -= 1
        try:
            info = path.lstat()
            result.append((label, *_version(info)))
            if stat.S_ISDIR(info.st_mode) and not _redirect(info):
                if depth >= 64:
                    result.append((label, "depth-budget"))
                    continue
                # Iteration itself is bounded, even for a single huge directory.
                with os.scandir(path) as children:
                    for child in children:
                        if len(pending) >= remaining:
                            result.append((label, "inventory-budget"))
                            break
                        pending.append((path / child.name, label + "/" + child.name, depth + 1))
        except OSError as error:
            result.append((label, type(error).__name__))
    if pending:
        result.append(("@metadata", "inventory-budget"))
    return tuple(sorted(result, key=lambda item: (item[0], repr(item[1:]))))
