"""Initialize a project from a beatmap, with read-only access to the source files."""

from __future__ import annotations

import csv
import hashlib
import os
import re
import shutil
import sys
import zipfile
from contextlib import ExitStack
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Self, TypedDict

from beatwright.adapters import ImportedTimeline
from beatwright.imports.capture import Capture
from beatwright.imports.rhythm import _orbit_starter, native_rulesets, read_capture
from beatwright.model import JsonObject
from beatwright.project.clock import TempoChange, rational

_MAX_BEATMAP_BYTES = 8 * 1024 * 1024
_MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
_NUMERIC = re.compile(r"[+-]?\d{1,15}(?:\.\d{1,18})?")
_INTEGER = re.compile(r"[+-]?\d{1,12}")


class _Difficulty(TypedDict):
    name: str
    path: str


def _numeric(text: str, field: str) -> Fraction:
    """Parse one bounded timing-point number without accepting an exponent."""
    value = text.strip()
    if _NUMERIC.fullmatch(value) is None:
        raise ValueError(f"Invalid {field} in timing point with value {text!r}")
    return rational(value)


class MapsetListing(TypedDict):
    """Display name, directory, and difficulty paths for one song folder."""

    name: str
    path: str
    difficulties: list[_Difficulty]


def _relative_file(base: Path, name: str) -> Path | None:
    if not name:
        return None
    candidate = (base / name.strip().strip('"')).resolve()
    return candidate if candidate.is_file() and candidate.is_relative_to(base.resolve()) else None


def _sections(payload: bytes) -> dict[str, list[str]]:
    try:
        lines = payload.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        lines = payload.decode("cp1252").splitlines()
    section = ""
    sections: dict[str, list[str]] = {}
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            sections.setdefault(section, [])
        elif section:
            sections[section].append(line)
    return sections


def _keys(sections: dict[str, list[str]], name: str) -> dict[str, str]:
    return {
        k.strip(): v.strip()
        for line in sections.get(name, [])
        if ":" in line
        for k, v in [line.split(":", 1)]
    }


def _timing_points(sections: dict[str, list[str]]) -> list[TempoChange]:
    tempo: list[TempoChange] = []
    for line in sections.get("TimingPoints", []):
        fields = line.split(",")
        if len(fields) < 2:
            continue
        # Only uninherited timing points define the beat grid.
        if len(fields) > 6 and fields[6].strip() == "0":
            continue
        beat_ms = _numeric(fields[1], "beat length")
        if beat_ms <= 0:
            continue
        meter = _numeric(fields[2], "meter") if len(fields) > 2 else Fraction(4)
        if meter.denominator != 1:
            raise ValueError(f"Invalid meter in timing point with value {fields[2]!r}")
        tempo.append(TempoChange(_numeric(fields[0], "offset"), beat_ms, int(meter), 4))
    if not tempo:
        raise ValueError("The beatmap has no musical timing points")
    return tempo


def read_beatmap(path: Path) -> ImportedTimeline:
    """Read musical anchors, bookmarks, and local media from an osu! difficulty."""
    path = path.resolve()
    with path.open("rb") as stream:
        payload = stream.read(_MAX_BEATMAP_BYTES + 1)
    if len(payload) > _MAX_BEATMAP_BYTES:
        raise ValueError(f"The beatmap exceeds {_MAX_BEATMAP_BYTES} bytes")
    sections = _sections(payload)
    general = _keys(sections, "General")
    editor = _keys(sections, "Editor")
    metadata = _keys(sections, "Metadata")
    tempo = _timing_points(sections)
    background = None
    background_filename = None
    for line in sections.get("Events", []):
        try:
            fields = next(csv.reader([line]))
        except csv.Error:
            continue
        if len(fields) >= 3 and fields[0] in ("0", "Background"):
            background_filename = fields[2]
            background = _relative_file(path.parent, fields[2])
            break
    title = " - ".join(filter(None, (metadata.get("Artist"), metadata.get("Title")))) or path.stem
    markers = [
        int(value)
        for value in editor.get("Bookmarks", "").split(",")
        if _INTEGER.fullmatch(value.strip())
    ]
    return ImportedTimeline(
        title,
        _relative_file(path.parent, general.get("AudioFilename", "")),
        background,
        tempo,
        markers,
        {
            "adapter": "osu",
            "source_path": str(path),
            "artist": metadata.get("Artist", ""),
            "title": metadata.get("Title", ""),
            "creator": metadata.get("Creator", ""),
            "difficulty": metadata.get("Version", ""),
            "background_filename": background_filename,
            "audio_lead_in_ms": int(general.get("AudioLeadIn", "0")),
        },
    )


