"""Shared-service and HTMX action behavior beyond the JSON route suite."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from core.db import add_company, add_job, get_connection, init_db, update_job_status
from dashboard.deps import get_db


@pytest.fixture
def action_client(tmp_path):
    db_path = tmp_path / "actions.db"
    init_db(db_path)
    conn = get_connection(db_path)
    active_id = add_company(
        conn, name="Action Co", ats_platform="greenhouse", ats_slug="action-co",
        career_page_url="https://example.com/careers", is_watchlist=True,
    )
    conn.execute(
        """UPDATE company_discovery_state SET state='ready_to_scrape',
               reason_code='test_endpoint_verified', accepted_platform='greenhouse',
               accepted_board_id='action-co', accepted_provenance='test',
               verification_kind='endpoint_verified',
               verified_at='2026-08-02T00:00:00+00:00', invalidated=0
           WHERE company_id=?""",
        (active_id,),
    )
    inactive_id = add_company(conn, name="Paused Co", is_watchlist=False)
    job_id = add_job(
        conn, source="greenhouse", source_scope="action-co",
        source_job_id="action-job", title="Action Engineer",
        company_id=active_id, description="Action job description", location="Remote",
    )
    add_job(
        conn, source="greenhouse", source_scope="action-co",
        source_job_id="action-office-job", title="Action Office Designer",
        company_id=active_id, description="Office job description", location="New York",
    )
    add_job(
        conn, source="manual", source_scope="paused-co",
        source_job_id="paused-job", title="Paused Analyst",
        company_id=inactive_id, description="Preserved paused-company job",
        location="Paused City",
    )
    conn.close()

    from dashboard.app import app

    def override_db():
        connection = get_connection(db_path)
        try:
            yield connection
        finally:
            connection.close()

    app.dependency_overrides[get_db] = override_db
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        yield client, str(db_path), active_id, inactive_id, job_id
    app.dependency_overrides.clear()


def test_htmx_status_uses_form_body_and_syncs_application(action_client):
    client, db_path, _active_id, _inactive_id, job_id = action_client
    conn = get_connection(db_path)
    # Seed a pre-5.5 applied record through the core lifecycle primitive.  The
    # dashboard may advance it, while new direct Applied transitions are gated.
    update_job_status(conn, job_id, "applied")
    conn.close()
    response = client.post(
        f"/actions/jobs/{job_id}/status",
        data={"status": "interview"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Current: Interview" in response.text
    conn = get_connection(db_path)
    application = conn.execute("SELECT * FROM applications WHERE job_id=?", (job_id,)).fetchone()
    assert application["status"] == "interview"
    conn.close()


def test_htmx_direct_applied_requires_explicit_confirmation(action_client):
    client, db_path, _active_id, _inactive_id, job_id = action_client
    response = client.post(
        f"/actions/jobs/{job_id}/status",
        data={"status": "applied"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "personally submitted" in response.text
    conn = get_connection(db_path)
    assert conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()[0] == "new"
    assert conn.execute(
        "SELECT COUNT(*) FROM applications WHERE job_id=?", (job_id,)
    ).fetchone()[0] == 0
    conn.close()


def test_live_job_filter_returns_only_partial_and_pushes_canonical_url(action_client):
    client, _db_path, _active_id, _inactive_id, _job_id = action_client
    response = client.get(
        "/actions/jobs/filter",
        params={"location": "New York"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["hx-push-url"] == (
        "/jobs?location=New+York&sort_by=discovered_date&sort_dir=desc"
    )
    assert "Action Office Designer" in response.text
    assert "Action Engineer" not in response.text
    assert "<html" not in response.text
    assert 'hx-swap-oob="outerHTML"' in response.text


def test_live_job_filter_comma_locations_are_or_not_literal(action_client):
    client, _db_path, _active_id, _inactive_id, _job_id = action_client
    response = client.get(
        "/actions/jobs/filter",
        params={"location_query": "Remote, New York"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "Action Engineer" in response.text
    assert "Action Office Designer" in response.text
    assert "2 matching open jobs" in response.text


def test_live_job_filter_repeated_company_ids_are_or(action_client):
    client, _db_path, active_id, inactive_id, _job_id = action_client
    response = client.get(
        "/actions/jobs/filter",
        params=[("company_id", str(active_id)), ("company_id", str(inactive_id))],
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "Action Engineer" in response.text
    assert "Action Office Designer" in response.text
    assert "Paused Analyst" in response.text
    assert response.headers["hx-push-url"].count("company_id=") == 2


def test_live_job_filter_comma_company_names_are_or(action_client):
    client, _db_path, _active_id, _inactive_id, _job_id = action_client
    response = client.get(
        "/actions/jobs/filter",
        params={"company_query": "Action Co, Paused Co"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "Action Engineer" in response.text
    assert "Action Office Designer" in response.text
    assert "Paused Analyst" in response.text
    assert "3 matching open jobs" in response.text


def test_live_job_filter_error_preserves_current_results(action_client):
    client, _db_path, _active_id, _inactive_id, _job_id = action_client
    response = client.get(
        "/actions/jobs/filter",
        params={"date_from": "2026-08-02", "date_to": "2026-08-01"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#filter-feedback"
    assert response.headers["hx-reswap"] == "innerHTML"
    assert "start date must be before" in response.text


def test_live_job_filter_invalid_source_state_is_readable(action_client):
    client, _db_path, _active_id, _inactive_id, _job_id = action_client
    response = client.get(
        "/actions/jobs/filter",
        params={"source_state": "gone"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert response.headers["hx-retarget"] == "#filter-feedback"
    assert "Open, Closed, or All" in response.text


def test_closed_and_all_filters_push_explicit_canonical_urls(action_client):
    client, _db_path, _active_id, _inactive_id, _job_id = action_client
    closed = client.get(
        "/actions/jobs/filter",
        params={"source_state": "closed_at_source"},
        headers={"HX-Request": "true"},
    )
    assert "source_state=closed_at_source" in closed.headers["hx-push-url"]
    assert "matching closed jobs" in closed.text
    retained = client.get(
        "/actions/jobs/filter",
        params={"source_state": "all"},
        headers={"HX-Request": "true"},
    )
    assert "source_state=all" in retained.headers["hx-push-url"]
    assert "matching retained jobs" in retained.text


def test_htmx_add_reactivates_inactive_company(action_client):
    client, db_path, _active_id, inactive_id, _job_id = action_client
    response = client.post("/actions/companies", data={"name": "  Paused Co  "})
    assert response.status_code == 200
    assert "hx-refresh" not in response.headers
    assert 'hx-swap-oob="outerHTML"' in response.text
    assert "reactivated" in response.text
    conn = get_connection(db_path)
    assert conn.execute("SELECT is_watchlist FROM companies WHERE id=?", (inactive_id,)).fetchone()[0] == 1
    conn.close()


def test_htmx_company_edit_rejects_non_http_url_readably(action_client):
    client, _db_path, active_id, _inactive_id, _job_id = action_client
    response = client.post(
        f"/actions/companies/{active_id}/edit",
        data={
            "ats_platform": "greenhouse", "ats_slug": "action-co",
            "career_page_url": "file:///private/careers", "notes": "",
        },
    )
    assert response.status_code == 200
    assert "must use HTTP or HTTPS" in response.text
    assert 'role="status"' in response.text


def test_classify_all_json_enqueues_without_synchronous_persistence(action_client):
    client, db_path, active_id, _inactive_id, _job_id = action_client
    conn = get_connection(db_path)
    conn.execute(
        """UPDATE company_discovery_state SET state='failed',
               reason_code='test_failed', accepted_platform=NULL,
               accepted_board_id=NULL, verification_kind=NULL, verified_at=NULL
           WHERE company_id=?""",
        (active_id,),
    )
    conn.close()
    response = client.post("/api/companies/classify-all", json={"force": True})
    assert response.status_code == 202
    assert response.json()["classified"] == 1
    conn = get_connection(db_path)
    company = conn.execute("SELECT * FROM companies WHERE id=?", (active_id,)).fetchone()
    assert company["ats_slug"] == "action-co"
    assert company["last_verified"] is None
    assert conn.execute(
        "SELECT COUNT(*) FROM company_discovery_runs WHERE company_id=?", (active_id,)
    ).fetchone()[0] == 1
    conn.close()


def test_single_classification_alias_enqueues_stored_manual_url(action_client):
    client, db_path, active_id, _inactive_id, _job_id = action_client
    response = client.post(f"/api/companies/{active_id}/classify")
    assert response.status_code == 202
    conn = get_connection(db_path)
    snapshot = conn.execute(
        "SELECT input_snapshot FROM company_discovery_runs WHERE company_id=?", (active_id,)
    ).fetchone()[0]
    assert "https://example.com/careers" in snapshot
    conn.close()


def test_scrape_json_returns_durable_request_without_network_work(action_client):
    client, db_path, active_id, _inactive_id, _job_id = action_client
    response = client.post("/api/scrape", json={"company_id": active_id})
    assert response.status_code == 202
    data = response.json()
    assert data["request"]["trigger"] == "manual_company"
    assert data["request"]["status"] == "queued"
    assert data["queued_count"] == 1
    conn = get_connection(db_path)
    assert conn.execute("SELECT COUNT(*) FROM scrape_log").fetchone()[0] == 0
    conn.close()
