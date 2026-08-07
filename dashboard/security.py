"""Loopback dashboard and extension-bridge request hardening.

The dashboard is intentionally unauthenticated because it is a single-user,
loopback-only application.  That makes browser-origin, Host, and CSRF checks
important: an unrelated web page must not be able to use the user's browser as
an authenticated client for Jobify.  Extension authentication remains the
responsibility of the versioned bridge service; this middleware only provides
its narrow CORS envelope.
"""

from __future__ import annotations

import re
import secrets
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from core.config import get_settings


CSRF_COOKIE = "jobify_csrf"
CSRF_HEADER = "x-csrf-token"
_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_EXTENSION_PREFIX = "/api/extension/v1"
_EXTENSION_ORIGIN = re.compile(r"^chrome-extension://[a-p]{32}$")


def _split_host(value: str) -> tuple[str, int | None] | None:
    """Return a strict host/port pair without accepting URL path tricks."""
    try:
        parsed = urlsplit(f"//{value}")
        if parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
            return None
        return (parsed.hostname or "").lower(), parsed.port
    except ValueError:
        return None


def is_extension_origin(value: str | None) -> bool:
    """Whether *value* is a syntactically valid Chromium extension origin."""
    return bool(value and _EXTENSION_ORIGIN.fullmatch(value))


def _is_bridge_path(path: str) -> bool:
    """Match protocol v1 itself or descendants, never lookalike prefixes."""
    return path == _EXTENSION_PREFIX or path.startswith(_EXTENSION_PREFIX + "/")


def _same_dashboard_origin(origin: str, host_header: str, configured_origin: str) -> bool:
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    request_host = _split_host(host_header)
    if request_host is None:
        return False
    expected = urlsplit(configured_origin)
    origin_port = parsed.port or (443 if parsed.scheme == "https" else 80)
    request_port = request_host[1] or (443 if parsed.scheme == "https" else 80)
    test_client = request_host[0] == "testserver"
    return (
        parsed.scheme == ("http" if test_client else expected.scheme)
        and (parsed.hostname or "").lower() == request_host[0]
        and origin_port == request_port
        and (test_client or request_host == (expected.hostname, expected.port))
        and not parsed.username
        and not parsed.password
        and parsed.path in {"", "/"}
        and not parsed.query
        and not parsed.fragment
    )


def _cookie_value(headers: Headers, name: str) -> str | None:
    for item in headers.get("cookie", "").split(";"):
        key, separator, value = item.strip().partition("=")
        if separator and key == name:
            return value
    return None


class DashboardSecurityMiddleware:
    """Validate loopback requests and add a restrictive response policy."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        method = scope["method"].upper()
        path = scope.get("path", "")
        host = headers.get("host", "")
        origin = headers.get("origin")
        is_bridge = _is_bridge_path(path)

        error = self._validate_request(
            method=method,
            path=path,
            host=host,
            origin=origin,
            headers=headers,
        )
        if error is not None:
            self._apply_headers(error.headers, origin=origin, bridge=is_bridge)
            await error(scope, receive, send)
            return

        # Extension fetch preflights are answered here and never reach a route.
        if is_bridge and method == "OPTIONS":
            response = Response(status_code=204)
            self._apply_headers(response.headers, origin=origin, bridge=True)
            await response(scope, receive, send)
            return

        csrf_cookie = _cookie_value(headers, CSRF_COOKIE)
        issue_csrf = (
            not is_bridge
            and method in {"GET", "HEAD"}
            and "text/html" in headers.get("accept", "")
            and not csrf_cookie
        )
        csrf_value = secrets.token_urlsafe(32) if issue_csrf else None

        async def send_hardened(message):
            if message["type"] == "http.response.start":
                mutable = MutableHeaders(scope=message)
                self._apply_headers(mutable, origin=origin, bridge=is_bridge)
                if csrf_value:
                    mutable.append(
                        "set-cookie",
                        f"{CSRF_COOKIE}={csrf_value}; Path=/; SameSite=Strict",
                    )
            await send(message)

        await self.app(scope, receive, send_hardened)

    @staticmethod
    def _validate_request(
        *, method: str, path: str, host: str, origin: str | None, headers: Headers
    ) -> Response | None:
        settings = get_settings()
        configured = urlsplit(settings.autofill_dashboard_origin)
        actual = _split_host(host)

        # ``testserver`` is Starlette's synthetic TestClient authority and is
        # admitted only through an explicit test-only configuration switch.
        allowed_host = bool(
            actual
            and (
                (
                    actual[0] == "testserver"
                    and settings.dashboard_allow_testserver
                )
                or (
                    actual[0] == "127.0.0.1"
                    and actual[1] == configured.port
                )
            )
        )
        if not allowed_host:
            return JSONResponse({"detail": "Unrecognized dashboard Host"}, status_code=400)

        is_bridge = _is_bridge_path(path)
        if is_bridge:
            if origin is not None and not is_extension_origin(origin):
                return JSONResponse(
                    {"detail": "Extension origin is not allowed"}, status_code=403
                )
            if method == "OPTIONS" and not is_extension_origin(origin):
                return JSONResponse(
                    {"detail": "Extension origin is required"}, status_code=403
                )
            return None

        if origin is not None and not _same_dashboard_origin(
            origin, host, settings.autofill_dashboard_origin
        ):
            return JSONResponse({"detail": "Cross-origin request rejected"}, status_code=403)

        fetch_site = headers.get("sec-fetch-site")
        if fetch_site in {"cross-site", "same-site"}:
            return JSONResponse({"detail": "Cross-site request rejected"}, status_code=403)

        # Browser/HTMX sessions receive a double-submit token on their first GET.
        # Non-browser local API/CLI clients do not acquire this cookie and remain
        # usable without inventing a separate dashboard credential.
        if method in _UNSAFE_METHODS:
            cookie = _cookie_value(headers, CSRF_COOKIE)
            supplied = headers.get(CSRF_HEADER)
            if cookie and (not supplied or not secrets.compare_digest(cookie, supplied)):
                return JSONResponse({"detail": "CSRF validation failed"}, status_code=403)
        return None

    @staticmethod
    def _apply_headers(headers, *, origin: str | None, bridge: bool) -> None:
        headers["cache-control"] = "no-store"
        headers["x-content-type-options"] = "nosniff"
        headers["x-frame-options"] = "DENY"
        headers["referrer-policy"] = "no-referrer"
        headers["permissions-policy"] = (
            "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        )
        headers["content-security-policy"] = (
            "default-src 'self'; base-uri 'none'; object-src 'none'; "
            "frame-ancestors 'none'; form-action 'self'; "
            "script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; frame-src 'none'; media-src 'none'; "
            "manifest-src 'none'; worker-src 'none'"
        )
        if bridge and is_extension_origin(origin):
            headers["access-control-allow-origin"] = origin
            headers["access-control-allow-methods"] = "GET, POST, OPTIONS"
            headers["access-control-allow-headers"] = (
                "Authorization, Content-Type, Idempotency-Key, "
                "X-Jobify-Protocol, X-Jobify-Capability, X-Jobify-Installation"
            )
            headers["access-control-max-age"] = "300"
            headers["access-control-expose-headers"] = (
                "Content-Length, Content-Disposition, X-Content-SHA256"
            )
            headers.append("vary", "Origin")
