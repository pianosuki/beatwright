"""Typed curve values for the authoring facade and reference preparation.

These generic types support the authoring records and Python reference path. Scene-facing
factories live in ``beatwright.author``.
"""

from beatwright.model.curves.core import (
    BoundLocalCurve,
    BoundPlacedCurve,
    Curve,
    CurveArithmeticError,
    CurveConflict,
    Ease,
    Jump,
    PreparedCurve,
    SourceSpan,
    Step,
    Tween,
)
from beatwright.model.curves.values import Angle, Color, ColorSpace, Scalar, Vec2, deg, rad

__all__ = [
    "Angle",
    "BoundLocalCurve",
    "BoundPlacedCurve",
    "Color",
    "ColorSpace",
    "Curve",
    "CurveArithmeticError",
    "CurveConflict",
    "Ease",
    "Jump",
    "PreparedCurve",
    "Scalar",
    "SourceSpan",
    "Step",
    "Tween",
    "Vec2",
    "deg",
    "rad",
]
