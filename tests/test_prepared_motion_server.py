"""Exact step queries traverse the real preview API and its shared proof cache."""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path

import pytest
from fastapi.applications import FastAPI
from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from beatwright.compiler.config import configure_scenes
from beatwright.compiler.registry import PublishedBuild
from beatwright.model import JsonObject
from beatwright.preview import raster_cache as cache_module
from beatwright.preview.app import create_app
from beatwright.project import init_project
from beatwright.runtime.raster_binding import PreparedRasterScene

pytestmark = pytest.mark.integration


def motion_project(tmp_path: Path, cut: str = "Fraction(1, 3)") -> tuple[FastAPI, PublishedBuild]:
    init_project(tmp_path, "Prepared motion")
    path = tmp_path / "project.json"
    data = json.loads(path.read_text())
    data["canvas"] = {"width": 64, "height": 64}
    path.write_text(json.dumps(data))
    (tmp_path / "scenes/main.py").write_text(
        "from fractions import Fraction\n"
        "from beatwright.author import Canvas, Rect, Scene, Transform, at_ms, curve, step\n"
        "from beatwright.model.composition import ENCODED_PROFILE\n"
        "def build(ctx):\n"
        f"    motion = curve((8, 8), (step(at_ms({cut}), (16, 8)),))\n"
        "    return Scene('motion', Canvas(64, 64), (\n"
        "        Rect('moving', (at_ms(0), at_ms(1)), 2, 2, '#d1d1d1',\n"
        "             transform=Transform(position=motion)),\n"
        f"        Rect('later', (at_ms({cut}), at_ms(1)), 2, 2, '#666666',\n"
        "             transform=Transform(position=(24, 8))),\n"
        "    ), compositing_profile=ENCODED_PROFILE)\n"
    )
    configure_scenes(tmp_path, 0, ("scenes.main",), ("scenes",))
    app = create_app(tmp_path)
    registry = app.state.scene_registry
    registry.refresh()
    assert not registry.errors
    build = registry.acquire()
    return app, build


def test_step_queries_keep_exact_sides_visibility_and_cached_proof(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    app, build = motion_project(tmp_path)
    original = cache_module.binding.prepare_build
    misses = []

    def prepare(*args: object, **kwargs: object) -> PreparedRasterScene:
        misses.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(cache_module.binding, "prepare_build", prepare)
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        params = {
            "build": build.id,
            "width": 64,
            "height": 64,
            "css_width": 64,
            "css_height": 64,
            "dpr": 1,
        }
        prepared = client.get("/api/shared-engine/raster-preparation", params=params)
        assert prepared.status_code == 200, prepared.text
        identity = prepared.json()["preparation"]["identity"]
        params["preparation"] = identity

        def frame(
            numerator: str, denominator: str = "1", side: str | None = None
        ) -> list[JsonObject]:
            query = dict(params, numerator=numerator, denominator=denominator)
            if side:
                query["side"] = side
            response = client.get("/api/shared-engine/raster-frame", params=query)
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["preparation"] == identity
            assert result["time"] == {"numerator": numerator, "denominator": denominator}
            assert result["side"] == side
            return result["request"]["layers"]

        before = frame("1", "3", "left")
        after = frame("1", "3", "right")
        assert len(before) == 1
        assert len(after) == 2
        assert before[0]["destination"]["x"] == 7
        assert after[0]["destination"]["x"] == 15
        assert frame("1", "3") == after
        # Distinguish exact rationals which round to the same binary64 value.
        scale = 2**60
        for offset, expected in ((-1, before), (1, after)):
            exact = Fraction(scale + offset, 3 * scale)
            assert frame(str(exact.numerator), str(exact.denominator)) == expected
        assert len(frame("1", side="left")) == 2
        assert frame("1") == []
        assert frame("0", side="left") == []
        assert len(frame("0")) == 1
        assert len(misses) == 1


@pytest.mark.parametrize("denominator", (10**130 + 1, 2**4096 - 1))
def test_published_long_cut_is_reachable_on_every_side(
    tmp_path: Path, monkeypatch: MonkeyPatch, denominator: int
) -> None:
    app, build = motion_project(tmp_path, f"Fraction(1, {denominator})")
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        params = {
            "build": build.id,
            "width": 64,
            "height": 64,
            "css_width": 64,
            "css_height": 64,
            "dpr": 1,
        }
        response = client.get("/api/shared-engine/raster-preparation", params=params)
        assert response.status_code == 200, response.text
        prepared = response.json()["preparation"]
        cut = prepared["membership"][0]["alternatives"][0]["states"][0]["cut"]
        assert cut == {"numerator": "1", "denominator": str(denominator)}
        params.update(preparation=prepared["identity"], **cut)
        for side in ("left", "right", None):
            query = dict(params)
            if side:
                query["side"] = side
            response = client.get("/api/shared-engine/raster-frame", params=query)
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["time"] == cut and result["side"] == side
            layers = result["request"]["layers"]
            assert len(layers) == (1 if side == "left" else 2)
            assert layers[0]["destination"]["x"] == (7 if side == "left" else 15)

        # The direct API accepts and echoes unreduced pairs.
        response = client.get(
            "/api/shared-engine/raster-frame", params=dict(params, numerator="2", denominator="2")
        )
        assert response.status_code == 200, response.text
        assert response.json()["time"] == {"numerator": "2", "denominator": "2"}
        assert response.json()["request"]["layers"] == []

        # Reject an over-limit reduced value before acquiring or preparing a build.
        def forbidden(*args: object, **kwargs: object) -> None:
            pytest.fail("invalid exact query reached preparation")

        with monkeypatch.context() as patch:
            patch.setattr(cache_module.RasterPreparationCache, "get", forbidden)
            for numerator, divisor in ((str(2**4096), "1"), ("1", str(2**4096))):
                response = client.get(
                    "/api/shared-engine/raster-frame",
                    params=dict(params, numerator=numerator, denominator=divisor),
                )
                assert response.status_code == 422, response.text
                assert response.json()["detail"]["code"] == "raster_query_invalid"
            response = client.get(
                "/api/shared-engine/raster-frame",
                params=dict(params, numerator="1", denominator="9" * 1235),
            )
            assert response.status_code == 422
