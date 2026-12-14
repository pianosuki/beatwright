"""Isolated mapset archive delivery from an imported beatmap."""

import hashlib
import json
import stat
import zipfile
from io import TextIOWrapper
from pathlib import Path

import pytest

from beatwright.build import configure_scenes, export_osu, package_osu
from beatwright.compiler.inputs import versions
from beatwright.imports.beatmap import read_beatmap
from beatwright.project import init_project
from beatwright.targets.delivery import check_osu_sources, source_signature
from beatwright.targets.osu.package import check_archive, preflight_package


def test_stale_export_reports_changed_python_environment() -> None:
    old = {**versions(), "dependencies": "0" * 64}
    snapshot = {"manifest": {"versions": old}}
    manifest = {"source_signature": "before", "input_snapshot": snapshot}
    with pytest.raises(ValueError, match="Installed Python packages changed"):
        check_osu_sources(manifest, "after", "comparing")
    snapshot["manifest"]["versions"] = versions()
    with pytest.raises(ValueError, match="Source changed"):
        check_osu_sources(manifest, "after", "comparing")
    with pytest.raises(ValueError, match="Source changed"):
        check_osu_sources({"input_snapshot": None}, "after", "packaging")


def test_package_osu_is_deterministic_and_preserves_source(tmp_path: Path) -> None:
    mapset = tmp_path / "Songs" / "demo"
    mapset.mkdir(parents=True)
    osu = mapset / "Artist - Song [Normal].osu"
    osu.write_text(
        "osu file format v14\n[General]\nAudioFilename: audio.mp3\n"
        "[Metadata]\nTitle: Song\nArtist: Artist\nVersion: Normal\n"
        "[TimingPoints]\n0,500,4,2,1,100,1,0\n",
        encoding="utf-8",
    )
    (mapset / "audio.mp3").write_bytes(b"original audio bytes")
    project = tmp_path / "project"
    init_project(project, "", imported=read_beatmap(osu))
    (project / "scenes/main.py").write_text(
        "from beatwright.author import Scene\ndef build(ctx):\n    return Scene('main', ctx.canvas, ())\n"
    )
    configure_scenes(project, 0, ["scenes.main"])
    delivery = tmp_path / "delivery"
    export_osu(project, delivery, name="beatwright")
    source_bytes = {path.name: path.read_bytes() for path in mapset.iterdir()}

    first = package_osu(project, delivery, tmp_path / "one.osz")
    second = package_osu(project, delivery, tmp_path / "two.osz")
    assert first["sha256"] == second["sha256"]
    assert first["bytes"] == second["bytes"]
    assert check_archive(project, delivery, tmp_path / "one.osz")["sha256"] == first["sha256"]
    with zipfile.ZipFile(tmp_path / "one.osz") as archive:
        assert sorted(archive.namelist()) == [
            "Artist - Song [Normal].osu",
            "audio.mp3",
            "beatwright.osb",
        ]
        for name, content in source_bytes.items():
            assert archive.read(name) == content
        assert archive.read("beatwright.osb") == (delivery / "beatwright.osb").read_bytes()
    assert {path.name: path.read_bytes() for path in mapset.iterdir()} == source_bytes
    with pytest.raises(ValueError, match="already exists"):
        package_osu(project, delivery, tmp_path / "one.osz")
    with pytest.raises(ValueError, match="outside the source mapset"):
        package_osu(project, delivery, mapset / "bad.osz")

    (mapset / "original.osb").write_text("source storyboard")
    with pytest.raises(ValueError, match="Source changed"):
        package_osu(project, delivery, tmp_path / "stale.osz")
    export_osu(project, delivery, name="beatwright")
    with pytest.raises(ValueError, match="replace_source_storyboard"):
        package_osu(project, delivery, tmp_path / "conflict.osz")
    replaced = package_osu(project, delivery, tmp_path / "replacement.osz", True)
    assert replaced["source_storyboards_omitted"] == ["original.osb"]
    with pytest.raises(ValueError, match="replace_source_storyboard"):
        check_archive(project, delivery, tmp_path / "replacement.osz")
    assert check_archive(
        project, delivery, tmp_path / "replacement.osz", replace_source_storyboard=True
    )["source_storyboards_omitted"] == ["original.osb"]
    with zipfile.ZipFile(tmp_path / "replacement.osz") as archive:
        assert "original.osb" not in archive.namelist()
    assert (mapset / "original.osb").read_text() == "source storyboard"

    (delivery / "beatwright.osb").write_text("tampered")
    with pytest.raises(ValueError, match="Delivery file changed"):
        package_osu(project, delivery, tmp_path / "tampered.osz", True)
    assert not (tmp_path / "tampered.osz").exists()


def test_package_requires_imported_beatmap(tmp_path: Path) -> None:
    project = tmp_path / "project"
    init_project(project, "Manual")
    with pytest.raises(ValueError, match="imported"):
        package_osu(project, tmp_path / "delivery", tmp_path / "manual.osz")


