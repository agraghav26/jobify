from __future__ import annotations

import asyncio

import httpx
import pytest

from core.ats_contracts import (
    ATSContractError, endpoint_url, validate_endpoint_envelope,
)
from core.http_safety import (
    NetworkPolicyError, SafeHTTPClient, UnsafeURLError, approve_url,
    validate_url_syntax,
)


def public_resolver(_host):
    return ["93.184.216.34"]


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "http://localhost/careers", "http://intranet/jobs",
    "http://127.0.0.1/jobs", "http://[::1]/jobs", "https://user:pass@example.com/jobs",
    "https://example.com:8443/jobs", "https://example.local/jobs",
    "https://example.com/jobs#fragment", "https://example.com/jobs\r\nX: y",
])
def test_obviously_unsafe_urls_are_rejected_before_dns(url):
    with pytest.raises(UnsafeURLError):
        validate_url_syntax(url)


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "fc00::1", "fe80::1",
])
def test_dns_answers_must_all_be_globally_routable(address):
    with pytest.raises(NetworkPolicyError):
        asyncio.run(approve_url("https://example.com/jobs", resolver=lambda _host: [address]))


def test_redirect_is_revalidated_and_private_target_is_blocked():
    def handler(request):
        return httpx.Response(302, headers={"location": "http://127.0.0.1/admin"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as raw:
            safe = SafeHTTPClient(client=raw, resolver=public_resolver)
            with pytest.raises(UnsafeURLError):
                await safe.get("https://example.com/jobs")
    asyncio.run(run())


def test_streamed_body_limit_is_enforced():
    def handler(request):
        return httpx.Response(200, content=b"x" * 33)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as raw:
            safe = SafeHTTPClient(client=raw, resolver=public_resolver, body_limit=32)
            with pytest.raises(NetworkPolicyError, match="body"):
                await safe.get("https://example.com/jobs")
    asyncio.run(run())


def test_supported_endpoint_contracts_accept_empty_envelopes_and_reject_generic_json():
    assert validate_endpoint_envelope("greenhouse", {"jobs": []}) == []
    assert validate_endpoint_envelope("lever", []) == []
    with pytest.raises(ATSContractError):
        validate_endpoint_envelope("greenhouse", {})
    with pytest.raises(ATSContractError):
        validate_endpoint_envelope("lever", {"jobs": []})
    assert endpoint_url("greenhouse", "board-id").endswith("/board-id/jobs")
    with pytest.raises(ATSContractError):
        endpoint_url("lever", "../private")
