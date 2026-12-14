"""Input capture pins bytes and detects changes across the conservative dependency set."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from pytest import MonkeyPatch

from beatwright.compiler import snapshot as snapshots
from beatwright.compiler.snapshot import CompilationSnapshot, SnapshotCancelled, SnapshotEntry


def capture(directory: Path, **options: int | Callable[[], bool]) -> CompilationSnapshot:
    return CompilationSnapshot.capture(
        directory,
        roots=("scenes", "data"),
        required_paths=("missing.py",),
        canonical_inputs={"lyrics": ["言葉の海"], "tempo": {"quarter_ms": "500"}},
        versions={"author_schema": "2-prototype", "compiler": "test"},
        **options,
    )


def test_pinned_bytes_immutable_inputs_and_materialization(tmp_path: Path) -> None:
    (tmp_path / "scenes").mkdir()
    source = tmp_path / "scenes" / "場面.py"
    source.write_text("# 日本語\n", encoding="utf-8")
    before = capture(tmp_path)
    assert before.signature == capture(tmp_path).signature
    with pytest.raises(TypeError):
        before.inputs["tempo"]["quarter_ms"] = "250"
    assert before.inputs["lyrics"] == ("言葉の海",)
    manifest = before.manifest()
    manifest["canonical_inputs"]["lyrics"].append("mutation")
    assert before.inputs["lyrics"] == ("言葉の海",)
    source.write_text("# changed", encoding="utf-8")
    assert capture(tmp_path).signature != before.signature
    before.materialize(tmp_path / "frozen")
    assert (tmp_path / "frozen/scenes/場面.py").read_text(encoding="utf-8") == "# 日本語\n"
    assert not (tmp_path / "frozen/missing.py").exists()
    with pytest.raises(FileExistsError):
        before.materialize(tmp_path / "frozen")


def test_helper_data_missing_delete_restore_and_atomic_replace(tmp_path: Path) -> None:
    original = capture(tmp_path)
    (tmp_path / "scenes").mkdir()
    helper = tmp_path / "scenes" / "helper.py"
    helper.write_bytes(b"a = 1")
    with_helper = capture(tmp_path)
    assert original.signature != with_helper.signature
    replacement = tmp_path / "replacement"
    replacement.write_bytes(b"a = 2")
    replacement.replace(helper)
    assert with_helper.signature != capture(tmp_path).signature
    helper.unlink()
    missing = capture(tmp_path)
    helper.write_bytes(b"a = 1")
    assert capture(tmp_path).signature == with_helper.signature
    assert missing.signature != with_helper.signature
    (tmp_path / "data").mkdir()
    data = tmp_path / "data" / "timing.json"
    data.write_text(json.dumps({"at": "1/3"}), encoding="utf-8")
    assert capture(tmp_path).signature != with_helper.signature
    (tmp_path / "missing.py").write_bytes(b"restored = True")
    assert (
        next(item for item in capture(tmp_path).entries if item.path == "missing.py").content
        is not None
    )


@pytest.mark.parametrize("name", ["../outside", "/absolute", "a/../b", "a\\b", "C:/drive", "a/./b"])
def test_nonportable_or_escaping_roots_fail(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="Snapshot path"):
        CompilationSnapshot.capture(tmp_path, roots=(name,), canonical_inputs={}, versions={})


def test_case_collisions_fail(tmp_path: Path) -> None:
    (tmp_path / "scenes").mkdir()
    (tmp_path / "scenes" / "a.py").write_bytes(b"a")
    (tmp_path / "scenes" / "A.py").write_bytes(b"b")
    if (tmp_path / "scenes" / "a.py").read_bytes() == b"b":
        pytest.skip("filesystem cannot contain distinct case-colliding files")
    with pytest.raises(ValueError, match="case collision"):
        capture(tmp_path)


def test_symlink_inputs_fail(tmp_path: Path) -> None:
    (tmp_path / "scenes").mkdir()
    try:
        (tmp_path / "data").symlink_to(tmp_path / "scenes", target_is_directory=True)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"symlink creation is unavailable: {error}")
    with pytest.raises(ValueError, match="symlinks"):
        capture(tmp_path)


def test_budget_and_changing_inputs_fail_instead_of_publishing_partial_snapshot(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    (tmp_path / "scenes").mkdir()
    source = tmp_path / "scenes" / "entry.py"
    source.write_bytes(b"12345")
    with pytest.raises(ValueError, match=r"byte budget.*entry.py"):
        capture(tmp_path, max_bytes=4)
    original_read = snapshots._file_bytes
    reads = 0

    def unstable_read(*args: object) -> bytes:
        nonlocal reads
        content = original_read(*args)
        reads += 1
        source.write_bytes(str(reads).encode())
        return content

    monkeypatch.setattr(snapshots, "_file_bytes", unstable_read)
    with pytest.raises(ValueError, match="changed during snapshot capture"):
        capture(tmp_path, attempts=2)
    assert reads == 4


def test_canonical_inputs_and_versions_are_part_of_identity(tmp_path: Path) -> None:
    inputs, versions = {"tempo": [500]}, {"compiler": "one"}
    first = CompilationSnapshot.capture(
        tmp_path, roots=(), canonical_inputs=inputs, versions=versions
    )
    inputs["tempo"][0] = 250
    versions["compiler"] = "two"
    second = CompilationSnapshot.capture(
        tmp_path, roots=(), canonical_inputs=inputs, versions=versions
    )
    assert first.inputs["tempo"] == (500,)
    assert first.signature != second.signature
    assert first.manifest()["versions"] == {"compiler": "one"}


def test_empty_directory_state_is_identified_and_faithfully_materialized(tmp_path: Path) -> None:
    (tmp_path / "data" / "空").mkdir(parents=True)
    first = capture(tmp_path)
    first.materialize(tmp_path / "build")
    assert (tmp_path / "build/data/空").is_dir()
    (tmp_path / "data/空").rmdir()
    assert capture(tmp_path).signature != first.signature


@pytest.mark.parametrize(
    "name", ["bad\\name", "CON.py", "name.", "name ", "a:b", "bad?", "bad\x01"]
)
def test_all_discovered_paths_use_portable_policy(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="Snapshot path"):
        SnapshotEntry("data/" + name, "file", b"x")
    if os.name == "nt":
        return  # Windows can reject or alias these names before discovery.
    (tmp_path / "data").mkdir()
    try:
        (tmp_path / "data" / name).write_bytes(b"x")
    except OSError:
        pytest.skip("filesystem already rejects the nonportable fixture name")
    with pytest.raises(ValueError, match="Snapshot path"):
        capture(tmp_path)


def test_ancestor_case_aliases_rejected_even_without_directory_roots(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="case collision"):
        CompilationSnapshot.capture(
            tmp_path, roots=("A/x.py", "a/y.py"), canonical_inputs={}, versions={}
        )


@pytest.mark.parametrize(
    "value", [{1: "coerced"}, {"nested": {1: "coerced"}}, {"set": {1, 2}}, {"nan": float("nan")}]
)
def test_canonical_domain_rejects_lossy_or_nonjson_inputs(
    tmp_path: Path, value: dict[int | str, object]
) -> None:
    with pytest.raises(ValueError):
        CompilationSnapshot.capture(tmp_path, roots=(), canonical_inputs=value, versions={})


def test_direct_manifest_constructor_cannot_bypass_path_and_topology_validation() -> None:
    with pytest.raises(ValueError, match="incompatible"):
        CompilationSnapshot(
            (),
            (),
            (SnapshotEntry("a", "file", b""), SnapshotEntry("a/b", "file", b"")),
            b"{}",
            b"{}",
        )
    with pytest.raises(ValueError, match="Duplicate canonical"):
        CompilationSnapshot((), (), (), b'{"x":1,"x":2}', b"{}")


def test_inventory_canonical_and_depth_budgets_and_cancellation(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    for index in range(5):
        (tmp_path / "data" / str(index)).touch()
    with pytest.raises(ValueError, match="entry budget"):
        capture(tmp_path, max_entries=4)
    with pytest.raises(ValueError, match="canonical inputs"):
        capture(tmp_path, max_canonical_bytes=1)
    with pytest.raises(SnapshotCancelled):
        capture(tmp_path, cancelled=lambda: True)
    with pytest.raises(ValueError, match="depth"):
        capture(tmp_path, max_depth=1)


def test_topology_replacement_during_file_read_retries(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    import errno

    (tmp_path / "data").mkdir()
    source = tmp_path / "data" / "entry.py"
    source.write_bytes(b"first")
    original = snapshots._file_bytes
    changed = False

    def replace(*args: object) -> bytes:
        nonlocal changed
        if not changed:
            changed = True
            source.unlink()
            source.mkdir()
            raise IsADirectoryError(errno.EISDIR, "replaced by directory")
        return original(*args)

    monkeypatch.setattr(snapshots, "_file_bytes", replace)
    result = capture(tmp_path)
    assert next(item for item in result.entries if item.path == "data/entry.py").kind == "directory"


def test_cancelled_empty_capture_never_returns_success(tmp_path: Path) -> None:
    with pytest.raises(SnapshotCancelled):
        CompilationSnapshot.capture(
            tmp_path, roots=(), canonical_inputs={}, versions={}, cancelled=lambda: True
        )


def test_directory_replaced_after_enumeration_retries_inventory(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from contextlib import contextmanager

    directory = tmp_path / "data"
    directory.mkdir()
    (directory / "old").touch()
    original = os.scandir
    changed = False

    @contextmanager
    def scan(path: Path) -> Iterator[os.ScandirIterator[str]]:
        nonlocal changed
        with original(path) as entries:
            yield entries
        if path == directory and not changed:
            changed = True
            (directory / "old").unlink()
            directory.rmdir()
            directory.write_bytes(b"now a file")

    monkeypatch.setattr(os, "scandir", scan)
    result = capture(tmp_path)
    assert next(item for item in result.entries if item.path == "data").content == b"now a file"
    assert not any(item.path == "data/old" for item in result.entries)


def test_redirect_policy_recognizes_windows_junction_metadata(monkeypatch: MonkeyPatch) -> None:
    import stat
    from types import SimpleNamespace

    # This checks metadata policy. Windows handle behavior needs a Windows check.
    monkeypatch.setattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 12345, raising=False)
    assert snapshots._redirect(SimpleNamespace(st_mode=stat.S_IFDIR, st_reparse_tag=12345))
    assert not snapshots._redirect(SimpleNamespace(st_mode=stat.S_IFDIR))
