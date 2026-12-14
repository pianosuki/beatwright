"""Check the complete download set and optionally stage it for a release."""

from __future__ import annotations

import argparse
import hashlib
import shutil
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from build_example_archive import EXAMPLES, build_archives
from build_release import dependency_files, verify_core, verify_engine
from check_release_assets import digest
from check_version import ROOT, version

# The only audio in a release comes from tools/make_demo_loop.py.
DEMO_LOOP = "beatwright/demo/loop.wav"
DEMO_SHA256 = "7fedcfd855228ae243156a8c7f935754e655f62f530efc123fa9bde7397455ac"


def check_media(path: Path, *, core: bool) -> None:
    """Reject songs, beatmaps, model files, cached audio and changes to the demo loop."""
    with zipfile.ZipFile(path) as archive:
        if core and archive.namelist().count(DEMO_LOOP) != 1:
            raise ValueError(f"Expected one synthesized demo loop in {path.name}")
        for member in archive.infolist():
            if member.is_dir():
                continue
            name = member.filename
            with archive.open(member) as stream:
                if core and name == DEMO_LOOP:
                    if hashlib.sha256(stream.read(1024 * 1024)).hexdigest() != DEMO_SHA256:
                        raise ValueError("Synthesized demo loop differs from the reviewed audio")
                    continue
                header = stream.read(12)
            if (
                name.lower().endswith(
                    (
                        ".mp3",
                        ".ogg",
                        ".oga",
                        ".opus",
                        ".wav",
                        ".flac",
                        ".m4a",
                        ".aac",
                        ".osz",
                        ".osu",
                        ".onnx",
                        ".safetensors",
                        ".npy",
                        ".npz",
                    )
                )
                or header.startswith((b"ID3", b"OggS", b"fLaC", b"PK\x03\x04", b"\x93NUMPY"))
                or (header.startswith(b"RIFF") and header[8:] == b"WAVE")
                or header[4:8] == b"ftyp"
            ):
                raise ValueError(f"Unexpected media in {path.name}: {name}")


def check(directory: Path) -> dict[str, str]:
    """Require exactly one matched build of every wheel, ZIP and dependency list."""
    release = version()
    core = f"beatwright-{release}-py3-none-any.whl"
    engine = f"beatwright_engine-{release}-cp315-cp315-manylinux_2_34_x86_64.whl"
    archives = [f"beatwright-{name}-{release}.zip" for name in EXAMPLES]
    binaries = [core, engine, *archives]
    dependencies = dependency_files()
    expected = {*binaries, *(f"{name}.sha256" for name in binaries), *dependencies}
    actual = {path.name for path in directory.iterdir()}
    if expected != actual:
        raise ValueError(
            f"Release inventory differs. Missing {sorted(expected - actual)}, "
            f"unexpected {sorted(actual - expected)}. Build in a clean directory."
        )
    for name in sorted(expected):
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Expected a regular release file for {name}")
    for name in binaries:
        checksum = digest(directory / name)
        if (directory / f"{name}.sha256").read_bytes() != f"{checksum}  {name}\n".encode("ascii"):
            raise ValueError(f"Checksum or filename differs for {name}")
    for name, text in dependencies.items():
        if (directory / name).read_bytes() != text.encode():
            raise ValueError(f"{name} differs from the current lock")
    for name in binaries:
        check_media(directory / name, core=name == core)
    verify_core(directory / core)
    verify_engine(directory / engine)
    # Rebuild the ZIPs to catch stale archives with valid checksums.
    with TemporaryDirectory() as work:
        if build_archives(Path(work)):
            raise ValueError("Could not reproduce the example inputs")
        for name in archives:
            if digest(Path(work) / name) != digest(directory / name):
                raise ValueError(f"Example differs from the reviewed sources: {name}")
    return {name: digest(directory / name) for name in sorted(expected)}


def stage(directory: Path, output: Path, notes: str) -> None:
    """Write a new directory with the verified attachments, manifest and release body."""
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"Use a fresh release directory: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as work:
        bundle = Path(work) / "release"
        assets = bundle / "assets"
        # Verify the staged copies because GitHub receives those files.
        assets.mkdir(parents=True)
        for path in directory.iterdir():
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Unexpected release entry: {path.name}")
            shutil.copyfile(path, assets / path.name)
        hashes = check(assets)
        listed = [name for name in hashes if not name.endswith(".sha256")]
        missing = [name for name in listed if f"`{name}`" not in notes]
        if missing:
            raise ValueError(f"Release notes omit {missing}")
        manifest = "".join(f"{sha}  {name}\n" for name, sha in hashes.items())
        (assets / "SHA256SUMS").write_text(manifest, encoding="ascii")
        hashes["SHA256SUMS"] = digest(assets / "SHA256SUMS")
        table = "\n".join(f"| `{name}` | `{sha}` |" for name, sha in hashes.items())
        (bundle / "notes.md").write_text(
            notes.rstrip()
            + "\n\n## Artifact hashes\n\n| Artifact | SHA-256 |\n| --- | --- |\n"
            + table
            + "\n",
            encoding="utf-8",
        )
        bundle.rename(output)


def main() -> None:
    """Verify local builds and prepare the exact set for both release triggers."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    parser.add_argument("--output", type=Path, help="new directory for the release bundle")
    args = parser.parse_args()
    if args.output is None:
        check(args.dist)
    else:
        notes = (ROOT / "docs/releases" / f"{version()}.md").read_text(encoding="utf-8")
        stage(args.dist, args.output, notes)
    print("Verified the two wheels, all example archives and both dependency lists.")


if __name__ == "__main__":
    main()
