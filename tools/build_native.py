"""Build the paired native/Wasm evaluator and viewport worker from this checkout."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import importlib.machinery
import json
import os
import platform
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path
from typing import TypedDict, cast

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "beatwright"
HOST = "x86_64-unknown-linux-gnu"
WASM = "wasm32-unknown-unknown"


class _CargoPackage(TypedDict):
    name: str
    version: str
    manifest_path: str
    license_file: str | None
    license: str | None
    source: str | None


class _CargoMetadata(TypedDict):
    target_directory: str
    packages: list[_CargoPackage]


class _Notice(TypedDict):
    name: str
    version: str
    license: str | None
    source: str
    files: dict[str, str]


class _Artifact(TypedDict):
    path: str
    sha256: str


class _Bundle(TypedDict):
    format: str
    version: int
    native: _Artifact
    wasm: _Artifact


def rust_flags() -> str:
    """Keep builder paths out of shipped binaries so separate homes agree."""
    cargo_home = Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo")
    flags = [
        f"--remap-path-prefix={ROOT}=/build/beatwright",
        f"--remap-path-prefix={cargo_home}=/cargo",
    ]
    existing = os.environ.get("RUSTFLAGS")
    return " ".join([*flags, existing]) if existing else " ".join(flags)


def digest(path: Path) -> str:
    """Hash an artifact without loading it into memory."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def source_identity() -> str:
    """Hash the Rust sources and toolchain inputs that identify the engine build."""
    files = [Path(__file__), ROOT / "Cargo.toml", ROOT / "Cargo.lock", ROOT / "rust-toolchain.toml"]
    for root in (ROOT / "crates", ROOT / "vendor"):
        for directory, folders, names in os.walk(root):
            folders[:] = sorted(name for name in folders if name not in {"target", ".git"})
            files.extend(
                Path(directory) / name
                for name in names
                if name.endswith(".rs") or name in {"Cargo.toml", "Cargo.toml.orig"}
            )
    records = {path.relative_to(ROOT).as_posix(): digest(path) for path in sorted(files)}
    return hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest()


def run(*arguments: str, env: dict[str, str]) -> None:
    """Run a checked command at the repository root."""
    subprocess.run(arguments, cwd=ROOT, env=env, check=True)


def metadata(env: dict[str, str]) -> _CargoMetadata:
    """Read Cargo package and dependency metadata from the locked workspace."""
    raw = subprocess.check_output(
        ["cargo", "metadata", "--locked", "--format-version", "1"], cwd=ROOT, env=env
    )
    return cast(_CargoMetadata, json.loads(raw))


def notices(packages: list[_CargoPackage], destination: Path) -> list[_Notice]:
    """Copy dependency license files and record their content hashes."""
    inventory: list[_Notice] = []
    for package in sorted(packages, key=lambda item: (item["name"], item["version"])):
        if package["name"].startswith("beatwright-"):
            continue
        source = Path(package["manifest_path"]).parent
        files = sorted(
            path
            for path in source.iterdir()
            if path.is_file()
            and path.name.upper().startswith(("LICENSE", "COPYING", "NOTICE", "UNLICENSE"))
        )
        if license_file := package.get("license_file"):
            explicit = source / license_file
            if explicit not in files:
                files.append(explicit)
        patch = source / "BEATWRIGHT-PATCH.md"
        if patch.is_file():
            files.append(patch)
        if not files:
            raise ValueError(f"Missing license text for {package['name']} {package['version']}")
        target = destination / f"{package['name']}-{package['version']}"
        target.mkdir(parents=True)
        copied = {}
        for path in files:
            shutil.copyfile(path, target / path.name)
            copied[path.name] = digest(target / path.name)
        inventory.append(
            {
                "name": package["name"],
                "version": package["version"],
                "license": package["license"],
                "source": package["source"] or "vendored",
                "files": copied,
            }
        )
    return inventory


def publish(stage: Path, destination: Path) -> None:
    """Switch the engine pointer to the completed build under an advisory lock."""
    version = stage.parent.parent / digest(stage / "build.json")
    lock_path = version.with_name(".publish.lock")
    with lock_path.open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if destination.exists() and not destination.is_symlink():
            raise ValueError(
                f"Move the existing engine directory before updating it: {destination}"
            )
        if not version.exists():
            stage.rename(version)
        with tempfile.TemporaryDirectory(prefix=".engine-", dir=destination.parent) as temporary:
            pointer = Path(temporary) / "engine"
            pointer.symlink_to(
                os.path.relpath(version, destination.parent), target_is_directory=True
            )
            pointer.replace(destination)


