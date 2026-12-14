from __future__ import annotations

import gzip
import hashlib
import json
import os
from fractions import Fraction
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Self

import pytest
from pytest import MonkeyPatch

from beatwright.model import JsonObject
from beatwright.runtime.timeline import (
    TimelineIndex,
    TimelineSession,
    load_timeline,
    read_timeline_page,
)


def test_page_selection_at_exact_boundaries_and_on_reverse_seek() -> None:
    pages = [
        {"rows": [{"start_ms": 0, "end_ms": 4}, {"start_ms": 2, "end_ms": 5}]},
        {"rows": [{"start_ms": 4, "end_ms": 8}]},
    ]
    index = TimelineIndex(pages)
    for time, expected in ((0, [0]), (4, [0, 1]), (Fraction(9, 2), [0, 1]), (8, []), (3, [0])):
        assert list(index.pages_at(time)) == expected


def test_timeline_index_names_the_sprite_limit() -> None:
    rows = [{"start_ms": 0, "end_ms": 1} for _ in range(64)]
    with pytest.raises(ValueError, match="16448 sprites; the limit is 16384"):
        TimelineIndex([{"rows": rows} for _ in range(257)])


def test_a_pooled_row_counts_once_per_window() -> None:
    rows = [
        {
            "ordinal": 0,
            "line": 2,
            "id": "ring",
            "start_ms": 0,
            "end_ms": 1200,
            "windows": [[0, 500], [700, 1200]],
        }
    ]
    index = TimelineIndex([{"rows": rows}])
    # Visible in its two windows, invisible across the handover.
    assert list(index.pages_at(0)) == [0]
    assert list(index.pages_at(600)) == []
    assert list(index.pages_at(1199)) == [0]
    with pytest.raises(ValueError, match="ascend disjointly"):
        TimelineIndex([{"rows": [{**rows[0], "windows": [[0, 500], [400, 900]]}]}])
    with pytest.raises(ValueError, match="leaves its sprite span"):
        TimelineIndex([{"rows": [{**rows[0], "windows": [[0, 1300]]}]}])


def test_timeline_index_names_the_sprite_with_the_bad_lifetime() -> None:
    rows = [
        {"ordinal": 0, "line": 2, "id": "ring", "start_ms": 0, "end_ms": 10},
        {"ordinal": 1, "line": 5, "id": "word", "start_ms": -5, "end_ms": 10},
    ]
    with pytest.raises(ValueError, match="Sprite 'word' lifetime must be positive"):
        TimelineIndex([{"rows": rows}])


