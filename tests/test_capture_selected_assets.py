"""An inactive profile keeps its clip without loading its captured artwork."""

from __future__ import annotations

from fractions import Fraction
from io import BytesIO
from pathlib import Path

from PIL import Image as PillowImage

from beatwright.author import Canvas, Image, Scene, at_ms
from beatwright.model import JsonObject
from beatwright.model.composition import ENCODED_PROFILE
from beatwright.runtime.scene import ImageAsset, validate_draw_scene
from beatwright.targets.osu.canvas import canvas_projection
from beatwright.targets.osu.clip import plan_canvas_scope, prepare_canvas_scope
from beatwright.targets.osu.scene_plan import OsuScenePlan
from test_visibility_scope import PROJECT, _legacy


def test_inactive_profile_image_needs_no_file_sample_or_decode(tmp_path: Path) -> None:
    # The deliberately absent 4 Mi-pixel PNG would fail immediately if read.
    asset = ImageAsset("sha256:" + "a" * 64, "b" * 64, 2048, 2048)
    later = Image("later", (at_ms(100), at_ms(200)), 127, 129, asset.source_ref)
    scene = Scene("inactive", Canvas(127, 129), (later,), compositing_profile=ENCODED_PROFILE)
    inactive = validate_draw_scene(scene.lower(asset_resolver=lambda _: asset).to_dict())
    base = _legacy([("border", "edge", "#ff0000", 0, 20)]).draws["shared"]
    projection = tuple(canvas_projection(PROJECT).items())
    plans = tuple(OsuScenePlan(s, projection, ()) for s in (base, inactive))
    scope = plan_canvas_scope(
        plans,
        allow_static_bake=True,
        selection=((0, 0),),
        window=(Fraction(0), Fraction(20)),
    )
    cost = scope.capture_cost
    assert (cost.scene_samples, cost.native_active_rows, cost.rendered_rows) == (1, 1, 1)
    assert (cost.embedded_assets, cost.image_uses, cost.backend_decode_pixels_upper_bound) == (
        0,
        0,
        0,
    )
    calls = []

    def sample(scene_id: str, time: Fraction) -> JsonObject:
        calls.append((scene_id, time))
        assert scene_id == "shared"
        return {
            "drawables": [
                {
                    "id": "border",
                    "kind": "rect",
                    "width": 127,
                    "height": 129,
                    "center_x": 63.5,
                    "center_y": 64.5,
                    "fill": "#ff0000",
                    "opacity": 1,
                }
            ],
        }

    output, _ = prepare_canvas_scope(plans, scope, directory=tmp_path, sample=sample)
    assert calls == [("shared", 0)]
    left, top = output.bakes[0]["crop"][:2]
    with PillowImage.open(BytesIO(output.assets[0][1])) as image:
        # An inactive composition profile still adds its logical edge clip.
        assert abs(image.getpixel((214 - left, 200 - top))[3] - 108) <= 1
    assert not tuple(tmp_path.iterdir())