def list_difficulties(source: Path) -> JsonObject:
    """Return the same relative names the importer accepts, without extracting media."""
    source = source.expanduser().resolve()
    if not source.is_file():
        raise ValueError(f"Beatmap does not exist at {source}")
    archived = zipfile.is_zipfile(source)
    if archived:
        with zipfile.ZipFile(source) as archive:
            members = [
                path.as_posix()
                for info in archive.infolist()
                if not info.is_dir() and (path := _member(info)).suffix == ".osu"
            ]
        members.sort(key=PurePosixPath)
        if not members:
            raise ValueError("The archive has no .osu difficulty")
        if len(members) != len(set(members)):
            raise ValueError("Duplicate archive difficulty")
    elif source.suffix.lower() == ".osu":
        members = [source.name]
    else:
        raise ValueError("Expected an .osu difficulty or .osz archive")
    return {"members": members, "default": members[0], "archived": archived}


def _member(info: zipfile.ZipInfo) -> PurePosixPath:
    name = PurePosixPath(info.filename.replace("\\", "/"))
    if not name.parts or name.is_absolute() or ".." in name.parts or ":" in name.parts[0]:
        raise ValueError(f"Archive member {info.filename} escapes the archive")
    return name


def _audio_name(name: str) -> str:
    if (
        not name
        or any(char in name for char in "/\\:\0")
        or Path(name).suffix.lower() not in {".mp3", ".ogg", ".wav"}
    ):
        raise ValueError("Expected an MP3, Ogg or WAV file beside the difficulty")
    return name


@dataclass(frozen=True, repr=False)
class MapsetMedia:
    """Call `media.write_to(directory)` to save `beatmap.osu` and return the audio path.

    The recording keeps its original filename beside the difficulty. Neither
    file can overwrite an existing one. The tempo excludes inherited points.
    """

    difficulty: bytes
    audio_filename: str
    audio: bytes
    tempo: list[TempoChange]

    def write_to(self: Self, directory: Path) -> Path:
        """Save beatmap.osu and its recording without replacing files. Return the audio path."""
        audio = directory / _audio_name(self.audio_filename)
        beatmap = directory / "beatmap.osu"
        directory.mkdir(parents=True, exist_ok=True)
        with ExitStack() as rollback:
            for path, data in ((beatmap, self.difficulty), (audio, self.audio)):
                with path.open("xb") as target:
                    rollback.callback(path.unlink, missing_ok=True)
                    target.write(data)
            rollback.pop_all()
        return audio


def read_mapset_media(
    source: Path,
    *,
    beatmap_id: int,
    audio_bytes: int | None = None,
    audio_sha256: str | None = None,
) -> MapsetMedia:
    """Read a difficulty by BeatmapID and its recording from an .osz archive.

    The optional byte count and SHA-256 digest let a project require a specific recording.
    """
    selected: tuple[PurePosixPath, bytes, dict[str, list[str]]] | None = None
    with zipfile.ZipFile(source) as archive:
        entries = [(_member(entry), entry) for entry in archive.infolist() if not entry.is_dir()]
        total = 0
        for name, entry in entries:
            if name.suffix.casefold() != ".osu":
                continue
            total += entry.file_size
            if entry.file_size > _MAX_BEATMAP_BYTES or total > _MAX_ARCHIVE_BYTES:
                raise ValueError(f"{name} exceeds the beatmap byte budget")
            raw = archive.read(entry)
            sections = _sections(raw)
            if _keys(sections, "Metadata").get("BeatmapID") != str(beatmap_id):
                continue
            if selected is not None:
                raise ValueError(f"More than one difficulty has BeatmapID {beatmap_id}")
            selected = name, raw, sections
        if selected is None:
            raise ValueError(f"Use the original .osz containing BeatmapID {beatmap_id}")
        name, raw, sections = selected
        filename = _audio_name(_keys(sections, "General").get("AudioFilename", "").strip('"'))
        wanted = (name.parent / filename).as_posix().casefold()
        matches = [info for path, info in entries if path.as_posix().casefold() == wanted]
        if len(matches) != 1:
            raise ValueError(f"Expected one copy of {filename} beside {name}")
        if audio_bytes is not None and matches[0].file_size != audio_bytes:
            raise ValueError(f"Use the original .osz containing the {audio_bytes}-byte {filename}")
        if total + matches[0].file_size > _MAX_ARCHIVE_BYTES:
            raise ValueError(f"{filename} exceeds the archive byte budget")
        tempo = _timing_points(sections)
        audio = archive.read(matches[0])
        if audio_sha256 is not None and hashlib.sha256(audio).hexdigest() != audio_sha256:
            raise ValueError(
                "The soundtrack differs from the recording this storyboard was timed to"
            )
        return MapsetMedia(raw, filename, audio, tempo)


