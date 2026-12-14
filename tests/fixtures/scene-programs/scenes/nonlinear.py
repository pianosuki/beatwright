"""Interior-easing probe for the shared evaluator; export may refuse it."""

from beatwright.author import BuildContext
from beatwright.model.curves import Ease
from beatwright.runtime.scene import DrawScene

from .main import make_scene


def build(ctx: BuildContext) -> DrawScene:
    """Build the evaluator fixture with nonlinear easing."""
    return make_scene(Ease.OUT_QUAD)
