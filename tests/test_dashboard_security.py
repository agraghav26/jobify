"""Loopback dashboard and extension-only CORS security tests."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from core.config import reset_settings_cache
from core.db import get_connection, init_db
from dashboard.deps import get_db


@pytest.fixture
def security_client(tmp_path):
    database = tmp_path / "security.db"
    init_db(database)
    from dashboard.app import app

    def override_db():
        conn = get_connection(database)
        try:
            yield conn
        finally:
            conn.close()

    app.dependency_overrides[get_db] = override_db
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        yield client
    app.dependency_overrides.clear()


def test_dashboard_sets_restrictive_headers_and_csrf_cookie(security_client):
    response = security_client.get("/", headers={"Accept": "text/html"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert "jobify_csrf=" in response.headers["set-cookie"]
    assert "SameSite=Strict" in response.headers["set-cookie"]


def test_read_only_api_clients_do_not_acquire_browser_csrf_cookie(security_client):
    response = security_client.get("/api/application-profile")
    assert response.status_code == 200
    assert "set-cookie" not in response.headers


def test_host_origin_fetch_metadata_and_scheme_fail_closed(security_client):
    assert security_client.get("/", headers={"Host": "evil.example"}).status_code == 400
    assert security_client.post(
        "/api/application-profile/revisions/validate",
        json={"facts": {}, "sensitive_facts": {}},
        headers={"Origin": "https://evil.example"},
    ).status_code == 403
    assert security_client.post(
        "/api/application-profile/revisions/validate",
        json={"facts": {}, "sensitive_facts": {}},
        headers={
            "Host": "127.0.0.1:8000",
            "Origin": "http://127.0.0.1:8000",
        },
    ).status_code == 200
    assert security_client.post(
        "/api/application-profile/revisions/validate",
        json={"facts": {}, "sensitive_facts": {}},
        headers={"Sec-Fetch-Site": "cross-site"},
    ).status_code == 403
    assert security_client.post(
        "/api/application-profile/revisions/validate",
        json={"facts": {}, "sensitive_facts": {}},
        headers={"Origin": "https://testserver"},
    ).status_code == 403


def test_browser_session_requires_matching_double_submit_token(security_client):
    security_client.get("/", headers={"Accept": "text/html"})
    rejected = security_client.post(
        "/api/application-profile/revisions/validate",
        json={"facts": {}, "sensitive_facts": {}},
        headers={"Origin": "http://127.0.0.1:8000"},
    )
    assert rejected.status_code == 403
    token = security_client.cookies.get("jobify_csrf")
    accepted = security_client.post(
        "/api/application-profile/revisions/validate",
        json={"facts": {}, "sensitive_facts": {}},
        headers={
            "Origin": "http://127.0.0.1:8000", "X-CSRF-Token": token
        },
    )
    assert accepted.status_code == 200


def test_extension_cors_is_narrow_and_never_global(security_client):
    origin = "chrome-extension://" + ("a" * 32)
    response = security_client.options(
        "/api/extension/v2/pairings/exchange",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": (
                "authorization,content-type,idempotency-key,x-jobify-protocol,"
                "x-jobify-capability,x-jobify-installation"
            ),
        },
    )
    assert response.status_code == 204
    assert response.headers["access-control-allow-origin"] == origin
    allowed = response.headers["access-control-allow-headers"].lower()
    assert "x-jobify-capability" in allowed
    assert "x-jobify-installation" in allowed
    assert "*" not in allowed

    missing_origin = security_client.post("/api/extension/v2/session")
    assert missing_origin.status_code == 403
    assert "access-control-allow-origin" not in missing_origin.headers

    null_origin = security_client.post(
        "/api/extension/v2/session", headers={"Origin": "null"}
    )
    assert null_origin.status_code == 403
    assert "access-control-allow-origin" not in null_origin.headers

    lookalike = security_client.get(
        "/api/extension/v20/session", headers={"Origin": origin}
    )
    assert lookalike.status_code == 403
    assert "access-control-allow-origin" not in lookalike.headers

    hostile = security_client.options(
        "/api/extension/v2/pairings/exchange",
        headers={"Origin": "https://evil.example"},
    )
    assert hostile.status_code == 403
    assert "access-control-allow-origin" not in hostile.headers

    normal_api = security_client.get("/api/jobs", headers={"Origin": origin})
    assert normal_api.status_code == 403
    assert "access-control-allow-origin" not in normal_api.headers


def test_developer_api_documents_are_disabled_by_default(security_client):
    assert security_client.get("/docs").status_code == 404
    assert security_client.get("/openapi.json").status_code == 404


def test_testserver_host_is_rejected_unless_explicitly_enabled(
    security_client, monkeypatch
):
    assert security_client.get("/", headers={"Host": "testserver"}).status_code == 400
    monkeypatch.setenv("DASHBOARD_ALLOW_TESTSERVER", "true")
    reset_settings_cache()
    assert security_client.get("/", headers={"Host": "testserver"}).status_code == 200
