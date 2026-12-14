"""Write projected sprites in paint order, even when they finish out of order."""

from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryFile
from typing import TYPE_CHECKING, Self

from beatwright.runtime.engine import native_module

from .labels import MAX_SPRITES, _validate_label

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from typing import BinaryIO

    from beatwright.model import JsonObject

    from .visits import FittedVisit


_MAX_BYTES = 256 * 1024 * 1024
_TEXTURE = re.compile(r"(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.png")


def _ordered_labels(rows: Iterable[bytes], tagged: dict[int, str]) -> list[str | None]:
    # The native profile validates these declaration prefixes before this scan.
    labels: list[str | None] = []
    offset = 0
    for row in rows:
        if row.startswith((b"Sprite,", b"Animation,")):
            labels.append(tagged.get(offset))
        offset += len(row)
    return labels


def profile_storyboard(path: Path) -> JsonObject:
    """Count the written commands and their peak activity without loading images."""
    profile = getattr(native_module(), "_profile_storyboard", None)
    if profile is None:
        raise ValueError("Update beatwright-engine to profile storyboards")
    result: JsonObject = profile(path.expanduser())
    return result


def estimate_save(path: Path) -> JsonObject:
    """Project the size of an unsaved export under the observed osu!stable rewrite.

    This model accepts the legacy section comments, centered Background
    PNGs and a limited set of linear commands. It assumes a single rewrite
    with the same formatting as the two reference saves.
    """
    estimate = getattr(native_module(), "_estimate_storyboard_save", None)
    if estimate is None:
        raise ValueError("Update beatwright-engine to estimate an editor save")
    result: JsonObject = estimate(path.expanduser())
    return result


def compare_save(before: Path, after: Path) -> JsonObject:
    """Compare linear sprite tracks across a save. Inspect the equivalent field."""
    compare = getattr(native_module(), "_compare_storyboard_save", None)
    if compare is None:
        raise ValueError("Update beatwright-engine to compare saved storyboards")
    result: JsonObject = compare(before.expanduser(), after.expanduser())
    return result


@contextmanager
def sprite_stream(directory: Path, *, byte_limit: int = _MAX_BYTES) -> Iterator[SpriteStream]:
    """Create a sprite stream with a temporary spool in the given directory."""
    if type(byte_limit) is not int or not 1 <= byte_limit <= _MAX_BYTES:
        raise ValueError("Use a storyboard byte limit between 1 byte and 256 MiB")
    with TemporaryFile(mode="w+b", dir=directory) as rows:
        yield SpriteStream(rows, byte_limit)


class SpriteStream:
    """Spool one fitted visit at a time to a private temporary file.

    Open with sprite_stream. Call write_new to publish a checked .osb in a
    trusted directory. Keep images beside it. The writer orders sprites by
    layer, then birth, then submission order. Every sprite uses osu!'s
    Background layer. The layer argument orders groups within that layer.
    """

    def __init__(self: Self, rows: BinaryIO, byte_limit: int) -> None:
        self._limit = byte_limit
        self._index: list[tuple[int, int, int, int, str | None]] = []
        self._rows = rows
        self._finished = False

    def sprite(
        self: Self,
        texture: str,
        motion: FittedVisit,
        *,
        birth: int,
        layer: int = 0,
        colours: bytes = b"",
        compact: bool = False,
        label: str | None = None,
    ) -> int:
        """Queue a centered PNG with optional C commands and source label. Return its byte cost."""
        if self._finished or self._rows.closed:
            raise ValueError("Sprite stream is closed")
        if len(self._index) >= MAX_SPRITES:
            raise ValueError("A storyboard accepts at most 262144 sprites")
        if len(texture) > 240 or not _TEXTURE.fullmatch(texture):
            raise ValueError(
                "Use a relative PNG path with letters, digits, hyphens and underscores"
            )
        if any(type(v) is not int or not -(2**31) <= v < 2**31 for v in (birth, layer)):
            raise ValueError("Layer and birth must be signed 32-bit integers")
        if colours and (
            not colours.endswith(b"\r\n")
            or any(
                not (s.startswith(b" C,") and s.endswith(b"\r\n"))
                for s in colours.splitlines(keepends=True)
            )
        ):
            raise ValueError("Use only CRLF-terminated C commands for sprite colour")
        origin = "0,0" if compact else "320,240"
        header = f'Sprite,Background,Centre,"{texture}",{origin}\r\n'.encode("ascii")
        offset = self._rows.tell()
        length = len(header) + len(motion.commands) + len(colours)
        if offset + length > self._limit:
            raise ValueError("Sprite stream exceeds the storyboard byte limit")
        label = _validate_label(label)
        self._rows.write(header)
        self._rows.write(motion.commands)
        self._rows.write(colours)
        self._index.append((layer, birth, offset, length, label))
        return length

    def write_new(
        self: Self,
        target: Path,
        *,
        prefix: bytes = b"[Events]\r\n",
        suffix: bytes = b"",
        labels_path: Path | None = None,
    ) -> JsonObject:
        """Publish a new storyboard and optional JSON sidecar, then return the profile.

        Prefix includes the events header. A sidecar uses file order and null
        for untagged declarations. If publication fails, the spool stays open
        for another attempt.
        """
        if self._finished or self._rows.closed:
            raise ValueError("Sprite stream is closed")
        if target.suffix.lower() != ".osb":
            raise ValueError("Use an .osb output filename")
        if target.exists() or target.is_symlink():
            raise FileExistsError(
                f"Choose a new storyboard name. An entry already exists at {target}"
            )
        if labels_path is not None and (labels_path.exists() or labels_path.is_symlink()):
            raise FileExistsError(
                f"Choose a new labels filename. An entry already exists at {labels_path}"
            )
        end = self._rows.tell()
        if end + len(prefix) + len(suffix) > self._limit:
            raise ValueError("Completed storyboard exceeds the storyboard byte limit")
        self._finished = True
        published = False
        try:
            with NamedTemporaryFile(dir=target.parent, prefix=".sprites-") as out:
                out.write(prefix)
                tagged: dict[int, str] = {}
                for _, _, offset, length, label in sorted(self._index):
                    self._rows.seek(offset)
                    block = self._rows.read(length)
                    if len(block) != length:
                        raise OSError("Incomplete sprite spool")
                    if labels_path is not None and label is not None:
                        tagged[out.tell()] = label
                    out.write(block)
                out.write(suffix)
                out.flush()
                report = profile_storyboard(Path(out.name))
                if labels_path is None:
                    os.link(out.name, target)
                else:
                    out.seek(0)
                    labels = _ordered_labels(out, tagged)
                    if len(labels) != report["sprites"]:
                        raise ValueError("Sprite label order does not match the storyboard profile")
                    with NamedTemporaryFile(
                        mode="w", encoding="utf-8", dir=labels_path.parent, prefix=".labels-"
                    ) as sidecar:
                        json.dump(
                            {"version": 1, "storyboard_sha256": report["sha256"], "labels": labels},
                            sidecar,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                        sidecar.flush()
                        os.link(sidecar.name, labels_path)
                        try:
                            os.link(out.name, target)
                        except OSError:
                            labels_path.unlink()
                            raise
                published = True
                return report
        finally:
            if not published:
                # The last block in paint order need not be the last one written.
                self._rows.seek(end)
                self._finished = False
