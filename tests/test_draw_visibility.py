"""Per-draw exact visibility and bounded native selection ownership."""

from __future__ import annotations

import copy
import hashlib
import json
import struct
import sys
from fractions import Fraction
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


def _scene() -> DrawScene:
    canvas = Space("canvas")
    program = EvaluationProgram(
        "p",
        spaces=(canvas,),
        signals=(
            Signal("a_center", Constant(Point(10, 20, canvas))),
            Signal("a_opacity", Constant(Scalar(1))),
            Signal("b_center", Constant(Point(30, 40, canvas))),
            Signal("b_opacity", Constant(Scalar(1))),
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
        20,
        (
            Rect("a", Ref("a_center"), Ref("a_opacity"), 10, 10, "#112233", (0, 10)),
            Rect("b", Ref("b_center"), Ref("b_opacity"), 10, 10, "#445566", (10, 20)),
        ),
        version=2,
    )


def _bits(value: int) -> str:
    return struct.pack(">d", value).hex()


class FakeToken:
    def __init__(self: Self) -> None:
        self.cancelled = False

    def cancel(self: Self) -> None:
        self.cancelled = True

    def is_cancelled(self: Self) -> bool:
        return self.cancelled


class Evaluator:
    def __init__(self: Self, domain: SimpleNamespace) -> None:
        self.log = []
        self.live = set()
        self.fail_root = None
        self.fail_select = False
        self.closed = False

    def load(self: Self, plan: bytes) -> str:
        self.plan = plan.decode()
        return "plan"

    def select(
        self: Self, plan: str, outputs: tuple[str, str], token: FakeToken | None = None
    ) -> tuple[str, tuple[()]] | tuple[str, tuple[str, str]]:
        assert plan == "plan" and not self.live
        self.log.append(("select", outputs))
        if self.fail_select:
            self.fail_select = False
            raise RuntimeError("selection failed")
        handle = ("selection", outputs)
        self.live.add(handle)
        return handle

    def evaluate(
        self: Self,
        selection: tuple[str, tuple[()]] | tuple[str, tuple[str, str]],
        batch: bytes,
        token: FakeToken,
    ) -> tuple[str, tuple[()]] | tuple[str, tuple[str, str]]:
        assert selection in self.live and not token.is_cancelled()
        assert tuple(json.loads(batch)["outputs"]) == selection[1]
        self.log.append(("evaluate", selection[1]))
        return ("result", selection[1])

    def read(self: Self, result: tuple[str, tuple[()]] | tuple[str, tuple[str, str]]) -> bytes:
        plan = json.loads(self.plan)
        values = []
        for root in result[1]:
            if root == self.fail_root:
                value = {"type": "scalar", "bits": "7ff0000000000000"}
            elif root.endswith("center"):
                value = {"type": "point", "space": "canvas", "x": _bits(10), "y": _bits(20)}
            else:
                value = {"type": "scalar", "bits": _bits(1)}
            values.append({"output": root, "value": value})
        return json.dumps(
            {
                "format": "beatwright.exact_result",
                "version": 1,
                "author_sha256": plan["author_sha256"],
                "plan_sha256": hashlib.sha256(self.plan.encode()).hexdigest(),
                "results": [{"query_index": 0, "status": "success", "values": values}],
            }
        ).encode()

    def drop(self: Self, handle: tuple[str, tuple[()]] | tuple[str, tuple[str, str]]) -> None:
        self.log.append(("drop", handle))
        if handle[0] == "selection":
            self.live.remove(handle)

    def close(self: Self) -> None:
        self.closed = True
        self.live.clear()


@pytest.fixture
def native(monkeypatch: MonkeyPatch) -> SimpleNamespace:
    module = SimpleNamespace(
        ResourceDomain=lambda **kwargs: SimpleNamespace(
            decode_policy=lambda: {}, selections=kwargs["selections"]
        ),
        Evaluator=Evaluator,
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
        SimpleNamespace(native_module=lambda: module, engine_identity=lambda: {}),
    )
    return module


def test_v2_wire_and_envelope_are_exact() -> None:
    built = _scene()
    assert built.version == 2
    assert built.rects[0].exact_window == (Fraction(0), Fraction(10))
    data = built.to_dict()
    assert validate_draw_scene(data).dumps() == built.dumps()
    assert data["drawables"][0]["exact_window"]["start"] == {"numerator": "0", "denominator": "1"}
    for mutation in (
        lambda row: row.pop("exact_window"),
        lambda row: row["exact_window"]["start"].update(numerator="00"),
        lambda row: row["exact_window"].update(extra=1),
    ):
        bad = copy.deepcopy(data)
        mutation(bad["drawables"][0])
        with pytest.raises(DrawSceneError):
            validate_draw_scene(bad)
    with pytest.raises(DrawSceneError, match="envelope"):
        DrawScene(built.program, "p", "Demo", built.canvas, 320, 180, 0, 21, built.rects, 2)
    with pytest.raises(DrawSceneError, match="requires every"):
        DrawScene(
            built.program,
            "p",
            "Demo",
            built.canvas,
            320,
            180,
            0,
            20,
            (Rect("a", Ref("a_center"), Ref("a_opacity"), 10, 10, "#112233"),),
            2,
        )
    empty = DrawScene(built.program, "p", "Empty", built.canvas, 320, 180, 0, 0, (), 2)
    assert validate_draw_scene(empty.dumps()).rects == ()
    with pytest.raises(DrawSceneError):
        DrawScene(built.program, "p", "Bad", built.canvas, 320, 180, 0, 1, (), 2)
    with pytest.raises(DrawSceneError):
        DrawScene(built.program, "p", "Bad", built.canvas, 320, 180, 0, 20, built.rects, True)


def test_boundary_swap_selection_eviction_and_active_failure(native: SimpleNamespace) -> None:
    with open_native(_scene()) as runtime:
        evaluator = runtime.evaluator
        assert runtime.domain.selections == 1
        assert evaluator.log == []
        assert [r["id"] for r in runtime.sample(0)["drawables"]] == ["a"]
        assert runtime.sample(0, side=Side.LEFT)["drawables"] == []
        assert [r["id"] for r in runtime.sample(10, side=Side.LEFT)["drawables"]] == ["a"]
        evaluator.fail_root = "b_opacity"
        assert [r["id"] for r in runtime.sample(9)["drawables"]] == ["a"]
        with pytest.raises(DrawSceneError, match="Opacity"):
            runtime.sample(10)
        evaluator.fail_root = None
        assert [r["id"] for r in runtime.sample(10)["drawables"]] == ["b"]
        assert runtime.sample(20)["drawables"] == []
        assert [r["id"] for r in runtime.sample(20, side=Side.LEFT)["drawables"]] == ["b"]
        assert [r["id"] for r in runtime.sample(1)["drawables"]] == ["a"]
        selection_ops = [
            op[0]
            for op in evaluator.log
            if op[0] == "select" or (op[0] == "drop" and op[1][0] == "selection")
        ]
        assert selection_ops == ["select", "drop", "select", "drop", "select"]
        assert len(evaluator.live) == 1


def test_failed_select_and_pre_cancel_leave_no_stale_selection(native: SimpleNamespace) -> None:
    with open_native(_scene()) as runtime:
        evaluator = runtime.evaluator
        runtime.sample(1)
        evaluator.fail_select = True
        with pytest.raises(DrawSceneError, match="selection failed"):
            runtime.sample(11)
        assert evaluator.live == set()
        assert runtime.selection is None
        token = FakeToken()
        token.cancel()
        with pytest.raises(DrawSceneError, match="cancelled"):
            runtime.sample(11, token=token)
        assert evaluator.live == set()
        assert [r["id"] for r in runtime.sample(11)["drawables"]] == ["b"]


def test_gap_and_empty_v2_skip_native_evaluation(native: SimpleNamespace) -> None:
    built = _scene()
    gap_scene = DrawScene(
        built.program,
        "p",
        "Gap",
        built.canvas,
        320,
        180,
        0,
        20,
        (
            Rect("a", Ref("a_center"), Ref("a_opacity"), 10, 10, "#112233", (0, 5)),
            built.rects[1],
        ),
        2,
    )
    with open_native(gap_scene) as runtime:
        assert runtime.sample(7)["drawables"] == []
        assert runtime.evaluator.log == []
        assert [row["id"] for row in runtime.sample(5, side=Side.LEFT)["drawables"]] == ["a"]
        before = list(runtime.evaluator.log)
        assert runtime.sample(7)["drawables"] == []
        assert runtime.evaluator.log == before
    empty = DrawScene(built.program, "p", "Empty", built.canvas, 320, 180, 0, 0, (), 2)
    with open_native(empty) as runtime:
        assert runtime.sample(0)["drawables"] == []
        assert runtime.evaluator.log == []


def test_v1_wire_identity_and_empty_root_remains_legal(native: SimpleNamespace) -> None:
    built = _scene()
    v1 = DrawScene(
        built.program,
        "p",
        "Legacy",
        built.canvas,
        320,
        180,
        0,
        20,
        (Rect("a", Ref("a_center"), Ref("a_opacity"), 10, 10, "#112233"),),
    )
    data = v1.to_dict()
    assert data["version"] == 1
    assert "exact_window" not in data["drawables"][0]
    assert validate_draw_scene(v1.dumps()).dumps() == v1.dumps()
    empty = DrawScene(built.program, "p", "Legacy empty", built.canvas, 320, 180, 0, 20, ())
    assert validate_draw_scene(empty.dumps()).version == 1
    with open_native(empty) as runtime:
        assert runtime.evaluator.log == [("select", ())]
        assert runtime.sample(1)["drawables"] == []
        assert ("evaluate", ()) in runtime.evaluator.log


def test_close_cancels_cold_selection_before_waiting_for_sample_lock(
    native: SimpleNamespace,
) -> None:
    import threading

    entered = threading.Event()
    with open_native(_scene()) as session:

        def selecting(plan: str, outputs: tuple[str, str], token: FakeToken) -> None:
            assert token is not None
            entered.set()
            for _ in range(500):
                if token.is_cancelled():
                    raise RuntimeError("cancelled during selection")
                threading.Event().wait(0.01)
            raise AssertionError("selection cancellation was not signalled")

        session.evaluator.select = selecting
        errors = []

        def sample() -> None:
            try:
                session.sample(1)
            except DrawSceneError as error:
                errors.append(str(error))

        thread = threading.Thread(target=sample)
        thread.start()
        assert entered.wait(5)
        session.close()
        thread.join(5)
        assert not thread.is_alive()
        assert errors == ["Native scene evaluation failed: cancelled during selection"]
        assert session.selection is None
