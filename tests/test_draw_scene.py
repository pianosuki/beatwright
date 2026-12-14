"""Contract checks for the experimental shared-engine rectangle scene."""

from __future__ import annotations

import copy
import hashlib
import json
import struct
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Self

import pytest
from pytest import MonkeyPatch

from beatwright.model.affine import Point, Space
from beatwright.model.curves import Scalar
from beatwright.model.ir.signals import Constant, EvaluationProgram, Ref, Signal
from beatwright.model.temporal import Side
from beatwright.runtime.scene import (
    DrawScene,
    DrawSceneError,
    Rect,
    open_native,
    validate_draw_scene,
)


def scene(*, opacity: int = 1, center_space: str = "canvas") -> DrawScene:
    canvas, other = Space("canvas"), Space("other")
    program = EvaluationProgram(
        "p",
        spaces=(canvas, other),
        signals=(
            Signal(
                "center", Constant(Point(100, 80, canvas if center_space == "canvas" else other))
            ),
            Signal("opacity", Constant(Scalar(opacity))),
        ),
    )
    return DrawScene(
        program,
        "p",
        "Demo",
        canvas,
        320,
        180,
        0,
        100,
        (Rect("r", Ref("center"), Ref("opacity"), 20, 10, "#112233"),),
    )


def _bits(value: int) -> str:
    return struct.pack(">d", value).hex()


def test_scene_serializes_its_author_program_once(monkeypatch: MonkeyPatch) -> None:
    from beatwright.model import JsonObject
    from beatwright.model.ir import program_codec

    calls = 0
    original = program_codec._data

    def count(program: EvaluationProgram, limits: program_codec.ProgramWireLimits) -> JsonObject:
        nonlocal calls
        calls += 1
        return original(program, limits)

    monkeypatch.setattr(program_codec, "_data", count)
    draw = scene()
    snapshot = draw.to_dict()
    assert calls == 1
    assert snapshot["author_sha256"] == json.loads(snapshot["plan"])["author_sha256"]
    assert (
        snapshot["author_sha256"]
        == hashlib.sha256(program_codec.program_dumps(draw.program).encode()).hexdigest()
    )
    validate_draw_scene(snapshot)


def test_scene_plan_rejects_duplicate_instruction_fields() -> None:
    snapshot = scene().to_dict()
    plan = snapshot["plan"]
    snapshot["plan"] = plan.replace('"instructions":[{', '"instructions":[{"id":"duplicate",', 1)
    assert snapshot["plan"] != plan
    with pytest.raises(DrawSceneError, match="Duplicate JSON field 'id'"):
        validate_draw_scene(snapshot)


class FakeEvaluator:
    def __init__(self: Self, domain: SimpleNamespace) -> None:
        self.domain = domain
        self.closed = False

    def load(self: Self, payload: bytes) -> str:
        assert type(payload) is bytes
        return "plan"

    def select(self: Self, plan: str, outputs: tuple[str, str]) -> str:
        assert plan == "plan" and outputs == ("center", "opacity")
        return "selection"

    def evaluate(self: Self, selection: str, batch: bytes, token: FakeToken | None = None) -> str:
        assert selection == "selection"
        data = json.loads(batch)
        assert data["queries"][0]["kind"] == "global"
        self.batch = data
        return "result"

    def read(self: Self, result: str) -> bytes:
        assert result == "result"
        plan = json.loads(self.plan)
        return json.dumps(
            {
                "format": "beatwright.exact_result",
                "version": 1,
                "author_sha256": plan["author_sha256"],
                "plan_sha256": hashlib.sha256(self.plan.encode()).hexdigest(),
                "results": [
                    {
                        "query_index": 0,
                        "status": "success",
                        "values": [
                            {
                                "output": "center",
                                "value": {
                                    "type": "point",
                                    "space": "canvas",
                                    "x": _bits(100),
                                    "y": _bits(80),
                                },
                            },
                            {"output": "opacity", "value": {"type": "scalar", "bits": _bits(1)}},
                        ],
                    }
                ],
            }
        ).encode()

    def drop(self: Self, handle: str) -> None:
        assert handle == "result"

    def close(self: Self) -> None:
        self.closed = True


def test_snapshot_roundtrip_and_strict_fields() -> None:
    built = scene()
    data = built.to_dict()
    loaded = validate_draw_scene(data)
    assert loaded.dumps() == built.dumps()
    assert loaded.output_ids == ("center", "opacity")
    assert data["digest"] == hashlib.sha256(data["manifest"].encode()).hexdigest()
    bad = copy.deepcopy(data)
    bad["drawables"][0]["unexpected"] = 1
    with pytest.raises(DrawSceneError, match="Rect v1 fields"):
        validate_draw_scene(bad)
    bad = copy.deepcopy(data)
    bad["exact_window"]["end"]["numerator"] = "101"
    with pytest.raises(DrawSceneError):
        validate_draw_scene(bad)
    bad = copy.deepcopy(data)
    bad["manifest"] += " "
    with pytest.raises(DrawSceneError, match="manifest"):
        validate_draw_scene(bad)


