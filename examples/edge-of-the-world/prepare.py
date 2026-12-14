"""Prepare Edge of the World from its original .osz."""

from __future__ import annotations

import argparse
import zipfile
from pathlib import Path

from beatwright.imports.beatmap import read_mapset_media

BEATMAP_ID = 5796914
AUDIO_BYTES = 7517997
AUDIO_SHA256 = "e35f1c3e659ef827b9e49de8d3a25cc1aa3157cb8a3fe99ec2a47017b51f24e1"


def prepare(source: Path, destination: Path) -> None:
    """Save the Duality difficulty and its original recording in a fresh directory."""
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("Choose an empty destination directory")
    media = read_mapset_media(
        source, beatmap_id=BEATMAP_ID, audio_bytes=AUDIO_BYTES, audio_sha256=AUDIO_SHA256
    )
    media.write_to(destination)


def main() -> None:
    """Read the mapset and destination from the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Original Edge of the World .osz from osu!")
    parser.add_argument("destination", type=Path, help="New directory for the example media")
    arguments = parser.parse_args()
    try:
        prepare(arguments.source.resolve(), arguments.destination.resolve())
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
