"""The prepared coverage route returns only the verified path for its exact grid."""

import hashlib
from pathlib import Path

from fastapi.testclient import TestClient

import test_prepared_path_binding as path_support
from beatwright.compiler.config import configure_scenes
from beatwright.preview.app import create_app
from beatwright.project import init_project
from beatwright.runtime.path_binding import PATH_PROFILE, capture_path

pytestmark = path_support.pytestmark


def test_path_binary_coverage_has_exact_build_grid_preparation_and_source(tmp_path: Path) -> None:
    init_project(tmp_path, "Prepared path")
    path_support.set_canvas(tmp_path, 120, 80)
    (tmp_path / path_support.ENTRY).write_text(path_support.SOURCE)
    configure_scenes(tmp_path, 0, ("scenes.main",), ("scenes",))
    app = create_app(tmp_path)
    registry = app.state.scene_registry
    registry.refresh()
    assert not registry.errors
    build = registry.acquire()
    (plane,) = capture_path(build, path_support.ENTRY, "ribbon").planes
    grid = {
        "build": build.id,
        "width": 240,
        "height": 160,
        "css_width": 120,
        "css_height": 80,
        "dpr": 2,
    }
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        response = client.get("/api/shared-engine/raster-preparation", params=grid)
        assert response.status_code == 200, response.text
        prepared = response.json()["preparation"]
        (relation,) = prepared["alpha_bindings"]
        assert relation["producer_profile"] == PATH_PROFILE
        assert relation["sha256"] == plane.sha256
        query = dict(grid, preparation=prepared["identity"], source=plane.sha256)
        endpoint = "/api/shared-engine/raster-coverage"
        response = client.get(endpoint, params=query)
        assert response.status_code == 200, response.text
        assert hashlib.sha256(response.content).hexdigest() == plane.sha256
        assert response.headers["content-length"] == str(plane.width * plane.height)
        assert response.headers["content-type"] == "application/octet-stream"
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["etag"] == f'"{plane.sha256}"'
        for changes, status in (
            ({"source": "0" * 64}, 404),
            ({"preparation": "0" * 64}, 409),
            ({"build": "retired"}, 409),
            ({"width": 264, "css_width": 132}, 409),
        ):
            result = client.get(endpoint, params=dict(query, **changes))
            assert result.status_code == status, result.text