def _extract_archive(source: Path, destination: Path, difficulty: str | None) -> Path:
    """Extract an .osz archive without escaping the destination, then pick a difficulty."""
    total = 0
    with zipfile.ZipFile(source) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = _member(info)
            total += info.file_size
            if total > _MAX_ARCHIVE_BYTES:
                raise ValueError(f"The archive exceeds {_MAX_ARCHIVE_BYTES} bytes")
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                raise ValueError(f"Duplicate archive member {info.filename}")
            with archive.open(info) as source_stream, target.open("xb") as target_stream:
                shutil.copyfileobj(source_stream, target_stream)
    difficulties = sorted(destination.rglob("*.osu"))
    if not difficulties:
        raise ValueError("The archive has no .osu difficulty")
    if difficulty is None:
        return difficulties[0]
    for path in difficulties:
        if path.relative_to(destination).as_posix() == difficulty:
            return path
    choices = ", ".join(p.relative_to(destination).as_posix() for p in difficulties[:12])
    raise ValueError(f"No difficulty {difficulty!r} in archive. Choose from {choices}")


def _select(source: Path, destination: Path, difficulty: str | None) -> Path:
    if not source.is_file():
        raise ValueError(f"Beatmap does not exist at {source}")
    if zipfile.is_zipfile(source):
        return _extract_archive(source, destination, difficulty)
    if difficulty is not None:
        raise ValueError("--difficulty requires an .osz archive")
    return source


def capture_map(
    source: Path,
    start_ms: int,
    end_ms: int,
    *,
    difficulty: str | None = None,
    ruleset: str | None = None,
) -> Capture:
    """Read one native difficulty and remember the exact archive member."""
    with TemporaryDirectory(prefix="beatwright-rhythm-") as temporary:
        source = source.expanduser().resolve()
        path = _select(source, Path(temporary), difficulty)
        result = read_capture(path, start_ms, end_ms, ruleset=ruleset)
        return (
            result
            if path == source
            else replace(result, member=path.relative_to(temporary).as_posix())
        )


def rhythm_report(
    source: Path,
    start_ms: int,
    end_ms: int,
    difficulty: str | None = None,
    *,
    ruleset: str | None = None,
) -> JsonObject:
    """Inspect one phrase without creating a project or executing scene code."""
    capture = capture_map(source, start_ms, end_ms, difficulty=difficulty, ruleset=ruleset)
    phrase = capture.phrase
    times = phrase.attack_times
    spec = next(r for r in native_rulesets() if r["ruleset"] == phrase.ruleset)
    return {
        "difficulty": capture.member or source.expanduser().resolve().name,
        "capture": capture.metadata(),
        "phrase": phrase.to_data(),
        "pulses": {
            "count": len(times),
            "first_ms": times[0] if times else None,
            "last_ms": times[-1] if times else None,
            "last_fade_room_ms": end_ms - times[-1] if times else None,
            "fractional": sum(time != int(time) for time in times),
        },
        "counts": {
            "attacks": len(phrase.attacks),
            "chords": len(phrase.chords),
            "sustains": len(phrase.sustains),
            "releases": len(phrase.releases),
            **({"subdivisions": len(phrase.subdivisions)} if spec["subdivisions"] else {}),
        },
    }


