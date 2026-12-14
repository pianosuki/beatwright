"""Exercise the release handoff with local substitutes for the two native builds."""

from __future__ import annotations

import hashlib
import importlib
import shutil
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def release(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    module = importlib.import_module("release_artifacts")
    monkeypatch.setattr(module, "verify_core", lambda _: None)
    monkeypatch.setattr(module, "verify_engine", lambda _: None)
    monkeypatch.setattr(
        module,
        "dependency_files",
        lambda: {"constraints.txt": "pins\n", "dependencies.txt": "hashes\n"},
    )
    return module


def receipt(path: Path) -> None:
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_name(path.name + ".sha256").write_text(f"{sha}  {path.name}\n")


@pytest.fixture
def candidate(tmp_path: Path, release: ModuleType) -> Path:
    directory = tmp_path / "dist"
    assert release.build_archives(directory) == 0
    version = release.version()
    for name in (
        f"beatwright-{version}-py3-none-any.whl",
        f"beatwright_engine-{version}-cp315-cp315-manylinux_2_34_x86_64.whl",
    ):
        wheel = directory / name
        with zipfile.ZipFile(wheel, "w") as archive:
            if name.startswith("beatwright-"):
                archive.write(ROOT / "src" / release.DEMO_LOOP, release.DEMO_LOOP)
        receipt(wheel)
    for name, data in release.dependency_files().items():
        (directory / name).write_text(data)
    return directory


def test_release_attachments_and_notes_agree(
    candidate: Path, release: ModuleType, tmp_path: Path
) -> None:
    output = tmp_path / "review"
    source = (ROOT / "docs/releases" / f"{release.version()}.md").read_text()
    release.stage(candidate, output, source)
    assets = output / "assets"
    manifest = (assets / "SHA256SUMS").read_text().splitlines()
    assert len(manifest) == 12
    assert len(list(assets.iterdir())) == 13
    assert {p.name for p in assets.glob("*.zip")} == {
        f"beatwright-{example}-{release.version()}.zip"
        for example in ("edge-of-the-world", "score-sync", "the-empress")
    }
    notes = (output / "notes.md").read_text()
    for path in assets.iterdir():
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        assert f"| `{path.name}` | `{sha}` |" in notes
        if path.name != "SHA256SUMS":
            assert f"{sha}  {path.name}" in manifest
    with pytest.raises(FileExistsError):
        release.stage(candidate, output, source)


@pytest.mark.parametrize(
    ("issue", "message"),
    [
        ("stale", "reviewed sources"),
        ("extra", "unexpected"),
        ("missing", "Missing"),
        ("damaged", "Checksum"),
        ("link", "Unexpected release entry"),
        ("pins", "current lock"),
        ("notes", "Release notes omit"),
    ],
)
def test_bad_candidate_leaves_no_release(
    candidate: Path, release: ModuleType, tmp_path: Path, issue: str, message: str
) -> None:
    output = tmp_path / "release"
    example = next(candidate.glob("*edge-of-the-world-*.zip"))
    if issue == "stale":
        with zipfile.ZipFile(example, "a") as archive:
            archive.writestr("edge-of-the-world/local.txt", "unreviewed")
        receipt(example)
    elif issue == "extra":
        (candidate / "unrelated.zip").touch()
    elif issue == "missing":
        example.unlink()
    elif issue == "damaged":
        example.write_bytes(b"bad archive")
    elif issue == "link":
        example.unlink()
        example.symlink_to(candidate / "constraints.txt")
    elif issue == "pins":
        (candidate / "dependencies.txt").write_text("unlocked")
    with pytest.raises(ValueError, match=message):
        release.stage(candidate, output, "")
    assert not output.exists()


def test_archive_excludes_unlisted_empress_sources(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, release: ModuleType
) -> None:
    builder = importlib.import_module("build_example_archive")
    example = shutil.copytree(ROOT / "examples/the-empress", tmp_path / "example")
    monkeypatch.setattr(builder, "EXAMPLE", example)
    local = example / "template/scenes/local.py"
    local.write_text("private")
    target = tmp_path / "archive"
    assert release.build_archives(target, ("the-empress",)) == 0
    with zipfile.ZipFile(next(target.glob("*.zip"))) as archive:
        assert not any(name.endswith("/local.py") for name in archive.namelist())
        guide = archive.read("the-empress/README.md").decode()
        assert "python prepare.py" in guide
        assert "--revision current" in guide
        assert "../../docs/" not in guide
    helper = example / "prepare.py"
    helper.unlink()
    helper.symlink_to(local)
    with pytest.raises(ValueError, match="symbolic link"):
        release.build_archives(target, ("the-empress",))


def test_version_pins_and_hashes_have_distinct_pip_roles(release: ModuleType) -> None:
    build = importlib.import_module("build_release")
    files = build.dependency_files()
    pins = files["constraints.txt"]
    deps = files["dependencies.txt"]
    assert "--hash" not in pins
    assert "--hash=sha256:" in deps
    assert f"beatwright=={release.version()}\n" in pins
    assert f"beatwright-engine=={release.version()}\n" in pins

    def names(content: str) -> set[str]:
        return {line.split()[0] for line in content.splitlines() if "==" in line}

    assert names(deps) == {name for name in names(pins) if not name.startswith("beatwright")}
    assert {"fastapi", "starlette", "uvicorn", "uv"} <= {
        line.split("==")[0] for line in names(deps)
    }


@pytest.mark.parametrize(
    ("selector", "member", "data"),
    [
        ("*empress*.zip", "track.OGG", b"music"),
        ("*edge-of-the-world*.zip", "input.osz", b"PK"),
        ("*engine*.whl", "unrelated.dat", b"OggS"),
        ("*empress*.zip", "hidden.dat", b"PK\x03\x04"),
        ("*score-sync*.zip", "beatwright/demo/loop.wav", b"RIFF1234WAVE"),
        ("*py3-none-any.whl", "beatwright/demo/loop.wav", b"unreviewed"),
        ("*py3-none-any.whl", "beatwright/model.safetensors", b"model"),
        ("*py3-none-any.whl", "beatwright/voice.ONNX", b"model"),
        ("*py3-none-any.whl", "beatwright/analysis.dat", b"\x93NUMPY"),
    ],
)
def test_release_rejects_media_and_models_even_with_valid_checksum(
    release: ModuleType, candidate: Path, selector: str, member: str, data: bytes
) -> None:
    path = next(candidate.glob(selector))
    replace = member == release.DEMO_LOOP and path.suffix == ".whl"
    with zipfile.ZipFile(path, "w" if replace else "a") as archive:
        archive.writestr(member, data)
    receipt(path)
    with pytest.raises(ValueError, match=r"Unexpected media|Synthesized demo loop"):
        release.check(candidate)
