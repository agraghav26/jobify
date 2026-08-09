"""Tests for Phase 5 dashboard — DB enhancements, API routes, page routes."""

import pytest

from core.db import (
    init_db,
    get_connection,
    add_company,
    add_job,
    get_jobs_paginated,
    get_job_location_facets,
    get_job_stats,
    get_company_by_id,
    get_companies_with_stats,
    log_scrape,
    get_scrape_history,
    update_job_status,
)
from fastapi.testclient import TestClient


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def db_path(tmp_path):
    path = str(tmp_path / "test.db")
    init_db(path)
    return path


@pytest.fixture
def conn(db_path):
    c = get_connection(db_path)
    yield c
    c.close()


@pytest.fixture
def seeded_conn(conn):
    """Conn with sample companies and jobs for pagination/filter tests."""
    c1 = add_company(conn, name="Acme Corp", ats_platform="greenhouse",
                     ats_slug="acme", is_watchlist=True)
    c2 = add_company(conn, name="Beta Inc", ats_platform="lever",
                     ats_slug="beta", is_watchlist=True)

    for i in range(15):
        add_job(conn, source="greenhouse", title=f"Engineer {i}",
                company_id=c1, location="Remote",
                description=f"Job description {i}")
    for i in range(5):
        add_job(conn, source="lever", title=f"Designer {i}",
                company_id=c2, location="NYC")

    # Move a few jobs to different statuses
    conn.execute("UPDATE jobs SET status = 'applied' WHERE id <= 3")
    conn.execute("UPDATE jobs SET status = 'interview' WHERE id = 4")
    conn.commit()

    return conn


# ---------------------------------------------------------------------------
# TestDBEnhancements
# ---------------------------------------------------------------------------

class TestGetJobsPaginated:

    def test_basic_pagination(self, seeded_conn):
        result = get_jobs_paginated(seeded_conn, page=1, per_page=10)
        assert result["total"] == 20
        assert result["page"] == 1
        assert result["pages"] == 2
        assert result["per_page"] == 10
        assert len(result["jobs"]) == 10

    def test_second_page(self, seeded_conn):
        result = get_jobs_paginated(seeded_conn, page=2, per_page=10)
        assert result["page"] == 2
        assert len(result["jobs"]) == 10

    def test_page_clamped_to_max(self, seeded_conn):
        result = get_jobs_paginated(seeded_conn, page=999, per_page=10)
        assert result["page"] == 2  # max page

    def test_filter_by_status(self, seeded_conn):
        result = get_jobs_paginated(seeded_conn, status="applied")
        assert result["total"] == 3
        for job in result["jobs"]:
            assert job["status"] == "applied"

    def test_filter_by_source(self, seeded_conn):
        result = get_jobs_paginated(seeded_conn, source="lever")
        assert result["total"] == 5

    def test_filter_by_company(self, seeded_conn):
        # Get company id for Acme
        row = seeded_conn.execute(
            "SELECT id FROM companies WHERE name = 'Acme Corp'"
        ).fetchone()
        result = get_jobs_paginated(seeded_conn, company_id=row["id"])
        assert result["total"] == 15

    def test_filter_by_location(self, seeded_conn):
        result = get_jobs_paginated(seeded_conn, location="remote")
        assert result["total"] == 15
        assert {job["location"] for job in result["jobs"]} == {"Remote"}

    def test_filter_multiple_locations_uses_or(self, seeded_conn):
        result = get_jobs_paginated(seeded_conn, locations=["Remote", "NYC"])
        assert result["total"] == 20

    def test_filter_multiple_companies_uses_or(self, seeded_conn):
        company_ids = [
            row["id"] for row in seeded_conn.execute(
                "SELECT id FROM companies ORDER BY id"
            ).fetchall()
        ]
        result = get_jobs_paginated(seeded_conn, company_ids=company_ids)
        assert result["total"] == 20

    def test_search(self, seeded_conn):
        result = get_jobs_paginated(seeded_conn, search="Designer")
        assert result["total"] == 5

    def test_company_name_in_results(self, seeded_conn):
        result = get_jobs_paginated(seeded_conn, per_page=1, source="lever")
        assert result["jobs"][0]["company_name"] == "Beta Inc"

    def test_invalid_sort_falls_back(self, seeded_conn):
        result = get_jobs_paginated(seeded_conn, sort_by="DROP TABLE", per_page=5)
        assert len(result["jobs"]) == 5  # didn't crash