def init_from_osu(
    directory: Path,
    source: Path,
    name: str | None = None,
    *,
    template: str = "scene",
    difficulty: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    ruleset: str | None = None,
) -> JsonObject:
    """Create a project from a .osu difficulty or an .osz archive."""
    from beatwright.project import (
        init_project,
        load_project,
        relink_audio,
        relink_background,
        relink_source,
    )
    from beatwright.project.templates import setup_phrase

    source = source.expanduser().resolve()
    with TemporaryDirectory(prefix="beatwright-osz-") as temporary:
        beatmap = _select(source, Path(temporary), difficulty)
        archived = beatmap != source
        imported = read_beatmap(beatmap)
        capture = None
        starter = template
        if (
            template in ("map-rhythm", "orbit")
            or start_ms is not None
            or end_ms is not None
            or ruleset is not None
        ):
            if start_ms is None or end_ms is None or not 0 <= start_ms < end_ms <= 2_147_483_647:
                raise ValueError(
                    "A phrase requires 0 <= --start-ms < --end-ms <= 2147483647 in song milliseconds"
                )
            capture = read_capture(beatmap, start_ms, end_ms, ruleset=ruleset)
            if archived:
                capture = replace(capture, member=beatmap.relative_to(temporary).as_posix())
            if template == "orbit":
                starter = _orbit_starter(capture.phrase)
        project_root = directory.expanduser().resolve()
        if not archived and (
            project_root.is_relative_to(source.parent) or source.parent.is_relative_to(project_root)
        ):
            raise ValueError(
                "Choose a project folder outside the source mapset before importing a loose .osu"
            )
        project = init_project(
            directory,
            name or imported.title,
            imported=imported,
            scaffold=True,
            template=starter,
        )
        revision = project["revision"]
        if archived:
            mapset = directory / "sources" / "mapset"
            shutil.copytree(Path(temporary), mapset)
            beatmap = mapset / beatmap.relative_to(temporary)
            revision = int(relink_source(directory, revision, beatmap)["revision"])
        media = directory / "media"
        media.mkdir()
        if imported.audio_path:
            audio = media / imported.audio_path.name
            shutil.copy2(imported.audio_path, audio)
            revision = int(relink_audio(directory, revision, audio)["revision"])
        if imported.background_path:
            background = media / imported.background_path.name
            shutil.copy2(imported.background_path, background)
            revision = int(relink_background(directory, revision, background)["revision"])
        if capture is not None:
            setup_phrase(directory, revision, capture.to_data(), orbit=template == "orbit")
        # Use the revision returned by media relinking for the next project edit.
        return load_project(directory)[0]


def _wine_prefixes(home: Path) -> list[Path]:
    locations = [home / ".wine"]
    if os.environ.get("WINEPREFIX"):
        locations.insert(0, Path(os.environ["WINEPREFIX"]).expanduser())
    return list(dict.fromkeys(path.resolve() for path in locations if path.is_dir()))


def _configured_paths(install: Path, value: str, prefixes: list[Path]) -> list[Path]:
    value = os.path.expandvars(value.strip().strip('"').strip("'"))
    if not value:
        return []
    if os.name != "nt" and re.match(r"^[a-zA-Z]:[\\/]", value):
        drive = value[0].lower()
        relative = value[3:].replace("\\", "/")
        roots = [prefix / "dosdevices" / f"{drive}:" for prefix in prefixes]
        if drive == "c":
            roots.extend(prefix / "drive_c" for prefix in prefixes)
        return [(root / relative).resolve() for root in roots if root.is_dir()]
    path = Path(value if os.name == "nt" else value.replace("\\", "/")).expanduser()
    return [(path if path.is_absolute() else install / path).resolve()]


