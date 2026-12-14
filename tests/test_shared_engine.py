"""Artifact pairing admission without importing an untrusted or mismatched ABI."""

from __future__ import annotations

import hashlib
import importlib.machinery
import json
import sys
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace

import pytest
from pytest import MonkeyPatch

from beatwright import web_files
from beatwright.model import JsonObject
from beatwright.runtime import engine as shared_engine


def bundle(tmp_path: Path, monkeypatch: MonkeyPatch) -> tuple[Path, JsonObject, Path]:
    native = tmp_path / ("native" + importlib.machinery.EXTENSION_SUFFIXES[0])
    native.write_bytes(b"not loaded by these admission tests")
    wasm = tmp_path / "kernel.wasm"
    wasm.write_bytes(b"\0asm\x01\0\0\0")
    data = {
        "format": "beatwright.shared_engine_bundle",
        "version": 1,
        "native": {"path": native.name, "sha256": hashlib.sha256(native.read_bytes()).hexdigest()},
        "wasm": {"path": wasm.name, "sha256": hashlib.sha256(wasm.read_bytes()).hexdigest()},
    }
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data))
    monkeypatch.setenv("BEATWRIGHT_ENGINE_BUNDLE", str(path))
    monkeypatch.setattr(shared_engine, "_active", None)
    return path, data, wasm


def test_bundle_is_explicit_frozen_and_binds_consumer_bytes(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    path, data, wasm = bundle(tmp_path, monkeypatch)
    loaded = shared_engine.engine_bundle()
    assert loaded.identity()["wasm_sha256"] == data["wasm"]["sha256"]
    assert set(loaded.identity()["consumer_sha256"]) == set(web_files.SHARED_SCRIPTS)
    wasm.write_bytes(b"changed")
    assert shared_engine.engine_bundle().wasm == b"\0asm\x01\0\0\0"
    with pytest.raises(FrozenInstanceError):
        loaded.wasm = b"different"
    monkeypatch.setenv("BEATWRIGHT_ENGINE_BUNDLE", str(path.with_name("other.json")))
    with pytest.raises(ValueError, match="Restart"):
        shared_engine.engine_bundle()


def test_bundle_rejects_malformed_duplicate_or_changed_artifacts(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    path, data, wasm = bundle(tmp_path, monkeypatch)
    path.write_text(json.dumps(data).replace('"version": 1', '"version": true'))
    with pytest.raises(ValueError, match="Unsupported"):
        shared_engine.engine_bundle()
    path.write_text(json.dumps(data).replace('"version": 1', '"version": 1, "version": 1'))
    with pytest.raises(ValueError, match="Duplicate"):
        shared_engine.engine_bundle()
    path.write_text(json.dumps(data))
    wasm.write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        shared_engine.engine_bundle()


def test_bundle_rejects_untagged_or_foreign_python_extension_before_import(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    path, data, _ = bundle(tmp_path, monkeypatch)
    native = tmp_path / data["native"]["path"]
    wrong = native.with_name("native.so")
    native.rename(wrong)
    data["native"]["path"] = wrong.name
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="this Python version"):
        shared_engine.engine_bundle()


def test_native_loader_refuses_unknown_preloaded_module_even_at_same_path(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    path, data, _ = bundle(tmp_path, monkeypatch)
    prior = SimpleNamespace(__file__=str(path.parent / data["native"]["path"]))
    monkeypatch.setitem(sys.modules, "beatwright_engine.native", prior)
    with pytest.raises(ValueError, match="loaded outside"):
        shared_engine.native_module()
