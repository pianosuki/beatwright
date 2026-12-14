"""Validate replacement of generated delivery folders."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from beatwright.model import JsonObject
from beatwright.project import media_path


def validate_output(directory: Path, output: Path, project: JsonObject, target: str) -> None:
    """Check that a delivery path cannot overwrite project or source media."""
    playback = target == "playback" and output == directory / "playback"
    if not playback and (
        output == directory
        or output in directory.parents
        or (output.is_relative_to(directory) and output.relative_to(directory).parts[0] != "build")
    ):
        raise ValueError("Output must be outside the project or inside its build/ directory")
    _validate_contents(directory, output, project, target)


def _validate_contents(directory: Path, output: Path, project: JsonObject, target: str) -> None:
    """Check both live outputs and the previous export in a recovery folder."""
    source = project.get("source", {}).get("source_path")
    if source and project["source"].get("adapter") == "osu":
        mapset = media_path(source, directory).resolve().parent
        if output.is_relative_to(mapset) or mapset.is_relative_to(output):
            raise ValueError("Output must not overlap the imported mapset")
    originals = [
        project.get("media", {}).get("audio_path"),
        project.get("media", {}).get("background_path"),
        source,
        *(item.get("source_path") for item in project.get("imported_assets", {}).values()),
        *(item.get("source_path") for item in project.get("imported_fonts", {}).values()),
    ]
    if any(
        path and media_path(path, directory).resolve().is_relative_to(output) for path in originals
    ):
        raise ValueError("Output contains imported source media")
    if output.is_symlink():
        raise ValueError("Output cannot be a symbolic link")
    if not output.exists():
        return
    manifest_path = output / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError("Output folder exists without a Beatwright manifest")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError("Invalid output manifest")
        if target == "playback":
            if manifest.get("schema") != "beatwright.playback.v1":
                raise ValueError("Output manifest belongs to a different delivery target")
            pages = manifest.get("pages")
            if not isinstance(pages, list):
                raise ValueError("Output manifest has no playback pages")
            page_files = {}
            for index, page in enumerate(pages):
                name = f"{index:04d}.bin"
                if not isinstance(page, dict) or page.get("file") != name:
                    raise ValueError("Invalid playback page in output manifest")
                page_files[name] = page
            files: object = page_files
        else:
            if manifest.get("target") != target:
                raise ValueError("Output manifest belongs to a different delivery target")
            files = (
                manifest.get("files")
                if target == "osu"
                else {"video.mp4": {"sha256": manifest.get("video_sha256")}}
            )
        if not isinstance(files, dict) or not files:
            raise ValueError("Output manifest has no generated files")
        for name, record in files.items():
            relative = Path(name)
            if relative.is_absolute() or ".." in relative.parts or "\\" in name:
                raise ValueError("Output manifest contains an unsafe filename")
            path = output / relative
            if not isinstance(record, dict) or not path.is_file():
                raise ValueError(f"Output is missing a generated file {name}")
            with path.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            if digest != record.get("sha256"):
                raise ValueError(f"Output file {name} was modified. Choose a new folder")
        allowed = {"manifest.json", *files}
        directories = {parent.as_posix() for name in files for parent in Path(name).parents}
        if target == "osu":
            directories.add("sb")
        for path in output.rglob("*"):
            name = path.relative_to(output).as_posix()
            if path.is_symlink() or (name not in (directories if path.is_dir() else allowed)):
                raise ValueError(f"Output contains an unrecognized file or path {name}")
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError) as error:
        raise ValueError(f"Cannot validate output manifest: {error}") from error


def _publication_directory(output: Path) -> Path:
    key = hashlib.sha256(os.fsencode(os.path.normcase(output))).hexdigest()[:24]
    return output.with_name(f".beatwright-publication-{key}")


def _manifest_sha256(output: Path) -> str:
    with (output / "manifest.json").open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _retire_publication(journal: Path) -> None:
    # Release the stable name before deleting data. A process stop during
    # disposable cleanup cannot leave the next publication half committed.
    with tempfile.TemporaryDirectory(prefix=".beatwright-published-", dir=journal.parent) as temp:
        os.replace(journal, Path(temp) / "retired")


def _recover_publication(
    directory: Path, output: Path, project: JsonObject, target: str, journal: Path
) -> None:
    if not journal.exists() and not journal.is_symlink():
        return
    marker = journal / "record.json"
    if journal.is_symlink() or marker.is_symlink() or not marker.is_file():
        raise ValueError(f"Unrecognized delivery recovery folder {journal}")
    with marker.open("rb") as source:
        payload = source.read(4097)
    if len(payload) > 4096:
        raise ValueError("Delivery recovery record exceeds 4 KiB")
    record = json.loads(payload)
    if (
        type(record) is not dict
        or set(record) != {"output", "project", "target", "manifest_sha256"}
        or record["output"] != output.name
        or record["project"] != project.get("id")
        or record["target"] != target
    ):
        raise ValueError("Delivery recovery belongs to a different output or project")
    if any(item.name not in {"record.json", "previous"} for item in journal.iterdir()):
        raise ValueError("Delivery recovery contains an unrecognized path")
    previous = journal / "previous"
    if previous.is_symlink():
        raise ValueError("Delivery recovery contains a linked previous output")
    if previous.exists():
        _validate_contents(directory, previous, project, target)
        if _manifest_sha256(previous) != record["manifest_sha256"]:
            raise ValueError("The saved delivery changed after publication began")
        if output.exists():
            validate_output(directory, output, project, target)
        else:
            os.replace(previous, output)
    elif not output.exists():
        raise ValueError("The previous delivery is missing from its recovery folder")
    _retire_publication(journal)


def preflight_output(directory: Path, output: Path, project: JsonObject, target: str) -> None:
    """Restore an interrupted generated-output replacement before work begins."""
    from beatwright.project import _locked_file

    journal = _publication_directory(output)
    if journal.exists() or journal.is_symlink():
        with _locked_file(journal.with_suffix(".lock")):
            validate_output(directory, output, project, target)
            _recover_publication(directory, output, project, target, journal)
    else:
        validate_output(directory, output, project, target)


def publish_output(
    directory: Path, output: Path, project: JsonObject, target: str, stage: Path
) -> None:
    """Install a staged delivery and leave enough information for process recovery."""
    from beatwright.project import _locked_file, _write_json

    journal = _publication_directory(output)
    with _locked_file(journal.with_suffix(".lock")):
        validate_output(directory, output, project, target)
        _recover_publication(directory, output, project, target, journal)
        if not output.exists():
            os.replace(stage, output)
            return
        with tempfile.TemporaryDirectory(prefix=".beatwright-pending-", dir=output.parent) as temp:
            pending = Path(temp)
            _write_json(
                pending / "record.json",
                {
                    "output": output.name,
                    "project": project.get("id"),
                    "target": target,
                    "manifest_sha256": _manifest_sha256(output),
                },
            )
            os.replace(pending, journal)
        os.replace(output, journal / "previous")
        try:
            os.replace(stage, output)
        except OSError:
            _recover_publication(directory, output, project, target, journal)
            raise
        _retire_publication(journal)


def check_osu_sources(manifest: JsonObject, signature: str, operation: str) -> None:
    """Explain a stale export using the same environment captured by the compiler."""
    if manifest.get("source_signature") == signature:
        return
    from beatwright.compiler.inputs import versions

    # Older and timeline-only manifests may have no compilation snapshot.
    try:
        installed = manifest["input_snapshot"]["manifest"]["versions"]["dependencies"]
    except KeyError, TypeError:
        installed = None
    if isinstance(installed, str) and installed != versions()["dependencies"]:
        raise ValueError(
            "Installed Python packages changed since this osu! build. "
            f"Restore the build environment or rebuild before {operation}."
        )
    raise ValueError(f"Source changed since this osu! build. Rebuild before {operation}.")


def source_signature(directory: Path, *, _locked: bool = False) -> str:
    """Identify the canonical revision and bytes of its delivery inputs."""
    from beatwright.compiler.inputs import capture_inputs, external_capture, external_roots
    from beatwright.model.encoding import encoded
    from beatwright.project import _load_unlocked, _project_lock
    from beatwright.project.scene_build import CodeBuildConfig

    if not _locked:
        with _project_lock(directory):
            return source_signature(directory, _locked=True)
    project, lyrics = _load_unlocked(directory.resolve())
    if "scene_build" in project:
        return capture_inputs(directory, materialize=False, _locked=True).signature
    roots, _ = external_roots(project, directory.resolve())
    references, _ = external_capture(roots, None, CodeBuildConfig.external_bytes)
    return hashlib.sha256(encoded([project, lyrics, references])).hexdigest()
