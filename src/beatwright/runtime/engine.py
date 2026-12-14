"""Verified native/Wasm artifact pairing for shared scene consumers."""

from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Protocol, Self, TypedDict

from beatwright import web_files
from beatwright.model import JsonObject

PACKAGE = Path(__file__).parents[1]
ENGINE_PACKAGE = "beatwright_engine"

_lock = threading.RLock()
_active: EngineBundle | None = None


class CancellationToken(Protocol):
    """Cancellation operations supplied by the native evaluator."""

    def is_cancelled(self: Self) -> bool:
        """Report whether the owner requested cancellation."""
        ...

    def cancel(self: Self) -> None:
        """Request cancellation of work using this token."""
        ...


class ResourceDomain(Protocol):
    """Native resource owner that supplies the active decode policy."""

    def decode_policy(self: Self) -> JsonObject | None:
        """Return the decode limits, if the domain specifies them."""
        ...


class RasterPublication(Protocol):
    """Native transaction that retains raster resources pending publication."""

    def command(self: Self, command: bytes, *, token: CancellationToken | None = None) -> bytes:
        """Run a raster command in this transaction."""
        ...

    def ingest_alpha(
        self: Self, width: int, height: int, data: bytes, *, token: CancellationToken | None = None
    ) -> bytes:
        """Register one alpha plane and return its identity."""
        ...

    def ingest_png(self: Self, data: bytes, *, token: CancellationToken | None = None) -> bytes:
        """Decode a PNG and return the registered image identity."""
        ...

    def abort(self: Self) -> None:
        """Release any resources held by this transaction."""
        ...


class RasterOwner(Protocol):
    """Native owner of raster requests and their decoded resources."""

    def _publication(self: Self) -> RasterPublication: ...

    def command(self: Self, command: bytes, *, token: CancellationToken | None = None) -> bytes:
        """Run a raster command against the owned resources."""
        ...


class EngineIdentity(TypedDict):
    """Protocol profile and content hashes for one paired evaluator bundle."""

    profile: str
    protocol: str
    native_sha256: str
    wasm_sha256: str
    numerical_profile: str
    clock_profile: str
    consumer_sha256: dict[str, str]


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"Duplicate engine bundle field {key}")
        value[key] = item
    return value


def _artifact(base: Path, value: object, limit: int) -> tuple[Path, bytes, str]:
    if type(value) is not dict or set(value) != {"path", "sha256"}:
        raise ValueError("Engine artifact requires path and sha256")
    if type(value["path"]) is not str or not value["path"]:
        raise ValueError("Engine artifact path must be nonempty text")
    digest = value["sha256"]
    if type(digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Engine artifact requires a lowercase SHA-256")
    path = (base / value["path"]).resolve()
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"Engine artifact size or SHA-256 mismatch for {path.name}")
    return path, data, digest


@dataclass(frozen=True)
class EngineBundle:
    """Verified evaluator artifacts and browser consumers for this process."""

    path: Path
    native_path: Path
    native_sha256: str
    wasm: bytes
    wasm_sha256: str
    scripts: tuple[tuple[str, bytes], ...]
    _module: ModuleType | None = field(default=None, repr=False)

    def identity(self: Self) -> EngineIdentity:
        """Identify the exact artifacts and protocol used by preview and delivery."""
        return {
            "profile": "beatwright.shared_engine_bundle_v1",
            "protocol": "beatwright.owned_json_v1",
            "native_sha256": self.native_sha256,
            "wasm_sha256": self.wasm_sha256,
            "numerical_profile": "beatwright.libm_0_2_16_v1",
            "clock_profile": "beatwright.exact_clocks_v1",
            "consumer_sha256": {
                name: hashlib.sha256(data).hexdigest() for name, data in self.scripts
            },
        }


def engine_directory() -> Path | None:
    """Locate the artifact bundle in a checkout or in the installed engine wheel."""
    bundled = PACKAGE / "engine"
    if bundled.is_dir():
        return bundled
    spec = importlib.util.find_spec(ENGINE_PACKAGE)
    if spec is None or spec.origin is None:
        return None
    return Path(spec.origin).parent