def test_location_facets_split_multi_place_source_values(conn):
    company_id = add_company(conn, name="Facet Co", is_watchlist=True)
    add_job(
        conn, source="greenhouse", source_scope="facet-co",
        source_job_id="facet-job", title="Two-city role", company_id=company_id,
        location="London, Dublin",
    )
    add_job(
        conn, source="greenhouse", source_scope="facet-co",
        source_job_id="facet-job-or", title="Two-city OR role", company_id=company_id,
        location="London OR Dublin",
    )
    facets = {item["value"]: item["count"] for item in get_job_location_facets(conn)}
    assert facets["London"] == 2
    assert facets["Dublin"] == 2
    assert "London OR Dublin" not in facets


class TestGetJobStats:

    def test_returns_counts(self, seeded_conn):
        stats = get_job_stats(seeded_conn)
        assert stats["new"] == 16
        assert stats["applied"] == 3
        assert stats["interview"] == 1
        assert stats["total"] == 20

    def test_empty_db(self, conn):
        stats = get_job_stats(conn)
        assert stats["total"] == 0


class TestGetCompanyById:

    def test_found(self, seeded_conn):
        row = seeded_conn.execute(
            "SELECT id FROM companies WHERE name = 'Acme Corp'"
        ).fetchone()
        company = get_company_by_id(seeded_conn, row["id"])
        assert company is not None
        assert company["name"] == "Acme Corp"

    def test_not_found(self, conn):
        assert get_company_by_id(conn, 9999) is None


class TestGetCompaniesWithStats:

    def test_returns_job_counts(self, seeded_conn):
        companies = get_companies_with_stats(seeded_conn)
        assert len(companies) == 2
        # Companies sorted by name: Acme Corp, Beta Inc
        acme = next(c for c in companies if c["name"] == "Acme Corp")
        beta = next(c for c in companies if c["name"] == "Beta Inc")
        assert acme["job_count"] == 15
        assert beta["job_count"] == 5

    def test_watchlist_filter(self, seeded_conn):
        add_company(seeded_conn, name="NotWatched", is_watchlist=False)
        companies = get_companies_with_stats(seeded_conn, watchlist_only=True)
        names = [c["name"] for c in companies]
        assert "NotWatched" not in names
        assert len(companies) == 2

    def test_last_scraped(self, seeded_conn):
        # No scrape logs yet
        companies = get_companies_with_stats(seeded_conn)
        acme = next(c for c in companies if c["name"] == "Acme Corp")
        assert acme["last_scraped"] is None

        # Log a scrape
        acme_id = seeded_conn.execute(
            "SELECT id FROM companies WHERE name = 'Acme Corp'"
        ).fetchone()["id"]
        log_scrape(seeded_conn, company_id=acme_id, platform="greenhouse",
                   jobs_found=10, jobs_new=3)

        companies = get_companies_with_stats(seeded_conn)
        acme = next(c for c in companies if c["name"] == "Acme Corp")
        assert acme["last_scraped"] is not None


class TestScrapeLog:

    def test_log_and_retrieve(self, seeded_conn):
        acme_id = seeded_conn.execute(
            "SELECT id FROM companies WHERE name = 'Acme Corp'"
        ).fetchone()["id"]
        log_scrape(seeded_conn, company_id=acme_id, platform="greenhouse",
                   jobs_found=25, jobs_new=5)

        history = get_scrape_history(seeded_conn)
        assert len(history) == 1
        assert history[0]["company_name"] == "Acme Corp"
        assert history[0]["jobs_found"] == 25
        assert history[0]["jobs_new"] == 5
        assert history[0]["status"] == "succeeded"

    def test_limit(self, seeded_conn):
        acme_id = seeded_conn.execute(
            "SELECT id FROM companies WHERE name = 'Acme Corp'"
        ).fetchone()["id"]
        for i in range(5):
            log_scrape(seeded_conn, company_id=acme_id, platform="greenhouse",
                       jobs_found=i)

        history = get_scrape_history(seeded_conn, limit=3)
        assert len(history) == 3

    def test_empty_history(self, conn):
        assert get_scrape_history(conn) == []


