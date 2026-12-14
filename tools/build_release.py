"""Build the pure-Python and platform wheels, verify them, and hash them.

The core wheel carries the Python package and the compiled preview assets. The
engine wheel carries the native evaluator, the Wasm kernel and the timeline
raster worker with their license notices. Both are built from the same Cargo
workspace version.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import uuid
import zipfile
from email.message import Message
from pathlib import Path, PurePosixPath
from typing import Any, cast

from beatwright import web_files
from build_native import HOST, PACKAGE, ROOT, digest, rust_flags

ENGINE = ROOT / "packages" / "beatwright-engine"
ENGINE_PACKAGE = ENGINE / "beatwright_engine"
GLIBC_FLOOR = (2, 34)
WORKER_LIBRARIES = {"libc.so.6", "libgcc_s.so.1", "libm.so.6", "ld-linux-x86-64.so.2"}
WEB_FILES = (*web_files.PREVIEW_PAGES, *web_files.SHARED_SCRIPTS)
LYRICS_FILES = web_files.LYRICS_PAGES
SBOM_NAMESPACE = uuid.UUID("f2d1a6b4-6a1c-5b7e-9c2d-1f0a3b4c5d6e")


def version() -> str:
    """Read the release version from the Cargo workspace."""
    document = tomllib.loads((ROOT / "Cargo.toml").read_text())
    return cast(str, document["workspace"]["package"]["version"])


def verify_worker(path: Path) -> None:
    """Verify the target platform and linkage of the packaged raster worker."""
    elf = subprocess.check_output(
        ["readelf", "--wide", "--file-header", "--dynamic", "--version-info", path],
        text=True,
    )
    dependencies = set(re.findall(r"\(NEEDED\).*?\[(.*?)\]", elf))
    versions = [
        tuple(map(int, version.split("."))) for version in re.findall(r"Name: GLIBC_([0-9.]+)", elf)
    ]
    if (
        "Advanced Micro Devices X86-64" not in elf
        or not dependencies
        or not dependencies <= WORKER_LIBRARIES
        or not versions
        or max(versions) > GLIBC_FLOOR
        or re.search(r"\((?:RPATH|RUNPATH)\)|Name: GLIBC_PRIVATE", elf)
    ):
        raise ValueError("The timeline worker exceeds the Linux x86-64/glibc 2.34 policy")


def stage_engine(bundle: Path) -> None:
    """Copy the verified bundle beside the extension before Maturin packages it."""
    if not (ENGINE_PACKAGE / "__init__.py").is_file():
        raise ValueError("The engine package source is missing its __init__.py")
    for entry in ENGINE_PACKAGE.iterdir():
        if entry.name == "__init__.py":
            continue
        if entry.is_dir():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    for entry in bundle.iterdir():
        target = ENGINE_PACKAGE / entry.name
        if entry.is_dir():
            shutil.copytree(entry, target)
        else:
            shutil.copy2(entry, target)
    shutil.copyfile(ROOT / "LICENSE", ENGINE / "LICENSE")


def sbom_document(record: dict[str, Any], serial: str) -> dict[str, Any]:
    """Describe every shipped crate with a deterministic document identity."""
    components = [
        {
            "type": "library",
            "name": item["name"],
            "version": item["version"],
            "bom-ref": f"pkg:cargo/{item['name']}@{item['version']}",
            "purl": f"pkg:cargo/{item['name']}@{item['version']}",
            "licenses": [{"expression": item["license"]}],
            "externalReferences": (
                [{"type": "vcs", "url": item["source"]}]
                if item["source"].startswith("registry+")
                else []
            ),
        }
        for item in record["dependencies"]
    ]
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": serial,
        "version": 1,
        "metadata": {
            "component": {
                "type": "library",
                "name": "beatwright-engine",
                "version": version(),
                "bom-ref": f"pkg:pypi/beatwright-engine@{version()}",
            }
        },
        "components": sorted(components, key=lambda item: item["bom-ref"]),
    }


def align_engine_manifest(wheel: Path) -> None:
    """Record the packaged extension's hash in the wheel's bundle manifest.

    Maturin links the extension itself, so its bytes can differ from the bundle
    built by ``build_native.py``. The manifest must match the extension that
    ships in the wheel.
    """
    with zipfile.ZipFile(wheel) as archive:
        manifest = json.loads(archive.read("beatwright_engine/bundle.json"))
        native = f"beatwright_engine/{manifest['native']['path']}"
        digest = hashlib.sha256(archive.read(native)).hexdigest()
        if manifest["native"]["sha256"] == digest:
            return
        manifest["native"]["sha256"] = digest
        build = json.loads(archive.read("beatwright_engine/build.json"))
        build["native_sha256"] = digest
        entries = [(info, archive.read(info.filename)) for info in archive.infolist()]
    replacements = {
        "beatwright_engine/bundle.json": (json.dumps(manifest, indent=2) + "\n").encode(),
        "beatwright_engine/build.json": (json.dumps(build, indent=2) + "\n").encode(),
    }
    with zipfile.ZipFile(wheel, "w") as out:
        for info, data in entries:
            out.writestr(info, replacements.get(info.filename, data))


def normalize_wheel(wheel: Path, sbom: bytes | None) -> None:
    """Rewrite the archive with fixed times, sorted members and a fresh RECORD."""
    normalized = wheel.with_suffix(".tmp")
    with zipfile.ZipFile(wheel) as source, zipfile.ZipFile(normalized, "w") as out:
        (record,) = (name for name in source.namelist() if name.endswith(".dist-info/RECORD"))
        inventory = sorted(
            name
            for name in source.namelist()
            if name.endswith(".cyclonedx.json") or name.endswith(".cdx.json")
        )
        if sbom is not None and len(inventory) != 1:
            raise ValueError("Expected one generated SBOM to replace")
        replacement = inventory[0] if inventory else None
        manifest = io.StringIO(newline="")
        rows = csv.writer(manifest, lineterminator="\n")
        for member in sorted(source.infolist(), key=lambda member: member.filename):
            name = member.filename
            if name == record:
                continue
            if sbom is not None and name in inventory:
                if name != replacement:
                    continue
                member.filename = str(
                    PurePosixPath(replacement).parent / "beatwright.cyclonedx.json"
                )
                name = member.filename
                payload = sbom
            else:
                payload = source.read(member)
            checksum = base64.urlsafe_b64encode(hashlib.sha256(payload).digest())
            rows.writerow((name, f"sha256={checksum.decode('ascii').rstrip('=')}", len(payload)))
            member.date_time = (1980, 1, 1, 0, 0, 0)
            out.writestr(member, payload)
        rows.writerow((record, "", ""))
        member = source.getinfo(record)
        member.date_time = (1980, 1, 1, 0, 0, 0)
        out.writestr(member, manifest.getvalue().encode())
    normalized.replace(wheel)


def canonical(requirement: str) -> str:
    """Normalize a requirement so specifier order does not matter."""
    from packaging.requirements import Requirement

    return str(Requirement(requirement))


def metadata_of(archive: zipfile.ZipFile) -> Message:
    """Return the parsed distribution metadata."""
    from email.parser import Parser

    (name,) = (item for item in archive.namelist() if item.endswith(".dist-info/METADATA"))
    return Parser().parsestr(archive.read(name).decode("utf-8"))


def check_metadata(archive: zipfile.ZipFile, name: str, requires_python: str, tag: str) -> Message:
    """Check identity, interpreter policy, license and wheel tag."""
    from packaging.specifiers import SpecifierSet

    message = metadata_of(archive)
    if message["Name"] != name:
        raise ValueError(f"Wheel name differs from {name}")
    if message["Version"] != version():
        raise ValueError("Wheel version differs from the Cargo workspace")
    actual = message.get_all("Requires-Python") or []
    if len(actual) != 1 or SpecifierSet(actual[0]) != SpecifierSet(requires_python):
        raise ValueError(
            f"{name} wheel Requires-Python {actual!r} differs from {requires_python!r}"
        )
    licenses = [item for item in archive.namelist() if "/licenses/" in item]
    if not licenses:
        raise ValueError("Wheel does not ship a license file")
    wheel_text = archive.read(
        next(item for item in archive.namelist() if item.endswith(".dist-info/WHEEL"))
    ).decode("utf-8")
    if f"\nTag: {tag}\n" not in wheel_text:
        raise ValueError("Wheel tag differs from the platform policy")
    if name == "beatwright":
        (entry,) = (
            item for item in archive.namelist() if item.endswith(".dist-info/entry_points.txt")
        )
        if (
            "[console_scripts]\nbeatwright = beatwright.cli:main"
            not in archive.read(entry).decode()
        ):
            raise ValueError("Wheel console entry point differs from pyproject")
    return message


def verify_core(wheel: Path) -> None:
    """Check the pure-Python wheel contents against the packaging contract."""
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
        message = check_metadata(archive, "beatwright", project["requires-python"], "py3-none-any")
        if any(item.endswith(".so") for item in names):
            raise ValueError("The core wheel must not contain an extension")
        if any("/engine/" in item for item in names):
            raise ValueError("The core wheel must not contain the engine bundle")
        if names.count("beatwright/py.typed") != 1:
            raise ValueError("Expected one py.typed marker in the core wheel")
        expected = {canonical(item) for item in project["dependencies"]}
        for extra, items in project["optional-dependencies"].items():
            expected.update(canonical(f'{item}; extra == "{extra}"') for item in items)
        if {canonical(item) for item in message.get_all("Requires-Dist") or []} != expected:
            raise ValueError("Core wheel dependencies differ from pyproject")
        for directory, files in (
            (Path("preview/web"), WEB_FILES),
            (Path("lyrics/web"), LYRICS_FILES),
        ):
            for name in files:
                local = PACKAGE / directory / name
                if local.is_file():
                    source, member = local, PurePosixPath("beatwright") / directory / name
                else:
                    source = web_files.SHARED_ROOT / name
                    member = PurePosixPath("beatwright") / "web" / name
                if names.count(str(member)) != 1:
                    raise ValueError(f"Expected one {member} in the core wheel")
                if archive.read(str(member)) != source.read_bytes():
                    raise ValueError(f"Compiled asset differs from the source tree: {member}")
        for path in sorted((ROOT / "packages" / "alignment-worker").glob("*.py")):
            if archive.read(f"beatwright/_alignment_worker/{path.name}") != path.read_bytes():
                raise ValueError(f"Alignment worker differs from the source tree: {path.name}")
        for lock in ("worker.txt", "worker.in"):
            if (
                archive.read(f"beatwright/alignment/{lock}")
                != (PACKAGE / "alignment" / lock).read_bytes()
            ):
                raise ValueError(f"Missing or altered alignment dependencies: {lock}")
        guides = ("install.md", "first-scene.md", "beatmap-phrase.md", "python-builds.md")
        for name in (
            *guides,
            *(
                p.relative_to(ROOT / "docs").as_posix()
                for folder in ("agents", "guides")
                for p in sorted((ROOT / "docs" / folder).glob("*.md"))
            ),
            "reference/cli.md",
            "reference/author-api.md",
            "reference/build-api.md",
        ):
            document = f"beatwright/docs/{name}"
            source_path = ROOT / "docs" / ("guides" if name in guides else "") / name
            if names.count(document) != 1 or archive.read(document) != source_path.read_bytes():
                raise ValueError(f"Missing or outdated guide in the core wheel: {document}")


def verify_engine(wheel: Path) -> None:
    """Check the platform wheel contents against the packaging contract."""
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        project = tomllib.loads((ENGINE / "pyproject.toml").read_text())["project"]
        check_metadata(
            archive,
            "beatwright-engine",
            project["requires-python"],
            "cp315-cp315-manylinux_2_34_x86_64",
        )
        prefix = PurePosixPath("beatwright_engine")
        manifest = json.loads(archive.read(str(prefix / "bundle.json")))
        worker = json.loads(archive.read(str(prefix / "timeline-raster.json")))
        record = json.loads(archive.read(str(prefix / "build.json")))
        native = str(prefix / manifest["native"]["path"])
        expected = {
            native: manifest["native"]["sha256"],
            str(prefix / manifest["wasm"]["path"]): manifest["wasm"]["sha256"],
            str(prefix / "beatwright-timeline-raster"): worker["sha256"],
        }
        if not record["dependencies"] or record["profile"] != "release":
            raise ValueError("The wheel requires a release bundle with dependency notices")
        if record["native_sha256"] != manifest["native"]["sha256"]:
            raise ValueError("The native artifact differs from its build record")
        for item in record["dependencies"]:
            directory = f"notices/{item['name']}-{item['version']}"
            expected.update(
                {str(prefix / directory / name): sha for name, sha in item["files"].items()}
            )
        if names.count("beatwright_engine/__init__.py") != 1:
            raise ValueError("Expected one engine package module")
        extensions = [
            item for item in names if item.startswith("beatwright_engine/") and item.endswith(".so")
        ]
        if extensions != [native]:
            raise ValueError("Expected exactly one native evaluator extension")
        if not archive.read(native).startswith(b"\x7fELF"):
            raise ValueError("The native evaluator is not an ELF image")
        if not archive.read(str(prefix / "kernel.wasm")).startswith(b"\0asm\x01\0\0\0"):
            raise ValueError("The Wasm kernel has an unsupported header")
        for member, checksum in expected.items():
            if names.count(member) != 1:
                raise ValueError(f"Expected one {member} in the wheel")
            if hashlib.sha256(archive.read(member)).hexdigest() != checksum:
                raise ValueError(f"Wheel payload differs from the native build: {member}")
        worker_member = str(prefix / "beatwright-timeline-raster")
        if not (archive.getinfo(worker_member).external_attr >> 16) & 0o111:
            raise ValueError("The timeline worker in the wheel must be executable")
        for member in (native, worker_member):
            data = archive.read(member)
            for needle in (str(ROOT).encode(), str(Path.home()).encode()):
                if needle in data:
                    raise ValueError(f"Wheel payload leaks a builder path: {member}")
        sboms = [item for item in names if item.endswith(".cyclonedx.json")]
        if len(sboms) != 1:
            raise ValueError("Expected one CycloneDX SBOM in the engine wheel")
        document = json.loads(archive.read(sboms[0]))
        if len(document["components"]) != len(record["dependencies"]):
            raise ValueError("The SBOM does not describe every shipped crate")
        if document["serialNumber"] != serial_for(record):
            raise ValueError("The SBOM serial is not deterministic")


def serial_for(record: dict[str, Any]) -> str:
    """Derive the SBOM identity from the shipped artifact hashes."""
    identity = "/".join(
        [version(), record["native_sha256"], record["wasm_sha256"], record["worker_sha256"]]
    )
    return f"urn:uuid:{uuid.uuid5(SBOM_NAMESPACE, identity)}"


def build(output: Path) -> list[Path]:
    """Build both wheels into `output` and return them in a stable order."""
    output.mkdir(parents=True, exist_ok=True)
    subprocess.run(["npm", "run", "build"], cwd=ROOT, check=True)
    subprocess.run(
        [sys.executable, str(ROOT / "tools/build_native.py"), "--jobs", str(JOBS)],
        cwd=ROOT,
        # build_native applies rust_flags internally. Set them separately for maturin.
        env={**os.environ, "PYO3_PYTHON": sys.executable},
        check=True,
    )
    bundle = (PACKAGE / "engine").resolve(strict=True)
    verify_worker(bundle / "beatwright-timeline-raster")
    stage_engine(bundle)
    maturin = tomllib.loads((ENGINE / "pyproject.toml").read_text())["build-system"]["requires"][0]
    wheels: list[Path] = []
    with tempfile.TemporaryDirectory(prefix=".wheels-", dir=output) as temporary:
        staging = Path(temporary)
        subprocess.run(
            ["uv", "build", "--wheel", "--out-dir", str(staging)],
            cwd=ROOT,
            check=True,
        )
        subprocess.run(
            [
                "uvx",
                "--from",
                maturin,
                "maturin",
                "build",
                "--release",
                "--locked",
                "--target",
                HOST,
                "--jobs",
                str(JOBS),
                "--interpreter",
                sys.executable,
                "--compatibility",
                "manylinux_2_34",
                "--auditwheel",
                "check",
                "--out",
                str(staging),
            ],
            cwd=ENGINE,
            env={**os.environ, "PYO3_PYTHON": sys.executable, "RUSTFLAGS": rust_flags()},
            check=True,
        )
        if (PACKAGE / "engine").resolve() != bundle:
            raise ValueError("The evaluator bundle changed during packaging. Rerun the build.")
        core = next(item for item in staging.glob("beatwright-*.whl") if "engine" not in item.name)
        engine = next(item for item in staging.glob("beatwright_engine-*.whl"))
        normalize_wheel(core, None)
        align_engine_manifest(engine)
        with zipfile.ZipFile(engine) as archive:
            engine_record = json.loads(archive.read("beatwright_engine/build.json"))
        normalize_wheel(
            engine,
            json.dumps(sbom_document(engine_record, serial_for(engine_record)), indent=2).encode(),
        )
        verify_core(core)
        verify_engine(engine)
        for wheel in (core, engine):
            destination = output / wheel.name
            wheel.replace(destination)
            checksum = hashlib.sha256(destination.read_bytes()).hexdigest()
            destination.with_suffix(destination.suffix + ".sha256").write_text(
                f"{checksum}  {destination.name}\n", encoding="ascii"
            )
            wheels.append(destination)
    for name, body in dependency_files().items():
        (output / name).write_text(body, encoding="utf-8")
    return wheels


def dependency_files() -> dict[str, str]:
    """Keep pip version constraints separate from the hash-checked dependency download."""
    command = [
        "uv",
        "export",
        "--locked",
        "--no-dev",
        "--extra",
        "editor",
        "--extra",
        "alignment",
        "--no-emit-project",
        "--no-emit-local",
        "--no-header",
    ]
    # A hash in a pip constraint enables hash checking for the whole install,
    # including local wheels and the examples' Geomotif dependency.
    pins = subprocess.check_output([*command, "--no-hashes"], cwd=ROOT, text=True)
    hashed = subprocess.check_output(command, cwd=ROOT, text=True)
    return {
        "constraints.txt": f"beatwright=={version()}\nbeatwright-engine=={version()}\n{pins}",
        "dependencies.txt": hashed,
    }


JOBS = 2


def main() -> None:
    """Build, verify, and hash both wheels."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--verify-reproducible", action="store_true")
    args = parser.parse_args()
    global JOBS
    JOBS = args.jobs
    output = args.output.resolve()
    wheels = build(output)
    if args.verify_reproducible:
        with tempfile.TemporaryDirectory(prefix=".rebuild-", dir=output) as temporary:
            second = build(Path(temporary))
            for name in ("constraints.txt", "dependencies.txt"):
                if digest(output / name) != digest(Path(temporary) / name):
                    raise ValueError(f"Dependency export is not reproducible: {name}")
            for first, again in zip(wheels, second, strict=True):
                if first.name != again.name or digest(first) != digest(again):
                    raise ValueError(f"Wheel is not reproducible: {first.name}")
    for wheel in wheels:
        print(wheel)


if __name__ == "__main__":
    main()