def engine_bundle() -> EngineBundle:
    """Freeze the shipped pair or a developer-selected bundle for this process."""
    global _active
    configured = os.environ.get("BEATWRIGHT_ENGINE_BUNDLE")
    directory = engine_directory()
    dev_bundle = directory is None or directory == PACKAGE / "engine"
    if configured and dev_bundle:
        path = Path(configured).resolve()
    elif directory is not None:
        path = (directory / "bundle.json").resolve()
    else:
        raise ValueError(
            "The native/Wasm evaluator is not installed. "
            'Install it with pip install "beatwright[engine]", '
            "or run tools/build_native.py in a checkout."
        )
    with _lock:
        if _active is not None:
            if path != _active.path:
                raise ValueError("Restart Beatwright before changing the engine bundle")
            return _active
        try:
            with path.open("rb") as stream:
                data = stream.read(65537)
        except FileNotFoundError as error:
            raise ValueError(
                "The native/Wasm evaluator bundle is missing. "
                "Reinstall beatwright-engine, or run tools/build_native.py in a checkout."
            ) from error
        if len(data) > 65536:
            raise ValueError("Engine bundle manifest exceeds 64 KiB")
        manifest = json.loads(data, object_pairs_hook=_object)
        if (
            type(manifest) is not dict
            or set(manifest) != {"format", "version", "native", "wasm"}
            or manifest["format"] != "beatwright.shared_engine_bundle"
            or type(manifest["version"]) is not int
            or manifest["version"] != 1
        ):
            raise ValueError("Unsupported shared engine bundle manifest")
        native, _, native_hash = _artifact(path.parent, manifest["native"], 64 * 1024 * 1024)
        if not native.name.endswith(importlib.machinery.EXTENSION_SUFFIXES[0]):
            raise ValueError("Native engine must be a compiled extension for this Python version")
        _, wasm, wasm_hash = _artifact(path.parent, manifest["wasm"], 8 * 1024 * 1024)
        if not wasm.startswith(b"\0asm\x01\0\0\0"):
            raise ValueError("Engine Wasm artifact has an unsupported header")
        scripts = tuple(
            (name, (PACKAGE / "preview" / "web" / name).read_bytes())
            for name in web_files.SHARED_SCRIPTS
        )
        _active = EngineBundle(path, native, native_hash, wasm, wasm_hash, scripts)
        return _active


def native_module() -> ModuleType:
    """Load the verified extension once and reject a second provider."""
    bundle = engine_bundle()
    with _lock:
        if bundle._module is not None:
            return bundle._module
        name = f"{ENGINE_PACKAGE}.{bundle.native_path.name.split('.', 1)[0]}"
        module = sys.modules.get(name)
        if module is not None:
            raise ValueError(
                "Native evaluator was loaded outside this artifact bundle. Restart Beatwright"
            )
        else:
            _artifact(
                bundle.path.parent,
                {"path": str(bundle.native_path), "sha256": bundle.native_sha256},
                64 * 1024 * 1024,
            )
            spec = importlib.util.spec_from_file_location(name, bundle.native_path)
            if spec is None or spec.loader is None:
                raise ValueError("Cannot load the selected native evaluator")
            try:
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
            except (ImportError, OSError) as error:
                raise ValueError(
                    f"Cannot load native evaluator for Python {sys.version_info[:2]}"
                ) from error
            sys.modules[name] = module
        _artifact(
            bundle.path.parent,
            {"path": str(bundle.native_path), "sha256": bundle.native_sha256},
            64 * 1024 * 1024,
        )
        expected = {
            "provider": "beatwright.native_provider_experimental_v1",
            "resource_domain": "beatwright.resource_domain_v1",
            "decode": "beatwright.decode_v1",
            "fixture": "beatwright.exact_fixture_v1",
            "result": "beatwright.exact_result_v1",
            "diagnostic_barrier": False,
        }
        if module.identity() != expected:
            raise ValueError("Selected native evaluator has an unsupported provider identity")
        from beatwright.render import svg_bounds

        svg_bounds._native_image_bounds = getattr(module, "_image_bounds", None)
        object.__setattr__(bundle, "_module", module)
        return module


def engine_identity() -> EngineIdentity:
    """Report the identity of this process's verified evaluator bundle."""
    return engine_bundle().identity()