def main() -> None:
    """Build and publish the native and Wasm artifacts with their license notices."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("dev", "release"), default="release")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--minimum-free-gib", type=float, default=2)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if not 0 < args.minimum_free_gib < float("inf"):
        parser.error("--minimum-free-gib must be finite and positive")
    if sys.platform != "linux" or platform.machine() != "x86_64":
        parser.error("The release build requires Linux x86-64")
    if (
        sys.implementation.name != "cpython"
        or sys.version_info[:2] != (3, 15)
        or sysconfig.get_config_var("Py_GIL_DISABLED")
    ):
        parser.error("Use standard-GIL CPython 3.15")
    if shutil.which("cargo") is None:
        parser.error("Install Rust with rustup and add cargo to PATH; see CONTRIBUTING.md")
    free = shutil.disk_usage(ROOT).free
    if free < args.minimum_free_gib * 1024**3:
        parser.error(
            f"Native build needs {args.minimum_free_gib:g} GiB free; {free / 1024**3:.1f} GiB available"
        )

    env = {**os.environ, "PYO3_PYTHON": sys.executable, "RUSTFLAGS": rust_flags()}
    before = source_identity()
    common = ("--locked", "--profile", args.profile, "--jobs", str(args.jobs))
    run(
        "cargo",
        "build",
        "-p",
        "beatwright-native",
        "-p",
        "beatwright-timeline-raster",
        "--target",
        HOST,
        *common,
        env=env,
    )
    run(
        "cargo",
        "build",
        "-p",
        "beatwright-evaluator",
        "--target",
        WASM,
        "--features",
        "owned-bridge",
        "--locked",
        "--release",
        "--jobs",
        str(args.jobs),
        env=env,
    )
    build = metadata(env)
    target = Path(build["target_directory"])
    profile = "debug" if args.profile == "dev" else "release"
    native = target / HOST / profile / "libbeatwright_native.so"
    wasm = target / WASM / "release" / "beatwright_evaluator.wasm"
    worker = target / HOST / profile / "beatwright-timeline-raster"
    if source_identity() != before:
        raise ValueError("Rust sources changed during the build; rerun against a stable checkout")

    suffix = importlib.machinery.EXTENSION_SUFFIXES[0]
    native_name = "native" + suffix
    output = ROOT / "build" / "engine"
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".engine-", dir=output) as temporary:
        stage = Path(temporary) / "bundle"
        stage.mkdir()
        shutil.copy2(native, stage / native_name)
        shutil.copyfile(wasm, stage / "kernel.wasm")
        shutil.copy2(worker, stage / worker.name)
        inventory = notices(build["packages"], stage / "notices")
        bundle: _Bundle = {
            "format": "beatwright.shared_engine_bundle",
            "version": 1,
            "native": {"path": native_name, "sha256": digest(stage / native_name)},
            "wasm": {"path": "kernel.wasm", "sha256": digest(stage / "kernel.wasm")},
        }
        (stage / "bundle.json").write_text(json.dumps(bundle, indent=2) + "\n")
        identity = {
            "profile": subprocess.check_output(
                [str(stage / worker.name), "--identity"], text=True
            ).strip(),
            "sha256": digest(stage / worker.name),
        }
        (stage / "timeline-raster.json").write_text(json.dumps(identity, indent=2) + "\n")
        record = {
            "source_sha256": before,
            "cargo_lock_sha256": digest(ROOT / "Cargo.lock"),
            "rustc": subprocess.check_output(
                ["rustc", "--version"], cwd=ROOT, env=env, text=True
            ).strip(),
            "python": platform.python_version(),
            "profile": args.profile,
            "native_sha256": bundle["native"]["sha256"],
            "wasm_sha256": bundle["wasm"]["sha256"],
            "worker_sha256": identity["sha256"],
            "dependencies": inventory,
        }
        (stage / "build.json").write_text(json.dumps(record, indent=2) + "\n")
        publish(stage, PACKAGE / "engine")
    print(f"Built engine: {PACKAGE / 'engine' / 'bundle.json'}")


if __name__ == "__main__":
    main()
