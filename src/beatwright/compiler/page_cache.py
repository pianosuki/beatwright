"""Reuse verified timeline pages when their inputs have not changed."""

from __future__ import annotations

import hashlib
import json
import pickle
import re
from collections.abc import Mapping
from dataclasses import asdict
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Self, cast

from beatwright.runtime.timeline import (
    _read_timeline_file,
    _validate_page_metadata,
    _verification_marker,
)

if TYPE_CHECKING:
    from beatwright.compiler.worker import CodeContext
    from beatwright.model.text import TextRasterTarget

PAGE_CACHE_VERSION = 2
_INPUT_FILE = "page-inputs.json"


def _plain(value: object) -> object:
    """Convert frozen project values into a picklable plain structure."""
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


@cache
def _capture_producer() -> tuple[object, ...]:
    """Return the renderer and engine identities used in page cache keys."""
    from beatwright.render.typography import renderer_signature
    from beatwright.runtime.engine import engine_identity

    return (renderer_signature(), engine_identity())


def page_input_sha256(
    context: CodeContext,
    target: TextRasterTarget,
    run: tuple[tuple[object, int | None], ...],
    first_index: int,
    classes: list[dict[str, object]],
    *,
    authored_ids: tuple[str, ...],
) -> str:
    """Hash every input that changes one lowered page or the rows it publishes."""
    from beatwright.model.authoring import Text as TextRecord

    cue_ids = sorted(
        {
            item.cue_text_id
            for item, _ in run
            if isinstance(item, TextRecord) and item.cue_text_id is not None
        }
    )
    cue_texts = tuple((cue_id, context.cue(cue_id).text) for cue_id in cue_ids)
    font_refs = sorted(
        {
            ref
            for item, _ in run
            if isinstance(item, TextRecord)
            for ref in (item.font, *item.fallback_fonts)
            if ref is not None
        }
    )
    fonts = {}
    for ref in font_refs:
        record = context.imported_fonts.get(ref)
        fonts[ref] = _plain(record) if record is not None else ref
    payload = (
        PAGE_CACHE_VERSION,
        _capture_producer(),
        first_index,
        context.width,
        context.height,
        asdict(target),
        classes,
        run,
        authored_ids,
        cue_texts,
        fonts,
    )
    return hashlib.sha256(pickle.dumps(payload, protocol=5)).hexdigest()


def read_page_index(directory: Path) -> tuple[bytes, dict[str, str]]:
    """Keep the exact index bytes that will be pinned by the project."""
    # 8192 pairs of hex digests plus JSON framing fit in 2 MiB.
    limit = 2 * 1024 * 1024
    raw = _read_timeline_file(directory / _INPUT_FILE, limit, "page index")
    if len(raw) > limit:
        raise ValueError("Timeline page index exceeds 2 MiB")
    index = json.loads(raw)
    if (
        type(index) is not dict
        or index.get("version") != PAGE_CACHE_VERSION
        or type(index.get("pages")) is not dict
        or any(
            type(digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", digest)
            for pair in index["pages"].items()
            for digest in pair
        )
    ):
        raise ValueError("Invalid timeline page index")
    return raw, cast("dict[str, str]", index["pages"])


class PageCache:
    """Verified pages from the project's previous compiled timeline."""

    def __init__(
        self: Self,
        directory: Path,
        inputs: dict[str, str],
        pages: dict[str, dict[str, object]],
    ) -> None:
        self.directory = directory
        self.inputs = inputs
        self.pages = pages

    @classmethod
    def load(
        cls: type[Self],
        directory: Path,
        registration: Mapping[str, object],
        canvas: tuple[int, int],
        *,
        timeline_version: int,
    ) -> Self | None:
        """Read the registered page mapping once, before starting the worker."""
        digest = registration.get("sha256")
        if not isinstance(digest, str) or _verification_marker(directory, digest, canvas) is None:
            return None
        try:
            raw = _read_timeline_file(directory / "manifest.json", 4 * 1024 * 1024, "manifest")
            if hashlib.sha256(raw).hexdigest() != digest:
                return None
            manifest = json.loads(raw)
            if (
                type(manifest) is not dict
                or manifest.get("version") != timeline_version
                or manifest.get("canvas") != list(canvas)
            ):
                return None
            _validate_page_metadata(manifest.get("pages"), compressed=True)
            data, inputs = read_page_index(directory)
            if hashlib.sha256(data).hexdigest() != registration.get("page_inputs_sha256"):
                return None
        except OSError, ValueError:
            return None
        pages = {page["sha256"]: page for page in manifest["pages"]}
        return cls(directory, inputs, pages)

    def worker_record(self: Self) -> dict[str, object]:
        """Pass the checked rows and input mapping without reopening either file."""
        return {"directory": str(self.directory), "inputs": self.inputs, "pages": self.pages}

    def page(self: Self, input_sha256: str) -> dict[str, object] | None:
        """Return the verified page for one input identity."""
        page_sha256 = self.inputs.get(input_sha256)
        return self.pages.get(page_sha256) if page_sha256 is not None else None

    def materialize(self: Self, page: dict[str, object], page_directory: Path) -> bool:
        """Copy a verified page's gzip bytes. Return false if the page needs rebuilding."""
        gzip_sha256 = str(page["gzip_sha256"])
        try:
            compressed = _read_timeline_file(
                self.directory / f"{gzip_sha256}.json.gz", cast("int", page["gzip_bytes"]), "page"
            )
            if (
                len(compressed) != page["gzip_bytes"]
                or hashlib.sha256(compressed).hexdigest() != gzip_sha256
            ):
                return False
        except OSError, ValueError:
            return False
        (page_directory / f"{gzip_sha256}.json.gz").write_bytes(compressed)
        return True


def write_page_index(page_directory: Path, page_inputs: Mapping[str, str]) -> None:
    """Write the input-to-page index beside the new pages."""
    (page_directory / _INPUT_FILE).write_text(
        json.dumps(
            {"version": PAGE_CACHE_VERSION, "pages": dict(page_inputs)},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
