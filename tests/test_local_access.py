from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest
from starlette.types import Receive, Scope, Send

from beatwright.model import JsonObject
from beatwright.preview.local_access import (
    LocalAccessMiddleware,
    authority,
    loopback_host,
    request_error,
)
from beatwright.project import init_project

pytestmark = pytest.mark.integration


def scope(
    *,
    host: bytes = b"127.0.0.1:8765",
    origin: bytes | None = None,
    client: str = "127.0.0.1",
    scheme: str = "http",
    kind: str = "http",
) -> JsonObject:
    headers = [(b"host", host)]
    if origin is not None:
        headers.append((b"origin", origin))
    return {"type": kind, "scheme": scheme, "client": (client, 50000), "headers": headers}


@pytest.mark.parametrize(
    "host",
    ["localhost", "localhost.", "LOCALHOST", "127.0.0.1", "127.3.2.1", "::1", "::ffff:127.0.0.1"],
)
def test_local_bind_hosts(host: str) -> None:
    assert loopback_host(host)


@pytest.mark.parametrize(
    "host",
    [
        "0.0.0.0",
        "::",
        "192.168.1.2",
        "untrusted.invalid",
        "localhost.untrusted.invalid",
        "127.0.0.1.untrusted.invalid",
        "::1%eth0",
        "",
        " localhost",
    ],
)
def test_nonlocal_bind_rejected(host: str) -> None:
    with pytest.raises(ValueError, match="loopback"):
        loopback_host(host)


@pytest.mark.parametrize(
    "value",
    [
        "[::1]junk",
        "[::1]:",
        "[::1]:+80",
        "127.0.0.1:",
        "127.0.0.1:0",
        "127.0.0.1:65536",
        "user@localhost",
        "localhost/path",
        "localhost?x",
        "localhost#x",
        "localhost\\evil",
        "local\nhost",
        "::1",
        "[::1%lo]",
        "",
    ],
)
def test_bad_authorities(value: str) -> None:
    with pytest.raises(ValueError):
        authority(value, "http")


@pytest.mark.parametrize(
    "host,origin,scheme",
    [
        (b"127.0.0.1:8765", b"http://127.0.0.1:8765", "http"),
        (b"[::1]:8765", b"http://[::1]:8765", "ws"),
        (b"localhost", b"http://localhost:80", "http"),
        (b"localhost:443", b"https://localhost", "wss"),
        (b"LOCALHOST.:8765", b"http://localhost.:8765", "http"),
    ],
)
def test_same_origin(host: bytes, origin: bytes, scheme: str) -> None:
    assert request_error(scope(host=host, origin=origin, scheme=scheme)) is None
    assert request_error(scope(host=host, scheme=scheme)) is None


@pytest.mark.parametrize(
    "origin",
    [
        b"https://untrusted.invalid",
        b"null",
        b"http://127.0.0.1:8765?",
        b"http://127.0.0.1:8765#",
        b"",
        b"http://localhost:8765",
        b"http://127.0.0.1:8766",
        b"https://127.0.0.1:8765",
        b"http://127.0.0.1:8765/",
        b"http://user@127.0.0.1:8765",
        b"http://127.0.0.1:8765?x",
        b"http://127.0.0.1:8765#x",
        b"http://127.0.0.1:8765\n",
        b"http://[::1]junk",
        b"\xff",
    ],
)
def test_foreign_or_malformed_origin(origin: bytes) -> None:
    assert request_error(scope(origin=origin))[0] == 403


def test_duplicate_headers_remote_clients_and_fetch_metadata() -> None:
    for header, value in [(b"host", b"127.0.0.1:8765"), (b"origin", b"http://127.0.0.1:8765")]:
        request = scope(origin=b"http://127.0.0.1:8765")
        request["headers"].append((header, value))
        assert request_error(request)
    assert request_error(scope(client="192.0.2.1"))[0] == 403
    for site in [b"cross-site", b"same-site", b"invalid"]:
        request = scope()
        request["headers"].append((b"sec-fetch-site", site))
        assert request_error(request)[0] == 403
    request = scope()
    request["headers"].extend(
        [(b"x-forwarded-host", b"untrusted.invalid"), (b"sec-fetch-site", b"same-origin")]
    )
    assert request_error(request) is None


def test_denial_happens_before_application_or_websocket_accept() -> None:
    messages = []

    async def inner(scope: Scope, receive: Receive, send: Send) -> None:
        raise AssertionError("Denied caller reached the application")

    async def send(message: JsonObject) -> None:
        messages.append(message)

    asyncio.run(
        LocalAccessMiddleware(inner)(
            scope(origin=b"https://untrusted.invalid", kind="websocket"), None, send
        )
    )
    assert messages == [
        {
            "type": "websocket.close",
            "code": 1008,
            "reason": "Open the preview from this server's own address",
        }
    ]


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.0.2.1"])
def test_cli_rejects_remote_binding_without_starting_server(tmp_path: Path, host: str) -> None:
    project = tmp_path / "project"
    init_project(project, "Local only")
    args = [sys.executable, "-m", "beatwright.cli", "preview", str(project), "--json"]
    result = subprocess.run([*args, "--host", host], capture_output=True, text=True, timeout=10)
    assert result.returncode == 1
    assert "loopback" in json.loads(result.stderr)["error"]["message"]


def test_domain_trailing_dot_does_not_merge_origins() -> None:
    assert request_error(scope(host=b"localhost.:8765", origin=b"http://localhost:8765"))[0] == 403
    assert request_error(scope(host=b"localhost:8765", origin=b"http://localhost.:8765"))[0] == 403


@pytest.mark.parametrize("site", [b"same-site", b"cross-site"])
def test_preview_navigation_from_links_and_extensions(site: bytes) -> None:
    request = scope()
    request.update(path="/", method="GET")
    request["headers"] += [
        (b"sec-fetch-site", site),
        (b"sec-fetch-mode", b"navigate"),
        (b"sec-fetch-dest", b"document"),
    ]
    assert request_error(request) is None


@pytest.mark.parametrize(
    "changed",
    [
        {"path": "/api/state"},
        {"path": "/api/workspace/status"},
        {"method": "POST"},
        {"method": "HEAD"},
        {"type": "websocket"},
        {"mode": b"cors"},
        {"dest": b"iframe"},
        {"dest": b"empty"},
        {"origin": b"http://untrusted.invalid"},
        {"site": b"invalid"},
    ],
)
def test_navigation_exception_cannot_bypass_api_or_frame_boundary(
    changed: dict[str, object],
) -> None:
    request = scope(origin=changed.get("origin"))
    request.update(path="/", method="GET")
    request.update(
        {key: value for key, value in changed.items() if key in {"path", "method", "type"}}
    )
    request["headers"] += [
        (b"sec-fetch-site", changed.get("site", b"cross-site")),
        (b"sec-fetch-mode", changed.get("mode", b"navigate")),
        (b"sec-fetch-dest", changed.get("dest", b"document")),
    ]
    assert request_error(request)[0] == 403