# ---------------------------------------------------------------------------
# API + Page test fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def test_client(tmp_path):
    """FastAPI TestClient with isolated test DB."""
    db_file = str(tmp_path / "dashboard_test.db")
    init_db(db_file)

    test_conn = get_connection(db_file)
    # Seed data
    c1 = add_company(test_conn, name="TestCo", ats_platform="greenhouse",
                     ats_slug="testco", is_watchlist=True)
    c2 = add_company(test_conn, name="OtherCo", ats_platform="lever",
                     ats_slug="otherco", is_watchlist=True)
    for i in range(5):
        add_job(test_conn, source="greenhouse", title=f"Engineer {i}",
                company_id=c1, location="Remote", description=f"Desc {i}")
    add_job(test_conn, source="lever", title="Designer", company_id=c2,
            location="NYC", description="Design role")
    test_conn.close()

    from dashboard.app import app
    from dashboard.deps import get_db

    def _override_db():
        conn = get_connection(db_file)
        try:
            yield conn
        finally:
            conn.close()

    app.dependency_overrides[get_db] = _override_db
    client = TestClient(app, base_url="http://127.0.0.1:8000")
    client.jobify_db_file = db_file
    yield client
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# TestAPIJobs
# ---------------------------------------------------------------------------

class TestAPIJobs:

    def test_list_jobs(self, test_client):
        resp = test_client.get("/api/jobs")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 6
        assert len(data["jobs"]) == 6

    def test_list_jobs_paginated(self, test_client):
        resp = test_client.get("/api/jobs?per_page=2&page=1")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["jobs"]) == 2
        assert data["pages"] == 3

    def test_list_jobs_filter_status(self, test_client):
        resp = test_client.get("/api/jobs?status=new")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 6  # all are 'new'

    def test_list_jobs_filter_location(self, test_client):
        resp = test_client.get("/api/jobs?location=NYC")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 1
        assert data["jobs"][0]["location"] == "NYC"

    def test_list_jobs_filter_repeated_locations(self, test_client):
        resp = test_client.get("/api/jobs?location=Remote&location=NYC")
        assert resp.status_code == 200
        assert resp.json()["total"] == 6

    def test_list_jobs_filter_comma_companies(self, test_client):
        resp = test_client.get("/api/jobs?company=TestCo%2COtherCo")
        assert resp.status_code == 200
        assert resp.json()["total"] == 6

    def test_get_single_job(self, test_client):
        resp = test_client.get("/api/jobs/1")
        assert resp.status_code == 200
        data = resp.json()
        assert data["title"] == "Engineer 0"
        assert data["company_name"] == "TestCo"

    def test_get_job_not_found(self, test_client):
        resp = test_client.get("/api/jobs/9999")
        assert resp.status_code == 404

    def test_update_status(self, test_client):
        resp = test_client.patch("/api/jobs/1/status", json={"status": "interview"})
        assert resp.status_code == 200
        assert resp.json()["status"] == "interview"

    def test_direct_applied_requires_explicit_confirmation(self, test_client):
        resp = test_client.patch("/api/jobs/1/status", json={"status": "applied"})
        assert resp.status_code == 409
        assert "personally submitted" in resp.json()["detail"]

    def test_manual_confirmation_without_profile_marks_applied(self, test_client):
        detail = test_client.get("/jobs/1")
        assert detail.status_code == 200
        assert "No saved application details or file version" in detail.text
        assert "Confirm application submitted" in detail.text

        response = test_client.post(
            "/api/jobs/1/confirm-applied",
            json={"confirmed": True, "idempotency_key": "manual-confirm-no-profile"},
        )

        assert response.status_code == 200
        assert response.json()["profile_revision_id"] is None
        conn = get_connection(test_client.jobify_db_file)
        submission = conn.execute(
            "SELECT * FROM application_submissions WHERE job_id=1"
        ).fetchone()
        assert submission["applied_via"] == "dashboard_manual"
        assert submission["profile_revision_id"] is None
        assert submission["autofill_session_id"] is None
        assert conn.execute("SELECT status FROM jobs WHERE id=1").fetchone()[0] == "applied"
        conn.close()

    def test_existing_applied_record_remains_idempotent(self, test_client):
        conn = get_connection(test_client.jobify_db_file)
        update_job_status(conn, 1, "applied")
        conn.close()
        resp = test_client.patch("/api/jobs/1/status", json={"status": "applied"})
        assert resp.status_code == 200
        assert resp.json()["status"] == "applied"

    def test_update_status_invalid(self, test_client):
        resp = test_client.patch("/api/jobs/1/status", json={"status": "bogus"})
        assert resp.status_code == 422

    def test_job_stats(self, test_client):
        resp = test_client.get("/api/jobs/stats")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 6

    def test_tailor_ai_not_configured(self, test_client):
        # Use an actual fixture file so we get past file-reading to the AI check
        import os
        fixture = os.path.join(os.path.dirname(__file__), "fixtures", "sample_resume.txt")
        resp = test_client.post("/api/jobs/1/tailor", json={"resume_path": fixture})
        # Should get 503 since AI is not configured in test env
        assert resp.status_code == 503
        assert "AI_PROVIDER" in resp.json()["detail"]

    def test_source_lifecycle_filters_detail_history_and_stats(self, test_client):
        conn = get_connection(test_client.jobify_db_file)
        update_job_status(conn, 1, "applied")
        scrape_id = conn.execute(
            """INSERT INTO scrape_log (
                   company_id, platform, source_scope, started_at, finished_at,
                   status, snapshot_at, reconciliation_status
               ) VALUES (1, 'greenhouse', 'testco', '2026-08-02T10:00:00+00:00',
                         '2026-08-02T10:00:01+00:00', 'succeeded',
                         '2026-08-02T10:00:00+00:00', 'reconciled')"""
        ).lastrowid
        conn.execute(
            """UPDATE jobs SET source_state='closed_at_source',
                   closed_at_source_at='2026-08-02T10:00:00+00:00'
               WHERE id=1"""
        )
        conn.execute(
            """INSERT INTO job_source_state_events (
                   job_id, scrape_run_id, from_state, to_state, occurred_at
               ) VALUES (1, ?, 'open', 'closed_at_source',
                         '2026-08-02T10:00:00+00:00')""",
            (scrape_id,),
        )
        conn.close()

        assert test_client.get("/api/jobs").json()["total"] == 5
        closed = test_client.get(
            "/api/jobs", params={"source_state": "closed_at_source"}
        ).json()
        assert closed["total"] == 1
        assert closed["jobs"][0]["id"] == 1
        assert test_client.get("/api/jobs?source_state=all").json()["total"] == 6
        assert test_client.get("/api/jobs?source_state=invalid").status_code == 422

        detail = test_client.get("/api/jobs/1").json()
        assert detail["source_state"] == "closed_at_source"
        assert detail["source_state_history"][0]["to_state"] == "closed_at_source"
        stats = test_client.get("/api/jobs/stats").json()
        assert stats["total"] == 6
        assert stats["open_at_source"] == 5
        assert stats["closed_at_source"] == 1
        assert stats["open_new"] == 5
        assert stats["tracked_applications"] == 1

        jobs_page = test_client.get("/jobs")
        assert "Engineer 0" not in jobs_page.text
        closed_page = test_client.get("/jobs?source_state=closed_at_source")
        assert "Engineer 0" in closed_page.text
        assert "Closed at source" in closed_page.text
        assert test_client.get("/jobs?source_state=invalid").status_code == 400
        detail_page = test_client.get("/jobs/1")
        assert "portal page may no longer be available" in detail_page.text
        assert "Source availability history" in detail_page.text
        pipeline = test_client.get("/")
        assert "Engineer 0" in pipeline.text
        assert "Closed at source" in pipeline.text


