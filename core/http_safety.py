"""Fail-closed HTTP policy for discovery-controlled URLs."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import ipaddress
import socket
import email.utils
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Iterable
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx


MAX_URL_LENGTH = 2048
DEFAULT_BODY_LIMIT = 2 * 1024 * 1024


class UnsafeURLError(ValueError):
    """A URL is unsafe before any network request is attempted."""


class NetworkPolicyError(RuntimeError):
    """DNS, redirect, connected-peer, or body policy rejected a request."""


class TransientHTTPError(RuntimeError):
    """A retryable transport failure after bounded in-request retries."""


@dataclass(frozen=True)
class ApprovedURL:
    url: str
    hostname: str
    addresses: tuple[str, ...]


@dataclass(frozen=True)
class SafeResponse:
    status_code: int
    url: str
    headers: dict[str, str]
    body: bytes

    @property
    def payload_hash(self) -> str:
        return hashlib.sha256(self.body).hexdigest()


def _global_address(value: str) -> bool:
    return bool(ipaddress.ip_address(value).is_global)


def validate_url_syntax(url: str) -> str:
    clean = (url or "").strip()
    if not clean:
        raise UnsafeURLError("Career page URL cannot be empty")
    if len(clean) > MAX_URL_LENGTH:
        raise UnsafeURLError("Career page URL is too long")
    if "\r" in clean or "\n" in clean:
        raise UnsafeURLError("Career page URL contains invalid control characters")
    try:
        parsed = urlsplit(clean)
        port = parsed.port
    except (ValueError, UnicodeError) as exc:
        raise UnsafeURLError("Career page URL is malformed") from exc
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise UnsafeURLError("Career page URL must use HTTP or HTTPS")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeURLError("Career page URL must not contain credentials")
    if parsed.fragment:
        raise UnsafeURLError("Career page URL must not contain a fragment")
    hostname = (parsed.hostname or "").rstrip(".")
    if not hostname:
        raise UnsafeURLError("Career page URL must contain a hostname")
    try:
        ascii_host = hostname.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise UnsafeURLError("Career page hostname is invalid") from exc
    try:
        ipaddress.ip_address(ascii_host)
    except ValueError:
        pass
    else:
        raise UnsafeURLError("IP-literal career page URLs are not allowed")
    if ascii_host == "localhost" or "." not in ascii_host or ascii_host.endswith(".local"):
        raise UnsafeURLError("Local or single-label hostnames are not allowed")
    allowed_port = 443 if scheme == "https" else 80
    if port is not None and port != allowed_port:
        raise UnsafeURLError("Nonstandard URL ports are not allowed")
    netloc = ascii_host if port is None else f"{ascii_host}:{port}"
    return urlunsplit((scheme, netloc, parsed.path or "/", parsed.query, ""))


def _system_resolve(hostname: str) -> Iterable[str]:
    return {
        item[4][0]
        for item in socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    }


async def approve_url(
    url: str,
    *,
    resolver: Callable[[str], Iterable[str] | Awaitable[Iterable[str]]] = _system_resolve,
) -> ApprovedURL:
    normalized = validate_url_syntax(url)
    hostname = (urlsplit(normalized).hostname or "").lower()
    try:
        if resolver is _system_resolve:
            values = await asyncio.to_thread(_system_resolve, hostname)
        else:
            resolved = resolver(hostname)
            values = await resolved if inspect.isawaitable(resolved) else resolved
    except (OSError, socket.gaierror) as exc:
        raise TransientHTTPError("DNS resolution failed") from exc
    addresses = tuple(sorted({str(value) for value in values}))
    if not addresses:
        raise TransientHTTPError("DNS resolution returned no addresses")
    try:
        unsafe = [address for address in addresses if not _global_address(address)]
    except ValueError as exc:
        raise NetworkPolicyError("DNS returned a malformed address") from exc
    if unsafe:
        raise NetworkPolicyError("DNS resolved to a non-public address")
    return ApprovedURL(normalized, hostname, addresses)


def _peer_address(response: httpx.Response) -> str | None:
    stream = response.extensions.get("network_stream")
    if stream is None or not hasattr(stream, "get_extra_info"):
        return None
    peer = stream.get_extra_info("peername")
    if isinstance(peer, tuple) and peer:
        return str(peer[0])
    return str(peer) if peer else None


class SafeHTTPClient:
    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        resolver: Callable[[str], Iterable[str] | Awaitable[Iterable[str]]] = _system_resolve,
        connect_timeout: float = 3.0,
        read_timeout: float = 10.0,
        max_redirects: int = 5,
        body_limit: int = DEFAULT_BODY_LIMIT,
        in_run_retries: int = 1,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._external_client = client
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(read_timeout, connect=connect_timeout),
            follow_redirects=False,
            trust_env=False,
            headers={"User-Agent": "Jobify/0.5.4 (+local discovery)"},
        )
        self.resolver = resolver
        self.max_redirects = max_redirects
        self.body_limit = body_limit
        self.in_run_retries = in_run_retries
        self.sleeper = sleeper

    async def __aenter__(self) -> "SafeHTTPClient":
        return self

    async def __aexit__(self, *_args) -> None:
        if self._external_client is None:
            await self._client.aclose()

    async def get(self, url: str) -> SafeResponse:
        current = url
        original_scheme = urlsplit(validate_url_syntax(url)).scheme.lower()
        for redirect_count in range(self.max_redirects + 1):
            approved = await approve_url(current, resolver=self.resolver)
            response: httpx.Response | None = None
            for attempt in range(self.in_run_retries + 1):
                try:
                    request = self._client.build_request("GET", approved.url)
                    response = await self._client.send(request, stream=True)
                    if response.status_code != 429 and response.status_code < 500:
                        break
                    if attempt >= self.in_run_retries:
                        break
                    retry_after = response.headers.get("retry-after")
                    delay = 0.25
                    if retry_after:
                        try:
                            delay = float(retry_after)
                        except ValueError:
                            try:
                                parsed = email.utils.parsedate_to_datetime(retry_after)
                                delay = max(
                                    0.0,
                                    parsed.timestamp() - time.time(),
                                )
                            except (TypeError, ValueError, OverflowError):
                                delay = 0.25
                    await response.aclose()
                    response = None
                    await self.sleeper(min(delay, 30.0))
                except (httpx.TimeoutException, httpx.NetworkError) as exc:
                    if attempt >= self.in_run_retries:
                        raise TransientHTTPError("Network request failed") from exc
            assert response is not None
            peer = _peer_address(response)
            if peer and (not _global_address(peer) or peer not in approved.addresses):
                await response.aclose()
                raise NetworkPolicyError("Connected peer did not match approved DNS answers")
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("location")
                await response.aclose()
                if not location:
                    raise NetworkPolicyError("Redirect response did not include a location")
                if redirect_count >= self.max_redirects:
                    raise NetworkPolicyError("Redirect limit exceeded")
                redirected = urljoin(approved.url, location)
                redirected_scheme = urlsplit(validate_url_syntax(redirected)).scheme.lower()
                if original_scheme == "https" and redirected_scheme == "http":
                    raise NetworkPolicyError("HTTPS to HTTP redirects are not allowed")
                current = redirected
                continue
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > self.body_limit:
                    await response.aclose()
                    raise NetworkPolicyError("Response body exceeded the discovery limit")
            safe = SafeResponse(
                response.status_code,
                str(response.url),
                {key.lower(): value for key, value in response.headers.items()},
                bytes(body),
            )
            await response.aclose()
            return safe
        raise NetworkPolicyError("Redirect limit exceeded")
