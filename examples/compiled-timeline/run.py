"""Compile the square once and inspect two frames in one reader."""

from __future__ import annotations

import argparse
from pathlib import Path
from shutil import copyfile

from PIL import Image

from beatwright.build import compile_timeline, configure_timeline_build
from beatwright.frames import open_timeline
from beatwright.project import init_project
from beatwright.project.assets import import_image


def main() -> None:
    """Create a new example in the directory supplied on the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    folder = parser.parse_args().project
    project = init_project(folder, "Fade", scaffold=True)
    copyfile(Path(__file__).with_name("timeline.py"), folder / "scenes/timeline.py")
    image = folder / "square.png"
    Image.new("RGBA", (128, 128), "orange").save(image)
    art = import_image(folder, project["revision"], "square", image)
    configured = configure_timeline_build(folder, art["revision"], "scenes.timeline")
    compiled = compile_timeline(folder, configured["revision"])
    with open_timeline(folder / "timeline", expected_sha256=compiled["timeline_sha256"]) as frames:
        for time_ms in (250, 1000):
            square = frames.sample(time_ms)["drawables"][0]
            print(f"{time_ms} ms  opacity {square['opacity']:.1f}")


if __name__ == "__main__":
    main()