# ---------------------------------------------------------------------------
# TestAPICompanies
# ---------------------------------------------------------------------------

class TestAPICompanies:

    def test_list_companies(self, test_client):
        resp = test_client.get("/api/companies")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 2

    def test_get_single_company(self, test_client):
        resp = test_client.get("/api/companies/1")
        assert resp.status_code == 200
        assert resp.json()["name"] == "TestCo"

    def test_get_company_not_found(self, test_client):
        resp = test_client.get("/api/companies/9999")
        assert resp.status_code == 404

    def test_add_company(self, test_client):
        resp = test_client.post("/api/companies", json={"name": "NewCo"})
        assert resp.status_code == 202
        assert resp.json()["name"] == "NewCo"

    def test_add_duplicate_company(self, test_client):
        resp = test_client.post("/api/companies", json={"name": "TestCo"})
        assert resp.status_code == 200
        assert resp.json()["action"] == "existing"

    def test_remove_company(self, test_client):
        resp = test_client.delete("/api/companies/1")
        assert resp.status_code == 200
        assert resp.json()["paused"] is True

    def test_update_company(self, test_client):
        resp = test_client.patch("/api/companies/1", json={"notes": "Updated"})
        assert resp.status_code == 202
        assert "notes" in resp.json()["updated"]

    def test_discovery_contract_and_summary(self, test_client):
        detail = test_client.get("/api/companies/1/discovery")
        assert detail.status_code == 200
        body = detail.json()
        assert {
            "state", "reason_code", "progress", "accepted_target",
            "proposed_target", "scrape_eligible", "next_actions", "registry_sync",
        } <= set(body)
        summary = test_client.get("/api/companies/discovery/summary")
        assert summary.status_code == 200
        assert "eligible_target_count" in summary.json()

    def test_discovery_rejects_obvious_ssrf_and_scrape_fails_closed(self, test_client):
        unsafe = test_client.post(
            "/api/companies/1/discovery",
            json={"career_page_url": "http://127.0.0.1/private"},
        )
        assert unsafe.status_code == 422
        scrape = test_client.post("/api/scrape", json={"company_id": 1})
        assert scrape.status_code == 409

    def test_bulk_discovery_reports_categories(self, test_client):
        response = test_client.post(
            "/api/companies/discovery/bulk", json={"include_unsupported": False}
        )
        assert response.status_code == 202
        assert {
            "queued", "already_active", "skipped_ready",
            "skipped_unsupported", "skipped_paused",
        } == set(response.json())


