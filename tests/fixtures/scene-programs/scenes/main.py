"""Small experimental shared-engine scene with exact-time motion and fade."""

from beatwright.author import BuildContext
from beatwright.model.affine import Space
from beatwright.model.curves import Curve, Ease, Scalar, Tween
from beatwright.model.ir.clocks import ClockView, PlacedBinding, Placement
from beatwright.model.ir.curves import CurveEntry
from beatwright.model.ir.signals import (
    BindingRead,
    EvaluationProgram,
    Kind,
    PackVec2,
    Ref,
    Signal,
    Spatial,
)
from beatwright.model.temporal import ClipClock, ClockDomain, Duration, Instant, Unit
from beatwright.runtime.scene import DrawScene, Rect


def make_scene(ease: Ease = Ease.LINEAR) -> DrawScene:
    """Move and fade a rectangle through the evaluator's signal graph."""
    source = ClockDomain("source_ms", Unit.MILLISECONDS)
    local = ClockDomain("local_ms", Unit.MILLISECONDS)
    canvas = Space("canvas")
    curves = (
        CurveEntry(
            "x",
            Curve(
                source,
                Scalar(180),
                (Tween(source.at(0), source.at(2000), Scalar(180), Scalar(780), ease),),
            ),
        ),
        CurveEntry("y", Curve(source, Scalar(270))),
        CurveEntry(
            "opacity",
            Curve(
                source,
                Scalar(0),
                (Tween(source.at(0), source.at(2000), Scalar(0), Scalar(1), Ease.LINEAR),),
            ),
        ),
    )
    program = EvaluationProgram(
        "shared_engine_rect",
        domains=(source, local),
        curves=curves,
        views=(
            ClockView(
                "view", "source_ms", "local_ms", ClipClock(Duration(2000, Unit.MILLISECONDS))
            ),
        ),
        placements=(Placement("placed", "view", Instant(0)),),
        bindings=tuple(
            PlacedBinding(f"read_{name}", name, "placed") for name in ("x", "y", "opacity")
        ),
        spaces=(canvas,),
        signals=(
            Signal("x", BindingRead("read_x")),
            Signal("y", BindingRead("read_y")),
            Signal("alpha", BindingRead("read_opacity")),
            Signal("xy", PackVec2(Ref("x"), Ref("y"))),
            Signal("center", Spatial(Ref("xy"), "canvas", Kind.POINT)),
        ),
    )
    return DrawScene(
        program,
        "shared_engine_rect",
        "Moving rectangle",
        canvas,
        960,
        540,
        0,
        2000,
        (Rect("moving_rect", Ref("center"), Ref("alpha"), 108, 54, "#2c84d8"),),
    )


def build(ctx: BuildContext) -> DrawScene:
    """Build the evaluator fixture."""
    return make_scene()
