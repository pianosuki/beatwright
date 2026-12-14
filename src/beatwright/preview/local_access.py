"""Keep the preview on its local browser origin."""

from typing import Self
from urllib.parse import urlsplit

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from beatwright.net import loopback_host


def authority(value: str, scheme: str) -> tuple[str, int]:
    """Parse a loopback authority and supply the scheme's default port."""
    if not value or len(value) > 512 or any(ord(c) <= 32 or ord(c) >= 127 for c in value):
        raise ValueError("Invalid local Host header")
    if any(c in value for c in "/\\?#@%") or value.endswith(":"):
        raise ValueError("Invalid local Host header")
    if value.startswith("["):
        closing = value.find("]")
        suffix = value[closing + 1 :] if closing >= 0 else "invalid"
        if closing < 0 or (suffix and (not suffix.startswith(":") or not suffix[1:].isdigit())):
            raise ValueError("Invalid bracketed local Host header")
    parsed = urlsplit("//" + value)
    if not parsed.hostname or parsed.path or parsed.query or parsed.fragment:
        raise ValueError("Invalid local Host header")
    # urlsplit validates bracketed IPs and port bounds. Unbracketed IPv6 is invalid.
    port = parsed.port
    if port == 0:
        raise ValueError("Invalid local port")
    host = loopback_host(parsed.hostname)
    # A domain's trailing dot is significant for web origins, even on loopback.
    if parsed.hostname.lower() == "localhost.":
        host = "localhost."
    return host, port if port is not None else (443 if scheme == "https" else 80)


def request_error(scope: Scope) -> tuple[int, str] | None:
    """Return the HTTP status and reason when a local request must be rejected."""
    client = scope.get("client")
    if not client:
        return 403, "Beatwright accepts local clients only"
    try:
        loopback_host(client[0])
    except ValueError, TypeError:
        return 403, "Beatwright accepts local clients only"
    scheme = scope.get("scheme", "")
    scheme = {"ws": "http", "wss": "https"}.get(scheme, scheme)
    if scheme not in {"http", "https"}:
        return 400, "Invalid local request scheme"
    headers = scope.get("headers", [])
    hosts = [v for k, v in headers if k.lower() == b"host"]
    origins = [v for k, v in headers if k.lower() == b"origin"]
    if len(hosts) != 1:
        return 400, "Supply one local Host header"
    if len(origins) > 1:
        return 403, "Supply at most one same-origin Origin header"
    try:
        target = authority(hosts[0].decode("ascii"), scheme)
    except ValueError, UnicodeError:
        return 400, "Use a valid loopback Host header"
    if origins:
        try:
            origin = origins[0].decode("ascii")
            # An Origin is a scheme and authority, without path, credentials or whitespace.
            if any(ord(c) <= 32 or ord(c) >= 127 for c in origin) or any(c in origin for c in "?#"):
                raise ValueError("Invalid Origin")
            parsed = urlsplit(origin)
            if (
                parsed.scheme not in {"http", "https"}
                or parsed.path
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError("Invalid Origin")
            if parsed.scheme != scheme or authority(parsed.netloc, parsed.scheme) != target:
                raise ValueError("Different origin")
        except ValueError, UnicodeError:
            return 403, "Open the preview from this server's own address"
    # Browsers can omit Origin on cross-site GETs. Native tools omit both headers.
    sites = [v for k, v in headers if k.lower() == b"sec-fetch-site"]
    if len(sites) > 1:
        return 403, "Open the preview from this server's own address"
    if sites and sites[0] not in {b"same-origin", b"none"}:
        modes = [v for k, v in headers if k.lower() == b"sec-fetch-mode"]
        destinations = [v for k, v in headers if k.lower() == b"sec-fetch-dest"]
        # Allow navigation from a link or extension when the request opens the app document.
        entry_navigation = (
            sites[0] in {b"same-site", b"cross-site"}
            and not origins
            and scope["type"] == "http"
            and scope.get("method") == "GET"
            and scope.get("path") == "/"
            and modes == [b"navigate"]
            and destinations == [b"document"]
        )
        if not entry_navigation:
            return 403, "Open the preview from this server's own address"
    return None


class LocalAccessMiddleware:
    """Reject out-of-origin requests before they reach preview handlers."""

    def __init__(self: Self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self: Self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass accepted scopes through and reject invalid HTTP or WebSocket requests."""
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        error = request_error(scope)
        if error is None:
            await self.app(scope, receive, send)
            return
        status, message = error
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008, "reason": message})
        else:
            await JSONResponse(
                {"detail": {"code": "local_access_denied", "message": message}}, status_code=status
            )(scope, receive, send)