# ---------------------------------------------------------------------------
# TestAPIScraper
# ---------------------------------------------------------------------------

class TestAPIScraper:

    def test_scrape_status(self, test_client):
        resp = test_client.get("/api/scrape/status")
        assert resp.status_code == 200
        assert "history" in resp.json()

    def test_trigger_scrape_no_targets(self, test_client):
        resp = test_client.post("/api/scrape", json={})
        assert resp.status_code == 200
        assert resp.json()["request"]["status"] == "succeeded"
        assert resp.json()["queued_count"] == 0


# ---------------------------------------------------------------------------
# TestPages
# ---------------------------------------------------------------------------

class TestPages:

    def test_home_page(self, test_client):
        resp = test_client.get("/")
        assert resp.status_code == 200
        assert "Jobify" in resp.text

    def test_jobs_page(self, test_client):
        resp = test_client.get("/jobs")
        assert resp.status_code == 200
        assert "Jobs" in resp.text

    def test_jobs_page_location_filter(self, test_client):
        resp = test_client.get("/jobs?location=NYC")
        assert resp.status_code == 200
        assert "Designer" in resp.text
        assert "Engineer 0" not in resp.text
        assert 'name="location" value="NYC"' in resp.text
        assert "1 selected" in resp.text

    def test_jobs_page_rejects_invalid_sort(self, test_client):
        resp = test_client.get("/jobs?sort_by=not-a-real-field")
        assert resp.status_code == 400
        assert resp.json()["detail"] == "Invalid sort field"

    def test_job_detail_page(self, test_client):
        resp = test_client.get("/jobs/1")
        assert resp.status_code == 200
        assert "Engineer 0" in resp.text

    def test_job_detail_404(self, test_client):
        resp = test_client.get("/jobs/9999")
        assert resp.status_code == 404

    def test_companies_page(self, test_client):
        resp = test_client.get("/companies")
        assert resp.status_code == 200
        assert "Companies" in resp.text

    def test_company_detail_page(self, test_client):
        resp = test_client.get("/companies/1")
        assert resp.status_code == 200
        assert "TestCo" in resp.text