@pytest.fixture
def archive_inputs(tmp_path: Path) -> tuple[Path, Path, Path]:
    mapset = tmp_path / "mapset"
    mapset.mkdir()
    osu = mapset / "demo.osu"
    osu.write_text(
        "osu file format v14\n[General]\nAudioFilename: audio.mp3\n"
        "[Metadata]\nTitle: Song\nArtist: Artist\nVersion: Normal\n"
        "[TimingPoints]\n0,500,4,2,1,100,1,0\n",
        encoding="utf-8",
    )
    (mapset / "audio.mp3").write_bytes(b"audio data")
    (mapset / "hitsounds").mkdir()
    (mapset / "hitsounds" / "click.wav").write_bytes(b"click")
    project = tmp_path / "project"
    init_project(project, "", imported=read_beatmap(osu))
    (project / "scenes" / "main.py").write_text("raise AssertionError('project Python ran')\n")
    configure_scenes(project, 0, ["scenes.main"])
    delivery = tmp_path / "delivery"
    (delivery / "sb").mkdir(parents=True)
    storyboard = b"[Events]\n"
    sprite = b"sprite" * (400 * 1024)
    (delivery / "demo.osb").write_bytes(storyboard)
    (delivery / "sb" / "test.png").write_bytes(sprite)
    (delivery / "manifest.json").write_text(
        json.dumps(
            {
                "target": "osu",
                "source_signature": source_signature(project),
                "files": {
                    name: {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                    for name, data in {"demo.osb": storyboard, "sb/test.png": sprite}.items()
                },
            }
        )
    )
    return project, mapset, delivery


def _snapshot(root: Path) -> dict[str, tuple[int, int, int]]:
    result = {}
    for path in root.rglob("*"):
        info = path.lstat()
        result[path.relative_to(root).as_posix()] = (info.st_mode, info.st_mtime_ns, info.st_size)
    return result


def test_archive_check_is_read_only_and_reads_in_chunks(
    archive_inputs: tuple[Path, Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _, delivery = archive_inputs
    archive = tmp_path / "pack.OSZ"
    package = package_osu(project, delivery, archive)
    before = _snapshot(tmp_path)
    read = zipfile.ZipExtFile.read
    reads = []

    def bounded_read(handle: zipfile.ZipExtFile, n: int = -1) -> bytes:
        assert 0 < n <= 1024 * 1024
        reads.append(n)
        return read(handle, n)

    monkeypatch.setattr(zipfile.ZipExtFile, "read", bounded_read)
    assert check_archive(project, delivery, archive) == {
        "archive": str(archive.resolve()),
        "verified": True,
        "bytes": package["bytes"],
        "files": 5,
        "sha256": package["sha256"],
        "storyboard_sha256": hashlib.sha256((delivery / "demo.osb").read_bytes()).hexdigest(),
        "source_storyboards_omitted": [],
    }
    assert len(reads) > 5
    assert _snapshot(tmp_path) == before


def test_preflight_checks_destination_and_legacy_policy_without_writes(
    archive_inputs: tuple[Path, Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, mapset, delivery = archive_inputs
    fresh_delivery = tmp_path / "new" / "delivery"
    output = tmp_path / "new" / "pack.osz"
    dangling = tmp_path / "link.osz"
    dangling.symlink_to(tmp_path / "absent.osz")
    occupied = tmp_path / "occupied.osz"
    occupied.touch()
    (mapset / "legacy.OSB").touch()
    before = _snapshot(tmp_path)
    open_path = Path.open

    def read_only_open(
        path: Path,
        mode: str = "r",
        *,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> TextIOWrapper:
        assert mode == "r"
        return open_path(path, "r", encoding=encoding, errors=errors, newline=newline)

    def unexpected_mkdir(*args: object, **kwargs: object) -> None:
        pytest.fail("preflight tried to create a directory")

    monkeypatch.setattr(Path, "open", read_only_open)
    monkeypatch.setattr(Path, "mkdir", unexpected_mkdir)
    with pytest.raises(ValueError, match="replace_source_storyboard"):
        preflight_package(project, fresh_delivery, output)
    preflight_package(project, fresh_delivery, output, replace_source_storyboard=True)
    preflight_package(project, delivery, output, replace_source_storyboard=True)
    for target, invalid, error in (
        (fresh_delivery, dangling, "already exists"),
        (fresh_delivery, occupied, "already exists"),
        (delivery, delivery / "pack.osz", "outside"),
        (fresh_delivery, mapset / "pack.osz", "outside"),
        (fresh_delivery, tmp_path / "wrong.zip", "must end in .osz"),
        (fresh_delivery, occupied / "pack.osz", "not a directory"),
    ):
        with pytest.raises(ValueError, match=error):
            preflight_package(project, target, invalid, replace_source_storyboard=True)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    ("problem", "message"),
    [
        ("missing", "Missing archive member"),
        ("extra", "Unexpected archive member"),
        ("duplicate", "Duplicate archive member"),
        ("case", "Unexpected archive member"),
        ("case_duplicate", "colliding filenames"),
        ("traversal", "Unsafe archive member"),
        ("alias", "Unsafe archive member"),
        ("link", "regular file"),
        ("substituted_source", "differs from current file"),
        ("substituted_storyboard", "differs from current file"),
        ("crc", "CRC"),
        ("local_header", "Corrupt local ZIP header"),
    ],
)
def test_archive_check_rejects_invalid_members(
    archive_inputs: tuple[Path, Path, Path], tmp_path: Path, problem: str, message: str
) -> None:
    project, mapset, delivery = archive_inputs
    archive = tmp_path / "invalid.osz"
    audio = (mapset / "audio.mp3").read_bytes()
    with zipfile.ZipFile(archive, "w") as package:
        package.write(mapset / "demo.osu", "demo.osu")
        package.write(mapset / "hitsounds" / "click.wav", "hitsounds/click.wav")
        package.write(delivery / "sb" / "test.png", "sb/test.png")
        if problem == "substituted_storyboard":
            package.writestr("demo.osb", b"[events]\n")
        else:
            package.write(delivery / "demo.osb", "demo.osb")
        match problem:
            case "missing":
                pass
            case "case":
                package.writestr("Audio.mp3", audio)
            case "alias":
                package.writestr("hitsounds//click.wav", audio)
            case "traversal":
                package.writestr("../audio.mp3", audio)
            case "link":
                link = zipfile.ZipInfo("audio.mp3")
                link.create_system = 3
                link.external_attr = (stat.S_IFLNK | 0o777) << 16
                package.writestr(link, audio)
            case "substituted_source":
                package.writestr("audio.mp3", audio.upper())
            case _:
                package.writestr("audio.mp3", audio)
                if problem == "duplicate":
                    with pytest.warns(UserWarning, match="Duplicate name"):
                        package.writestr("audio.mp3", audio)
                elif problem == "case_duplicate":
                    package.writestr("Audio.mp3", audio)
                elif problem == "extra":
                    package.writestr("extra.osb", b"legacy storyboard")
    if problem == "crc":
        data = archive.read_bytes()
        assert data.count(audio) == 1
        archive.write_bytes(data.replace(audio, audio.upper()))
    if problem == "local_header":
        with zipfile.ZipFile(archive) as package:
            offset = package.getinfo("audio.mp3").header_offset
        data = bytearray(archive.read_bytes())
        data[offset + 8] = zipfile.ZIP_DEFLATED
        archive.write_bytes(data)
    with pytest.raises(ValueError, match=message):
        check_archive(project, delivery, archive)


def test_archive_check_rejects_stale_build_and_changed_inputs(
    archive_inputs: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    project, mapset, delivery = archive_inputs
    archive = tmp_path / "old.osz"
    package_osu(project, delivery, archive)
    storyboard = delivery / "demo.osb"
    original = storyboard.read_bytes()
    storyboard.write_bytes(original.lower())
    with pytest.raises(ValueError, match=r"differs from current file.*demo\.osb"):
        check_archive(project, delivery, archive)
    storyboard.write_bytes(original)
    audio = mapset / "audio.mp3"
    audio.write_bytes(audio.read_bytes().upper())
    with pytest.raises(ValueError, match="Source changed"):
        check_archive(project, delivery, archive)
    manifest = delivery / "manifest.json"
    data = json.loads(manifest.read_bytes())
    data["source_signature"] = source_signature(project)
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match=r"differs from current file.*audio\.mp3"):
        check_archive(project, delivery, archive)


def test_archive_check_rejects_missing_and_malformed_inputs(
    archive_inputs: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    project, mapset, delivery = archive_inputs
    archive = tmp_path / "pack.osz"
    with pytest.raises(ValueError, match=r"pack\.osz"):
        check_archive(project, delivery, archive)
    with pytest.raises(ValueError, match=r"must end in \.osz"):
        check_archive(project, delivery, tmp_path / "pack.zip")
    archive.write_bytes(b"not ZIP data")
    with pytest.raises(ValueError, match="zip file"):
        check_archive(project, delivery, archive)
    archive.unlink()
    package_osu(project, delivery, archive)
    with pytest.raises(ValueError, match=r"manifest\.json"):
        check_archive(project, tmp_path / "missing-delivery", archive)
    manifest = delivery / "manifest.json"
    data = json.loads(manifest.read_bytes())
    manifest.write_text("[]")
    with pytest.raises(ValueError, match="not a Beatwright osu! build"):
        check_archive(project, delivery, archive)
    data["files"]["./demo.osb"] = data["files"].pop("demo.osb")
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="Unsafe archive member"):
        check_archive(project, delivery, archive)
    (mapset / "demo.osu").unlink()
    with pytest.raises(ValueError, match=r"available \.osu beatmap"):
        preflight_package(project, delivery, tmp_path / "other.osz")
