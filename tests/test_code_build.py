"""Explicit code compilation captures and publishes complete generations."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from beatwright.author import Scene
from beatwright.compiler.config import CodeBuildConfig, configure_scenes
from beatwright.compiler.inputs import CapturedInputs, capture_inputs
from beatwright.compiler.registry import CodeRegistry, PublishedBuild, compile_inputs
from beatwright.model import JsonObject
from beatwright.preview.app import create_app
from beatwright.project import init_project
from beatwright.targets.osu.export import build_osu

pytestmark = pytest.mark.integration


def source(
    scene_id: str = "main", color: str = "'#123456'", prelude: str = "", body: str = ""
) -> str:
    return f"""from beatwright.author import Scene, Rect, Transform, at_ms
{prelude}
def build(ctx):
{body}
    return Scene({scene_id!r}, ctx.canvas, (
        Rect("shape", (at_ms(0), at_ms(1000)), 20, 20, {color},
             transform=Transform(position=(10, 10))),
    ), compositing_profile="encoded_srgb_source_over_v1")
"""


def project(
    tmp_path: Path,
    entries: tuple[str, str] | tuple[str] = ("scenes.main",),
    roots: tuple[str, str] = ("scenes", "data"),
) -> Path:
    directory = tmp_path / "作品"
    init_project(directory, "言葉の海")
    (directory / "scenes" / "main.py").write_text(source(), encoding="utf-8")
    configure_scenes(directory, 0, entries, roots)
    return directory


def rewrite_project(directory: Path, change: Callable[[JsonObject], None]) -> None:
    path = directory / "project.json"
    value = json.loads(path.read_text())
    change(value)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def test_helpers_data_delete_restore_and_failed_diagnostics(tmp_path: Path) -> None:
    directory = project(tmp_path)
    helper = directory / "scenes" / "色.py"
    helper.write_text("COLOR = '#112233'\n", encoding="utf-8")
    data = directory / "data"
    data.mkdir()
    (data / "値.json").write_text('{"message":"日本語"}', encoding="utf-8")
    (directory / "scenes" / "main.py").write_text(
        source(
            color="COLOR",
            prelude="from .色 import COLOR",
            body='    assert ctx.data("data/値.json")["message"] == "日本語"',
        ),
        encoding="utf-8",
    )
    registry = CodeRegistry(directory)
    registry.refresh()
    first = registry.acquire()
    assert not registry.errors
    assert len(first.scenes()) == 1  # The helper has no build() and is outside the entry list.
    helper.write_text("raise ValueError('日本語の失敗')\n", encoding="utf-8")
    registry.refresh()
    assert registry.acquire() is first
    detail = registry.errors["scenes.main"]
    assert detail["scene_file"] == "scenes/色.py" and detail["line"] == 1
    assert "日本語の失敗" in detail["message"]
    helper.unlink()
    registry.refresh()
    assert registry.errors
    helper.write_text("COLOR = '#445566'\n", encoding="utf-8")
    registry.refresh()
    assert not registry.errors and registry.acquire().id != first.id
    (data / "値.json").unlink()
    registry.refresh()
    assert registry.errors["scenes.main"]["data_dependencies"] == {"data/値.json": None}
    (data / "値.json").write_text('{"message":"日本語"}', encoding="utf-8")
    registry.refresh()
    assert not registry.errors


def test_compile_rejects_a_scene_outside_the_authoring_api(tmp_path: Path) -> None:
    directory = project(tmp_path)
    module = directory / "scenes/main.py"
    module.write_text("def build(ctx):\n    return ctx.canvas\n")
    registry = CodeRegistry(directory)
    registry.refresh()
    assert registry.current is None
    detail = registry.errors["scenes.main"]
    assert detail["scene_file"] == "scenes/main.py"
    assert "must return beatwright.author.Scene" in detail["message"]


def test_complete_set_and_canonical_revision_remain_last_good(tmp_path: Path) -> None:
    directory = project(tmp_path, ("scenes.main", "scenes.second"))
    second = directory / "scenes" / "second.py"
    second.write_text(source("second"))
    registry = CodeRegistry(directory)
    registry.refresh()
    first = registry.acquire()
    second.write_text("invalid python !")
    rewrite_project(directory, lambda value: value.update(name="Changed canonical title"))
    (directory / "scenes" / "main.py").write_text(source(color="'#abcdef'"))
    registry.refresh()
    state = registry.state()
    assert registry.acquire() is first
    assert state["project"]["name"] == "言葉の海"
    assert state["project"]["revision"] == 1
    assert len(state["scenes"]) == 2 and not state["build"]["current"]
    second.write_text(source("second"))
    registry.refresh()
    assert not registry.errors
    assert registry.state()["project"]["name"] == "Changed canonical title"
    second.write_text(source("main"))
    last = registry.acquire()
    registry.refresh()
    assert registry.acquire() is last
    assert "Duplicate" in registry.errors["project"]["message"]


@pytest.mark.parametrize(
    "body",
    [
        '    ctx.project["name"] = "mutated"',
        '    ctx.project["canvas"]["width"] = 1',
        '    ctx.lyrics["phrases"].append({})',
        '    ctx.data("data/value.json")["nested"][0]["x"] = 9',
        '    (ctx.directory / "scenes" / "main.py").write_text("mutated")',
    ],
)
def test_captured_inputs_cannot_be_published_after_mutation(tmp_path: Path, body: str) -> None:
    directory = project(tmp_path)
    (directory / "data").mkdir()
    (directory / "data" / "value.json").write_text('{"nested":[{"x":1}]}')
    file = directory / "scenes" / "main.py"
    file.write_text(source(body=body))
    original = file.read_bytes()
    registry = CodeRegistry(directory)
    registry.refresh()
    assert registry.current is None and registry.errors
    assert file.read_bytes() == original


def test_missing_external_media_restoration_and_pinned_audio(tmp_path: Path) -> None:
    directory = project(tmp_path)
    media = tmp_path / "song.wav"
    rewrite_project(directory, lambda value: value["media"].update(audio_path=str(media)))
    registry = CodeRegistry(directory)
    registry.refresh()
    assert registry.errors and registry.current is None
    media.write_bytes(b"original song bytes")
    registry.refresh()
    assert not registry.errors
    build = registry.acquire()
    pinned = Path(build.project["media"]["audio_path"])
    media.write_bytes(b"changed song bytes")
    assert pinned.read_bytes() == b"original song bytes"
    with pytest.raises(ValueError, match="stale export"):
        build.assert_current()
    media.unlink()
    registry.refresh()
    assert registry.acquire() is build and registry.errors
    assert pinned.read_bytes() == b"original song bytes"


def test_new_custom_roots_recover_from_first_failed_capture(tmp_path: Path) -> None:
    directory = project(tmp_path)
    rewrite_project(
        directory,
        lambda value: value["scene_build"].update(entries=["custom.main"], roots=["custom"]),
    )
    registry = CodeRegistry(directory)
    registry.refresh()
    assert registry.errors
    (directory / "custom").mkdir()
    (directory / "custom" / "main.py").write_text(source())
    registry.refresh()
    assert not registry.errors


def test_worker_logs_are_separate_and_writable_outputs_are_not_inputs(tmp_path: Path) -> None:
    directory = project(tmp_path)
    (directory / "scenes" / "main.py").write_text(
        source(
            body='    print("日本語ログ")\n    (ctx.output_dir / "generated.txt").write_text("ok")'
        )
    )
    registry = CodeRegistry(directory)
    registry.refresh()
    first = registry.acquire()
    assert "日本語ログ" in registry.logs and not registry.errors
    assert (first.root / ".cache/author/generated.txt").read_text() == "ok"
    assert registry.refresh() == []
    assert not (directory / ".cache/author/generated.txt").exists()


def test_a_read_outside_the_captured_roots_says_where_to_declare_it(
    tmp_path: Path,
) -> None:
    directory = project(tmp_path)
    (directory / "scenes" / "main.py").write_text(
        source(
            prelude="from pathlib import Path", body='    _ = Path("show/edge.json").read_text()'
        ),
        encoding="utf-8",
    )
    registry = CodeRegistry(directory)
    registry.refresh()
    (message,) = [detail["message"] for detail in registry.errors.values()]
    assert "show/edge.json" in message
    assert "declared roots (data, scenes)" in message
    assert "project scenes --root show" in message
    # A missing file inside a captured root is an ordinary missing file.
    (directory / "scenes" / "main.py").write_text(
        source(
            prelude="from pathlib import Path", body='    _ = Path("data/absent.json").read_text()'
        ),
        encoding="utf-8",
    )
    registry.refresh()
    (message,) = [detail["message"] for detail in registry.errors.values()]
    assert "captured roots" not in message


def cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "beatwright.cli", *args, "--json"],
        capture_output=True,
        text=True,
        timeout=300,
    )


def test_the_scene_build_budget_survives_redeclaring_entries(tmp_path: Path) -> None:
    directory = project(tmp_path)
    rewrite_project(
        directory, lambda item: item["scene_build"].update(external_bytes=12400, leased_bytes=55555)
    )
    cli(
        "project",
        "scenes",
        str(directory),
        "scenes.main",
        "--build-seconds",
        "12",
        "--input-bytes",
        "1000",
        "--revision",
        "current",
    )
    value = json.loads((directory / "project.json").read_text())
    assert value["scene_build"]["timeout_seconds"] == 12
    assert value["scene_build"]["input_bytes"] == 1000

    # Redeclaring entries without budget flags carries them over.
    cli("project", "scenes", str(directory), "scenes.main", "--revision", "current")
    value = json.loads((directory / "project.json").read_text())
    assert value["scene_build"]["timeout_seconds"] == 12
    assert value["scene_build"]["input_bytes"] == 1000
    assert value["scene_build"]["external_bytes"] == 12400
    assert value["scene_build"]["leased_bytes"] == 55555


def test_source_change_during_worker_prevents_publication(tmp_path: Path) -> None:
    directory = project(tmp_path)
    (directory / "scenes" / "main.py").write_text(
        source(prelude="import time", body="    time.sleep(0.6)")
    )
    captured = capture_inputs(directory)
    (directory / "scenes" / "main.py").write_text(source(color="'#ffffff'"))
    with pytest.raises(ValueError, match=r"Inputs changed during compilation.*scenes/main.py"):
        compile_inputs(captured)


@pytest.mark.parametrize(
    "option,value,body,message",
    [
        ("timeout_seconds", 0.15, "    import time; time.sleep(2)", "compile budget"),
        ("input_bytes", 10, "", "byte budget"),
        ("external_bytes", 1, "", "External inputs exceed"),
        ("leased_bytes", 1, "", "leased byte budget"),
        ("timeout_seconds", 3, '    print("x" * (2 * 1024 * 1024))', "log byte budget"),
    ],
)
def test_compile_admission_budgets(
    tmp_path: Path, option: str, value: float, body: str, message: str
) -> None:
    directory = project(tmp_path)
    media = tmp_path / "song.wav"
    media.write_bytes(b"original audio")
    rewrite_project(
        directory,
        lambda item: (
            item["media"].update(audio_path=str(media)),
            item["scene_build"].update({option: value}),
        ),
    )
    (directory / "scenes/main.py").write_text(source(body=body))
    registry = CodeRegistry(directory)
    registry.refresh()
    assert registry.current is None
    assert message in registry.errors["project"]["message"]
    if message == "compile budget":
        assert "--build-seconds" in registry.errors["project"]["message"]


def test_log_budget_reaps_compiler_before_capture_cleanup(tmp_path: Path) -> None:
    directory = project(tmp_path)
    rewrite_project(directory, lambda item: item["scene_build"].update(timeout_seconds=20))
    module = directory / "scenes/main.py"
    module.write_text(
        source(
            prelude="import time", body='    print("x" * 1048577, flush=True)\n    time.sleep(30)'
        )
    )
    captured = capture_inputs(directory)
    root = Path(captured.storage.name)
    try:
        with pytest.raises(ValueError, match="log byte budget"):
            compile_inputs(captured)
    finally:
        captured.storage.cleanup()
    assert not root.exists()

    module.write_text(source())
    registry = CodeRegistry(directory)
    registry.refresh()
    assert registry.current is not None


def test_preview_assets_and_audio_belong_to_one_generation(tmp_path: Path) -> None:
    directory = project(tmp_path)
    media = tmp_path / "song.wav"
    media.write_bytes(b"first song")
    rewrite_project(directory, lambda item: item["media"].update(audio_path=str(media)))
    app = create_app(directory)
    registry = app.state.scene_registry
    registry.refresh()
    first = registry.acquire()
    # Leave the app lifespan disabled so a manual refresh runs without the watcher.
    client = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))
    state = client.get("/api/preview-state").json()
    assert state["build"]["id"] == first.id and state["project"]["name"] == "言葉の海"
    assert client.get("/api/media/audio").status_code == 409
    assert client.get("/api/media/audio", params={"build": first.id}).content == b"first song"
    assert client.patch("/api/settings", json={}).status_code == 404
    (directory / "scenes/main.py").write_text("syntax error !")
    media.write_bytes(b"second song")
    registry.refresh()
    state = client.get("/api/preview-state").json()
    assert state["errors"] and state["build"]["id"] == first.id
    assert client.get("/api/media/audio", params={"build": first.id}).content == b"first song"
    (directory / "scenes/main.py").write_text(source())
    registry.refresh()
    assert client.get("/api/media/audio", params={"build": first.id}).status_code == 409
    current = registry.acquire()
    assert client.get("/api/media/audio", params={"build": current.id}).content == b"second song"


def test_osu_export_records_same_input_identity_and_refuses_stale_before_writes(
    tmp_path: Path,
) -> None:
    directory = project(tmp_path)
    registry = CodeRegistry(directory)
    registry.refresh()
    build = registry.acquire()
    output = tmp_path / "delivery"
    result = build_osu(directory, output)
    assert result["input_snapshot"]["id"] == build.inputs.signature
    assert result["input_snapshot"]["build_id"] == build.id
    assert "beatwright.osb" in result["files"]
    (directory / "scenes/main.py").write_text(source(color="'#ffffff'"))
    blocked = tmp_path / "absent" / "delivery"
    with pytest.raises(ValueError, match="stale export"):
        build_osu(build.root, blocked, _build=build)
    assert not blocked.parent.exists()


@pytest.mark.parametrize(
    "update", [{"entries": [{}]}, {"entries": []}, {"roots": ["media"]}, {"roots": [".cache"]}]
)
def test_explicit_config_errors_are_actionable(update: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        CodeBuildConfig.parse({"schema_version": 1, "entries": ["scenes.main"], **update})


def test_excessive_depth_reports_failure_and_recovers_without_killing_watcher(
    tmp_path: Path,
) -> None:
    directory = project(tmp_path)
    path = directory / "data"
    for _ in range(70):
        path = path / "a"
    path.mkdir(parents=True)
    registry = CodeRegistry(directory)
    registry.refresh()
    assert registry.errors and registry.current is None
    import shutil

    shutil.rmtree(directory / "data")
    registry.refresh()
    assert not registry.errors


def test_external_media_namespace_is_reserved_case_insensitively(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="overlaps"):
        CodeBuildConfig.parse(
            {"schema_version": 1, "entries": ["scenes.main"], "roots": ["scenes", "Media"]}
        )


@pytest.mark.parametrize("filename", ["project.json", "lyrics.json"])
def test_malformed_canonical_types_recover_without_losing_previous_build(
    tmp_path: Path, filename: str
) -> None:
    directory = project(tmp_path)
    registry = CodeRegistry(directory)
    registry.refresh()
    build = registry.acquire()
    file = directory / filename
    original = file.read_bytes()
    file.write_text("[]")
    registry.refresh()
    assert registry.errors and registry.acquire() is build
    file.write_bytes(original)
    registry.refresh()
    assert not registry.errors


def test_identical_build_storage_instances_are_all_budgeted(tmp_path: Path) -> None:
    directory = project(tmp_path)
    registry = CodeRegistry(directory)
    held = []
    for _ in range(3):
        registry.refresh(force=True)
        held.append(registry.acquire())
    assert len({item.id for item in held}) == 1
    assert len({item.root for item in held}) == 3
    assert len(registry._leases) == 3
    assert sum(item.bytes for item in registry._leases.values()) == sum(item.bytes for item in held)


def test_worker_cannot_add_files_to_captured_media_tree(tmp_path: Path) -> None:
    directory = project(tmp_path)
    media = tmp_path / "song.wav"
    media.write_bytes(b"audio")
    rewrite_project(directory, lambda item: item["media"].update(audio_path=str(media)))
    (directory / "scenes/main.py").write_text(
        source(body='    (ctx.directory / "media/extra.txt").write_text("unexpected")')
    )
    registry = CodeRegistry(directory)
    registry.refresh()
    assert registry.current is None
    assert "modified captured media" in registry.errors["project"]["message"]


def test_managed_edit_after_compile_cannot_be_published_as_current(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    import beatwright.compiler.registry as compiler
    from beatwright.project import put_project_settings

    directory = project(tmp_path)
    original = compiler.compile_inputs

    def intervening_edit(inputs: CapturedInputs, **options: object) -> PublishedBuild:
        candidate = original(inputs, **options)
        put_project_settings(directory, 1, {"snap_divisor": 4})
        return candidate

    monkeypatch.setattr(compiler, "compile_inputs", intervening_edit)
    registry = CodeRegistry(directory)
    registry.refresh()
    assert registry.current is None and registry.errors
    assert "stale export" in registry.errors["project"]["message"]


def test_stream_response_owns_captured_files_after_generation_changes(tmp_path: Path) -> None:
    directory = project(tmp_path)
    media = tmp_path / "song.wav"
    media.write_bytes(b"original")
    rewrite_project(directory, lambda item: item["media"].update(audio_path=str(media)))
    app = create_app(directory)
    registry = app.state.scene_registry
    registry.refresh()
    build = registry.acquire()
    path = Path(build.project["media"]["audio_path"])
    audio_route = next(
        route
        for route in app.routes
        if getattr(route, "path", None) == "/api/media/audio" and "GET" in route.methods
    )
    response = audio_route.endpoint(generation=build.id)
    del build
    media.write_bytes(b"replacement")
    registry.refresh()
    import gc

    gc.collect()
    assert path.read_bytes() == b"original"
    # Starlette's response background task owns a generation until streaming ends.
    assert response.background.args[0].root == path.parent.parent


def test_releasing_old_stream_lease_retries_a_budget_rejected_build(tmp_path: Path) -> None:
    import gc

    directory = project(tmp_path)
    rewrite_project(directory, lambda value: value["scene_build"].update(leased_bytes=9999999999))
    registry = CodeRegistry(directory)
    registry.refresh()
    size = registry.acquire().bytes
    rewrite_project(
        directory, lambda value: value["scene_build"].update(leased_bytes=size * 2 + 100)
    )
    registry.refresh()
    old = registry.acquire()
    file = directory / "scenes/main.py"
    file.write_text(source(color="'#abcdef'"))
    registry.refresh()
    assert not registry.errors
    previous_id = registry.acquire().id
    file.write_text(source(color="'#ffffff'"))
    registry.refresh()
    assert "leased byte budget" in registry.errors["project"]["message"]
    assert registry.refresh() == []
    del old
    gc.collect()
    registry.refresh()
    assert not registry.errors and registry.acquire().id != previous_id


def test_compiler_identity_includes_subpackages_and_relative_paths(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from beatwright.compiler import inputs as code_inputs

    package = tmp_path / "package"
    package.mkdir()
    (package / "clock.py").write_text("ROOT = 1\n")
    nested = package / "temporal"
    nested.mkdir()
    (nested / "clock.py").write_text("NESTED = 1\n")
    monkeypatch.setattr(code_inputs, "__file__", str(package / "compiler" / "inputs.py"))
    code_inputs.versions.cache_clear()
    try:
        first = code_inputs.versions()["sources"]
        (nested / "clock.py").write_text("NESTED = 2\n")
        code_inputs.versions.cache_clear()
        second = code_inputs.versions()["sources"]
        assert second != first
        (package / "clock.py").write_text("ROOT = 2\n")
        code_inputs.versions.cache_clear()
        assert code_inputs.versions()["sources"] != second
    finally:
        code_inputs.versions.cache_clear()


def test_worker_rejects_fifth_shared_entry_before_copying_context(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from beatwright.author import Canvas, Scene
    from beatwright.compiler import worker as code_worker

    modules = [f"entry{i}" for i in range(10)]
    request = tmp_path / "request.json"
    output = tmp_path / "result.json"
    request.write_text(
        json.dumps(
            {
                "directory": str(tmp_path),
                "project": {},
                "lyrics": {},
                "modules": modules,
                "manifest": {
                    "entries": [{"path": name + ".py", "sha256": "a" * 64} for name in modules]
                },
                "raster_target": {"width": 960, "height": 540},
            }
        )
    )
    contexts = []
    builds = []

    def context(*args: object) -> SimpleNamespace:
        value = SimpleNamespace(data_dependencies={})
        contexts.append(value)
        return value

    def load(name: str) -> SimpleNamespace:
        def build(ctx: SimpleNamespace) -> Scene:
            builds.append(name)
            return Scene(name, Canvas(960, 540), ())

        return SimpleNamespace(build=build, __file__=str(tmp_path / f"{name}.py"))

    monkeypatch.setattr(code_worker, "CodeContext", context)
    monkeypatch.setattr(code_worker.importlib, "import_module", load)
    monkeypatch.setattr(code_worker.sys, "argv", ["worker", str(request), str(output)])
    from beatwright.render.text_density import TextRasterTarget

    monkeypatch.setattr(TextRasterTarget, "from_dict", lambda value: None)
    code_worker.main()
    result = json.loads(output.read_text())
    assert len(contexts) == len(builds) == 4
    assert "up to four scene modules" in result["errors"]["entry4"]["message"]
    assert result["scenes"] == {}


def test_entry_must_resolve_to_captured_source(tmp_path: Path) -> None:
    directory = tmp_path / "project"
    init_project(directory, "Names")
    (directory / "json.py").write_text(source())
    configure_scenes(directory, 0, ("json",), ("json.py",))
    registry = CodeRegistry(directory)
    registry.refresh()

    assert registry.current is None
    detail = registry.errors["json"]
    assert detail["scene_file"] == "json.py"
    assert "resolves outside" in detail["message"]


def test_failed_build_does_not_rebuild_unchanged_inputs(tmp_path: Path) -> None:
    directory = project(tmp_path)
    (directory / "scenes" / "main.py").write_text(source(body="    raise RuntimeError('boom')"))
    registry = CodeRegistry(directory)
    registry.refresh()
    assert registry.errors
    revision = registry.revision
    assert registry.refresh() == []
    assert registry.revision == revision


def test_preview_state_carries_only_what_the_page_reads(tmp_path: Path) -> None:
    directory = project(tmp_path)
    app = create_app(directory)
    registry = app.state.scene_registry
    registry.refresh()
    client = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))
    response = client.get("/api/preview-state")
    assert response.status_code == 200
    assert set(response.json()) == {
        "revision",
        "project",
        "scenes",
        "shared_engine",
        "errors",
        "build",
    }
    tag = response.headers["ETag"]
    cached = client.get("/api/preview-state", headers={"If-None-Match": tag})
    assert cached.status_code == 304
    assert cached.headers["ETag"] == tag


def test_worker_refuses_a_changed_native_provider(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    from beatwright.compiler import inputs as source_inputs
    from beatwright.compiler.registry import BuildFailure
    from beatwright.runtime.engine import engine_bundle

    directory = project(tmp_path)
    original = source_inputs.versions()
    assert original["native_sha256"] == engine_bundle().native_sha256
    monkeypatch.setattr(source_inputs, "versions", lambda: {**original, "native_sha256": "0" * 64})
    inputs = capture_inputs(directory)
    try:
        with pytest.raises(BuildFailure, match="Engine changed after input capture"):
            compile_inputs(inputs)
    finally:
        assert inputs.storage is not None
        inputs.storage.cleanup()