def discover_song_folders() -> list[Path]:
    """Find song directories from known osu! stable installs and configuration."""
    home = Path.home()
    prefixes = _wine_prefixes(home) if os.name != "nt" else []
    candidates = [
        home / "osu!" / "Songs",
        home / ".osu" / "Songs",
        home / ".local" / "share" / "osu-wine" / "Songs",
        home / ".local" / "share" / "osu-winello" / "Songs",
    ]
    for prefix in prefixes:
        drive = prefix / "drive_c"
        for location in ("osu!", "Program Files/osu!", "Program Files (x86)/osu!"):
            candidates.append(drive / location / "Songs")
        users = drive / "users"
        if users.is_dir():
            candidates.extend(users.glob("*/AppData/Local/osu!/Songs"))
    if os.environ.get("XDG_DATA_HOME"):
        candidates.append(Path(os.environ["XDG_DATA_HOME"]) / "osu-wine" / "Songs")
    for key in ("LOCALAPPDATA", "APPDATA"):
        if os.environ.get(key):
            candidates.append(Path(os.environ[key]) / "osu!" / "Songs")
    if sys.platform == "win32":
        import winreg

        registry_locations = [
            (winreg.HKEY_CURRENT_USER, r"Software\osu!", "path"),
            (winreg.HKEY_LOCAL_MACHINE, r"Software\osu!", "path"),
            (
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\App Paths\osu!.exe",
                "",
            ),
            (
                winreg.HKEY_LOCAL_MACHINE,
                r"Software\Microsoft\Windows\CurrentVersion\App Paths\osu!.exe",
                "",
            ),
            (
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\App Paths\osu!.exe",
                "Path",
            ),
            (
                winreg.HKEY_LOCAL_MACHINE,
                r"Software\Microsoft\Windows\CurrentVersion\App Paths\osu!.exe",
                "Path",
            ),
        ]
        for hive, key_name, value_name in registry_locations:
            try:
                with winreg.OpenKey(hive, key_name) as key:
                    value, _ = winreg.QueryValueEx(key, value_name)
            except OSError:
                continue
            installed = Path(os.path.expandvars(str(value).strip('"')))
            if installed.suffix.lower() == ".exe":
                installed = installed.parent
            candidates.append(installed / "Songs")
    if os.name != "nt":
        pointer_files = [
            home / ".osu" / "osupath",
            home / ".local" / "share" / "osu-wine" / "osupath",
            home / ".local" / "share" / "osu-winello" / "osupath",
            home / ".config" / "osu-wine" / "osupath",
        ]
        if os.environ.get("XDG_DATA_HOME"):
            pointer_files.append(Path(os.environ["XDG_DATA_HOME"]) / "osuconfig" / "osupath")
        for pointer in pointer_files:
            try:
                with pointer.open(encoding="utf-8-sig", errors="replace") as handle:
                    value = handle.readline(4096).strip()
            except OSError:
                continue
            for path in _configured_paths(pointer.parent, value, prefixes):
                if path.is_file() and path.suffix.lower() == ".exe":
                    path = path.parent
                candidates.append(path / "Songs")
    # Configuration files can override the installation's Songs directory.
    installs = {candidate.parent for candidate in candidates}
    for install in installs:
        for cfg in sorted(install.glob("osu!.*.cfg")):
            try:
                with cfg.open(encoding="utf-8-sig", errors="replace") as handle:
                    for line in handle:
                        key, separator, value = line.partition("=")
                        if (
                            separator
                            and key.strip().casefold() == "beatmapdirectory"
                            and value.strip()
                        ):
                            candidates.extend(_configured_paths(install, value, prefixes))
            except OSError:
                pass
    return list(dict.fromkeys(p.resolve() for p in candidates if p.is_dir()))


def list_mapsets(
    folder: Path, query: str = "", limit: int = 50, offset: int = 0
) -> list[MapsetListing]:
    """Page matching song folders and list their difficulty filenames."""
    if not folder.is_dir():
        raise ValueError("Song folder does not exist")
    matches: list[MapsetListing] = []
    for directory in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
        if not directory.is_dir() or query.lower() not in directory.name.lower():
            continue
        maps = sorted(directory.glob("*.osu"))
        if maps:
            matches.append(
                {
                    "name": directory.name,
                    "path": str(directory),
                    "difficulties": [{"name": p.stem, "path": str(p)} for p in maps],
                }
            )
        if len(matches) >= offset + limit:
            break
    return matches[offset : offset + limit]