def test_binding_types_and_static_bounds() -> None:
    with pytest.raises(DrawSceneError, match="canvas space"):
        scene(center_space="other")
    with pytest.raises(DrawSceneError, match="positive"):
        Rect("r", Ref("center"), Ref("opacity"), 0, 10, "#112233")
    with pytest.raises(DrawSceneError, match="lowercase"):
        Rect("r", Ref("center"), Ref("opacity"), 20, 10, "#AABBCC")


def test_native_session_exact_query_window_and_failure_atomic(monkeypatch: MonkeyPatch) -> None:
    built = scene()
    module = SimpleNamespace(
        ResourceDomain=lambda **_: SimpleNamespace(decode_policy=lambda: {"profile": "test"}),
        Evaluator=FakeEvaluator,
        CancellationToken=FakeToken,
        RequestError=RuntimeError,
        CancelledError=RuntimeError,
        InvalidHandleError=RuntimeError,
        ClosedError=RuntimeError,
        identity=lambda: {"provider": "test"},
    )
    monkeypatch.setitem(
        sys.modules,
        "beatwright.runtime.engine",
        SimpleNamespace(
            native_module=lambda: module, engine_identity=lambda: {"native_sha256": "test"}
        ),
    )
    with open_native(built) as runtime:
        runtime.evaluator.plan = built.plan
        assert runtime.sample(0, side=Side.LEFT)["drawables"] == []
        frame = runtime.sample(0.5)
        assert frame["drawables"] == [
            {
                "id": "r",
                "kind": "rect",
                "center_x": 100,
                "center_y": 80,
                "width": 20,
                "height": 10,
                "fill": "#112233",
                "opacity": 1,
            }
        ]
        assert runtime.sample(100)["drawables"] == []
        distant = runtime.sample(1 << 1024)
        assert distant["drawables"] == [] and distant["time_ms"] is None
        assert distant["exact_time"]["numerator"] == str(1 << 1024)
        assert len(runtime.sample(100, side=Side.LEFT)["drawables"]) == 1
        original = runtime.evaluator.read
        runtime.evaluator.read = lambda result: original(result).replace(
            b'"space": "canvas"', b'"space": "other"'
        )
        with pytest.raises(DrawSceneError, match="wrong type or space"):
            runtime.sample(0.5)
    assert runtime.evaluator.closed
    with pytest.raises(DrawSceneError, match="closed"):
        runtime.sample(0.5)


class FakeToken:
    def __init__(self: Self) -> None:
        self.event = threading.Event()

    def cancel(self: Self) -> None:
        self.event.set()

    def is_cancelled(self: Self) -> bool:
        return self.event.is_set()


def test_close_signals_an_inflight_native_call_without_waiting_for_its_lock(
    monkeypatch: MonkeyPatch,
) -> None:
    entered = threading.Event()

    class WaitingEvaluator(FakeEvaluator):
        def evaluate(
            self: Self, selection: str, batch: bytes, token: FakeToken | None = None
        ) -> None:
            entered.set()
            assert token.event.wait(5), "close did not signal active call"
            raise RuntimeError("cancelled")

    native = SimpleNamespace(
        ResourceDomain=lambda **_: SimpleNamespace(decode_policy=lambda: {}),
        Evaluator=WaitingEvaluator,
        CancellationToken=FakeToken,
        RequestError=RuntimeError,
        CancelledError=RuntimeError,
        InvalidHandleError=RuntimeError,
        ClosedError=RuntimeError,
        identity=lambda: {},
    )
    monkeypatch.setitem(
        sys.modules,
        "beatwright.runtime.engine",
        SimpleNamespace(native_module=lambda: native, engine_identity=lambda: {}),
    )
    runtime = open_native(scene())
    outcomes = []

    def sample() -> None:
        try:
            runtime.sample(50)
        except DrawSceneError as error:
            outcomes.append(str(error))

    thread = threading.Thread(target=sample)
    thread.start()
    assert entered.wait(5)
    runtime.close()
    thread.join(5)
    assert not thread.is_alive()
    assert outcomes == ["Native scene evaluation failed: cancelled"]
    assert runtime.evaluator.closed


def test_authored_example_snapshot() -> None:
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "tests/fixtures/scene-programs/scenes/main.py"
    spec = importlib.util.spec_from_file_location("shared_engine_example", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    linear = module.make_scene()
    assert validate_draw_scene(linear.dumps()).output_ids == ("center", "alpha")
    assert len(linear.rects) == 1