def test_page_rejects_changed_content_before_scene_validation(tmp_path: Path) -> None:
    digest = "a" * 64
    (tmp_path / f"{digest}.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="bytes do not match"):
        read_timeline_page(tmp_path, {"sha256": digest, "bytes": 2, "rows": []})


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires named pipes")
def test_timeline_refuses_nonregular_input_files(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "manifest.json")
    digest = "a" * 64
    os.mkfifo(tmp_path / f"{digest}.json")
    with pytest.raises(ValueError, match="manifest must be a regular file"):
        load_timeline(tmp_path)
    with pytest.raises(ValueError, match="page must be a regular file"):
        read_timeline_page(tmp_path, {"sha256": digest, "bytes": 2, "rows": []})


def test_manifest_requires_the_authored_drawable_id(tmp_path: Path) -> None:
    artwork = b'{"assets": {}}'
    (tmp_path / "artwork-manifest.json").write_bytes(artwork)
    manifest = {
        "version": 1,
        "source_sha256": "a" * 64,
        "artwork_manifest_sha256": hashlib.sha256(artwork).hexdigest(),
        "canvas": [960, 540],
        "pages": [
            {
                "sha256": "c" * 64,
                "bytes": 2,
                "rows": [
                    {"ordinal": 0, "line": 5, "start_ms": 0, "end_ms": 5, "asset": "image.png"}
                ],
            }
        ],
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid timeline row fields"):
        load_timeline(tmp_path)


def test_manifest_rejects_reordered_inactive_page_rows(tmp_path: Path) -> None:
    artwork = b'{"assets": {}}'
    (tmp_path / "artwork-manifest.json").write_bytes(artwork)
    manifest = {
        "version": 1,
        "source_sha256": "a" * 64,
        "artwork_manifest_sha256": hashlib.sha256(artwork).hexdigest(),
        "canvas": [960, 540],
        "pages": [
            {
                "sha256": digest * 64,
                "bytes": 2,
                "rows": [
                    {
                        "ordinal": ordinal,
                        "line": ordinal + 5,
                        "id": f"item_{ordinal}",
                        "start_ms": ordinal * 100,
                        "end_ms": ordinal * 100 + 5,
                        "asset": "image.png",
                    }
                ],
            }
            for ordinal, digest in enumerate("cd")
        ],
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    _, index, canvas = load_timeline(tmp_path)
    assert canvas == (960, 540)
    assert list(index.pages_at(0)) == [0]
    manifest["pages"][1]["rows"][0]["ordinal"] = 0
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="ordinals"):
        load_timeline(tmp_path)


def test_page_rejects_drawable_identity_different_from_manifest(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    payload = b"{}"
    digest = hashlib.sha256(payload).hexdigest()
    (tmp_path / f"{digest}.json").write_bytes(payload)
    monkeypatch.setattr(
        "beatwright.runtime.scene.validate_draw_scene",
        lambda _: SimpleNamespace(rects=[SimpleNamespace(id="source_9", exact_window=(0, 5))]),
    )
    page = {
        "sha256": digest,
        "bytes": len(payload),
        "rows": [{"ordinal": 0, "start_ms": 0, "end_ms": 5}],
    }
    with pytest.raises(ValueError, match="draw order"):
        read_timeline_page(tmp_path, page)


def test_gzip_timeline_page_checks_encoded_bytes_and_decoded_bound(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    payload = b"{}"
    compressed = gzip.compress(payload, mtime=0)
    encoded_digest = hashlib.sha256(compressed).hexdigest()
    path = tmp_path / f"{encoded_digest}.json.gz"
    path.write_bytes(compressed)
    monkeypatch.setattr(
        "beatwright.runtime.scene.validate_draw_scene",
        lambda value: SimpleNamespace(rects=(), payload=value),
    )
    page = {
        "sha256": hashlib.sha256(payload).hexdigest(),
        "bytes": len(payload),
        "gzip_sha256": encoded_digest,
        "gzip_bytes": len(compressed),
        "rows": [],
    }
    assert read_timeline_page(tmp_path, page).payload == "{}"
    with pytest.raises(ValueError, match="page bytes do not match"):
        read_timeline_page(tmp_path, {**page, "bytes": 1})
    path.write_bytes(compressed[:-1] + b"!")
    with pytest.raises(ValueError, match="gzip bytes do not match"):
        read_timeline_page(tmp_path, page)


def test_timeline_session_reuses_plans_and_streams_over_retention_limit(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    pages = [
        {"bytes": 2, "rows": [{"start_ms": 0, "end_ms": 5}]},
        {"bytes": 2, "rows": [{"start_ms": 4, "end_ms": 8}]},
    ]
    index = TimelineIndex(pages)
    monkeypatch.setattr(
        "beatwright.runtime.timeline._load_timeline", lambda _: ("a" * 64, pages, index, (64, 64))
    )
    monkeypatch.setattr("beatwright.runtime.timeline.MAX_RETAINED_PAGES", 1)
    domain = object()
    monkeypatch.setattr(
        "beatwright.runtime.engine.native_module",
        lambda: SimpleNamespace(ResourceDomain=lambda **_: domain),
    )
    events = []

    class Plan:
        def __init__(self: Self, number: int, shared: bool) -> None:
            self.number = number
            events.append(("open", number, shared))

        def sample(self: Self, clock: int) -> JsonObject:
            return {"drawables": [{"id": self.number, "opacity": 0}]}

        def close(self: Self) -> None:
            events.append(("close", self.number))

        def __enter__(self: Self) -> Self:
            return self

        def __exit__(self: Self, *_: object) -> None:
            self.close()

    def open_page(
        directory: Path, page: JsonObject, canvas: tuple[int, int], *, domain: object | None = None
    ) -> Plan:
        return Plan(pages.index(page), domain is not None)

    monkeypatch.setattr("beatwright.runtime.timeline._open_page", open_page)
    with TimelineSession(tmp_path) as session:
        assert session.sample(0) == session.sample(1)
        assert events == [("open", 0, True)]
        assert [row["id"] for row in session.sample(4)["drawables"]] == [0, 1]
        assert events[1:] == [
            ("close", 0),
            ("open", 0, False),
            ("close", 0),
            ("open", 1, False),
            ("close", 1),
        ]
        assert [row["id"] for row in session.sample(5)["drawables"]] == [1]
    assert events[-2:] == [("open", 1, True), ("close", 1)]
    with pytest.raises(ValueError, match="closed"):
        session.sample(0)


def test_prefetched_page_failure_preserves_serial_plan_order(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    pages = [{"bytes": 2, "rows": [{"start_ms": 0, "end_ms": end}]} for end in (5, 6)]
    index = TimelineIndex(pages)
    monkeypatch.setattr(
        "beatwright.runtime.timeline._load_timeline", lambda _: ("a" * 64, pages, index, (64, 64))
    )
    domain = object()
    monkeypatch.setattr(
        "beatwright.runtime.engine.native_module",
        lambda: SimpleNamespace(ResourceDomain=lambda **_: domain),
    )
    second_read = Event()
    events = []

    def validate(directory: Path, page: JsonObject, canvas: tuple[int, int]) -> JsonObject:
        if page is pages[1]:
            second_read.set()
            raise ValueError("invalid second page")
        return page

    class Plan:
        def sample(self: Self, clock: int) -> JsonObject:
            events.append(("sample", clock))
            return {"drawables": []}

        def close(self: Self) -> None:
            events.append(("close", None))

    def open_native(scene: JsonObject, *, domain: object | None = None) -> Plan:
        assert scene is pages[0] and domain is not None
        assert second_read.wait(5)
        return Plan()

    monkeypatch.setattr("beatwright.runtime.timeline._validated_page", validate)
    monkeypatch.setattr("beatwright.runtime.scene.open_native", open_native)
    with TimelineSession(tmp_path) as session, pytest.raises(ValueError, match="invalid second"):
        session.sample(2)
    assert events == [("sample", 2), ("close", None)]


@pytest.mark.parametrize("bad", [-1, True, 0.5, (256 << 20) + 1])
def test_idle_plan_budget_rejects_noninteger_or_out_of_range_bytes(
    tmp_path: Path, bad: object
) -> None:
    with pytest.raises(ValueError, match="idle_bytes"):
        TimelineSession(tmp_path, idle_bytes=bad)


@pytest.mark.parametrize(
    ("byte_limit", "page_limit", "idle_limit", "idle_count", "opens"),
    [
        (20, 6, 0, 32, [0, 1, 0, 2, 0, 1]),
        (20, 6, 4, 32, [0, 1, 2]),
        (20, 6, 2, 32, [0, 1, 2, 1]),
        (4, 6, 4, 32, [0, 1, 2, 1]),
        (20, 2, 10, 32, [0, 1, 2, 1]),
        (20, 6, 10, 1, [0, 1, 2, 1]),
    ],
)
def test_reverse_seek_reuses_only_the_most_recent_pages_that_fit(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    byte_limit: int,
    page_limit: int,
    idle_limit: int,
    idle_count: int,
    opens: list[int],
) -> None:
    pages = [{"bytes": 2, "rows": [{"start_ms": k, "end_ms": k + 1}]} for k in range(3)]
    index = TimelineIndex(pages)
    monkeypatch.setattr(
        "beatwright.runtime.timeline._load_timeline", lambda _: ("c" * 64, pages, index, (64, 64))
    )
    monkeypatch.setattr("beatwright.runtime.timeline.MAX_RETAINED_PAGES", page_limit)
    monkeypatch.setattr("beatwright.runtime.timeline.MAX_IDLE_PAGES", idle_count)
    monkeypatch.setattr("beatwright.runtime.timeline.MAX_RETAINED_BYTES", byte_limit)
    monkeypatch.setattr(
        "beatwright.runtime.engine.native_module",
        lambda: SimpleNamespace(ResourceDomain=lambda **_: object()),
    )
    live: set[int] = set()
    loaded: list[int] = []

    class Plan:
        def __init__(self: Self, number: int) -> None:
            self.number = number
            assert number not in live
            live.add(number)
            loaded.append(number)
            assert len(live) <= page_limit and 2 * len(live) <= byte_limit

        def sample(self: Self, clock: int) -> JsonObject:
            assert clock == self.number
            return {"drawables": [{"id": self.number, "opacity": 0}]}

        def close(self: Self) -> None:
            live.remove(self.number)

    monkeypatch.setattr(
        "beatwright.runtime.timeline._open_page",
        lambda _, page, canvas, **kwargs: Plan(pages.index(page)),
    )
    with TimelineSession(tmp_path, idle_bytes=idle_limit) as session:
        for t in (0, 1, 0, 2, 0, 1):
            assert [row["id"] for row in session.sample(t)["drawables"]] == [t]
        assert loaded == opens
        assert session.sample(3)["drawables"] == []
        assert 2 * len(live) <= idle_limit and len(live) <= idle_count
    assert not live
