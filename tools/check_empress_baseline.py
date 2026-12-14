"""Check The Empress delivery against the 1.0.0 baseline.

Start with the original ``.osz``, prepare a fresh project, compile its timeline
and build the osu! package. Compare the storyboard, lyric tables, manifest
payload and three sampled frames with the pins in ``docs/releases/1.0.0.md``.
Use the release storyboard as the reference because osu! rewrites the mapset's
own ``.osb`` on the first in-game save.

Print the manifest's engine consumers, source signature and timeline digest
for reference. Front-end assets and captured scenes can change those fields
without changing the delivered files.

Run it before a release and after any change to the lyric score or the scene:

    python tools/check_empress_baseline.py /path/to/original.osz --work /var/tmp/empress

Allow ten to fifteen minutes to regenerate the textures and compile the
227-page timeline.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREPARE = ROOT / "examples" / "the-empress" / "prepare.py"
ARTIFACTS = {
    "build/osu/beatwright.osb": "bd3e23c9425ad17d69615e785bc5db0378689d2aa3d7be546c33474cffe84d06",
    "data/lyric_words.json": "14bf5a99fa24095f83b944f15fbdd2d1efc40ef3e330b5b104d9330639b2a2df",
    "data/lyric_lights.json": "6e5ce20cbc6030f8902c1364425773732c8badd48b8f82f610406c7e72862a60",
}
MANIFEST_PAYLOAD_SHA256 = "c7767315979fbaf937147bff75d0d42dbc8c6764e2770b804bd83c6b60409edb"
MANIFEST_FIELDS = (
    "schema_version",
    "target",
    "files",
    "osb_bytes",
    "asset_bytes",
    "asset_files",
    "command_count",
    "profile",
    "sprites",
    "budget_headroom_bytes",
    "projected_complete_map_bytes",
    "size_projection_note",
    "source_audio_bytes",
)
PROVENANCE_FIELDS = ("shared_engine", "source_signature", "timeline_manifest_sha256")
FRAMES = {
    0: "c06ff1c9d791b801f0113818cf08a5f36e1015d01bfba6c672317360e22e7269",
    202643: "1e2091a089167b6fe90f8da61e403e7d927a79d41d75501869ff249376844960",
    275000: "d784451a7b4bd8f9b85e44cfc5e13d2af4d01aa6f02cac2ea719870a16bf3776",
}


def digest(path: Path) -> str:
    """The SHA-256 of one file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(command: list[str]) -> None:
    """Run one step, printing it first."""
    print("+", " ".join(command), flush=True)
    subprocess.run(command, check=True, cwd=ROOT)


def check(work: Path) -> list[str]:
    """Compare the rebuilt artifacts and return the mismatches."""
    problems: list[str] = []
    for name, expected in ARTIFACTS.items():
        path = work / name
        if not path.is_file():
            problems.append(f"{name}: missing")
            continue
        actual = digest(path)
        if actual != expected:
            problems.append(f"{name}: {actual} != {expected}")
    manifest_path = work / "build" / "osu" / "manifest.json"
    if not manifest_path.is_file():
        problems.append("build/osu/manifest.json: missing")
    else:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        payload = {key: manifest[key] for key in MANIFEST_FIELDS}
        actual = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        if actual != MANIFEST_PAYLOAD_SHA256:
            problems.append(f"manifest payload: {actual} != {MANIFEST_PAYLOAD_SHA256}")
        for key in PROVENANCE_FIELDS:
            print(f"provenance {key}: {json.dumps(manifest[key], sort_keys=True)}", flush=True)
    for time_ms, expected in FRAMES.items():
        path = work / f"frame-{time_ms}.svg"
        actual = digest(path)
        if actual != expected:
            problems.append(f"frame {time_ms}: {actual} != {expected}")
    return problems


def main() -> int:
    """Prepare, build and compare the reference artifacts."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="The original The Empress .osz")
    parser.add_argument("--work", type=Path, required=True, help="Empty working directory")
    parser.add_argument("--keep", action="store_true", help="Keep the rebuilt project")
    arguments = parser.parse_args()
    work: Path = arguments.work.resolve()
    if work.exists() and any(work.iterdir()):
        parser.exit(1, f"{work} is not empty\n")
    work.mkdir(parents=True, exist_ok=True)
    python = sys.executable
    run([python, str(PREPARE), str(arguments.source.resolve()), str(work)])
    run(
        [
            python,
            "-c",
            "from beatwright.cli import main; main()",
            "timeline",
            "compile",
            str(work),
            "--revision",
            "current",
        ]
    )
    run(
        [
            python,
            "-c",
            "from beatwright.cli import main; main()",
            "build",
            "osu",
            str(work),
            "--output",
            str(work / "build" / "osu"),
        ]
    )
    for time_ms in FRAMES:
        run(
            [
                python,
                "-c",
                "from beatwright.cli import main; main()",
                "render-still",
                str(work),
                str(time_ms),
                str(work / f"frame-{time_ms}.svg"),
                "--timeline",
                str(work / "timeline"),
            ]
        )
    problems = check(work)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        print("The rebuild differs from the 1.0.0 baseline", file=sys.stderr)
        return 1
    print("The rebuild matches the 1.0.0 baseline")
    if not arguments.keep:
        shutil.rmtree(work)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
