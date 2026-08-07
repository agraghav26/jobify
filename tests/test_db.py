"""Tests for core/db.py."""

import sqlite3

import pytest

from core.db import (
    init_db,
    get_connection,
    add_company,
    get_companies,
    get_company_by_name,
    update_company,
    add_job,
    get_jobs,
    get_job,
    update_job_status,
    find_duplicate_job,
    log_ai_call,
)


@pytest.fixture
def db_path(tmp_path):
    """Create a fresh test database and return its path."""
    path = str(tmp_path / "test.db")
    init_db(path)
    return path


@pytest.fixture
def conn(db_path):
    """Return a connection to the test database."""
    c = get_connection(db_path)
    yield c
    c.close()


class TestSchema:
    """init_db() should create all expected tables."""

    def test_creates_all_tables(self, conn):
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        table_names = sorted(
            row["name"] for row in tables
            if not row["name"].startswith("sqlite_")
        )
        expected = sorted([
            "companies", "jobs", "referral_candidates",
            "applications", "notifications", "ai_call_log", "scrape_log",
            "ingest_quarantine", "source_scope_sync", "job_source_state_events",
            "company_discovery_runs", "company_discovery_evidence",
            "company_discovery_state", "company_discovery_events",
            "background_worker_leases", "registry_sync_outbox",
            "registry_sync_state",
            "scrape_schedule_state", "scrape_schedule_events",
            "scrape_requests", "scrape_request_targets", "scrape_work_items",
            "scrape_execution_events", "job_notification_events",
            "notification_inbox", "notification_channel_state",
            "notification_digests", "notification_digest_items",
            "notification_delivery_attempts",
            "application_profile_state", "application_profile_revisions",
            "application_documents", "application_document_versions",
            "application_profile_document_defaults", "job_application_selections",
            "extension_pairing_attempts", "extension_pairings",
            "autofill_sessions", "autofill_events", "job_workflow_events",
            "application_submissions",
        ])
        assert expected == table_names

    def test_idempotent(self, db_path):
        """Calling init_db() twice should not raise."""
        init_db(db_path)
        init_db(db_path)


class TestCompanies:

    def test_add_and_get(self, conn):
        cid = add_company(conn, name="Acme Corp", ats_platform="greenhouse",
                          ats_slug="acme", is_watchlist=True)
        assert cid > 0
        companies = get_companies(conn)
        assert len(companies) == 1
        assert companies[0]["name"] == "Acme Corp"
        assert companies[0]["ats_platform"] == "greenhouse"

    def test_watchlist_filter(self, conn):
        add_company(conn, name="Watched", is_watchlist=True)
        add_company(conn, name="NotWatched", is_watchlist=False)
        watched = get_companies(conn, watchlist_only=True)
        assert len(watched) == 1
        assert watched[0]["name"] == "Watched"

    def test_update(self, conn):
        cid = add_company(conn, name="OldName")
        update_company(conn, cid, ats_platform="lever", ats_slug="oldname")
        row = conn.execute("SELECT * FROM companies WHERE id = ?", (cid,)).fetchone()
        assert row["ats_platform"] == "lever"
        assert row["ats_slug"] == "oldname"

    def test_unique_name_constraint(self, conn):
        add_company(conn, name="UniqueTest")
        with pytest.raises(sqlite3.IntegrityError):
            add_company(conn, name="UniqueTest")

    def test_get_by_name(self, conn):
        add_company(conn, name="Anthropic", ats_platform="greenhouse")
        row = get_company_by_name(conn, "Anthropic")
        assert row is not None
        assert row["ats_platform"] == "greenhouse"

    def test_get_by_name_case_insensitive(self, conn):
        add_company(conn, name="Anthropic")
        assert get_company_by_name(conn, "anthropic") is not None
        assert get_company_by_name(conn, "ANTHROPIC") is not None

    def test_get_by_name_not_found(self, conn):
        assert get_company_by_name(conn, "NonExistent") is None


class TestJobs:

    def test_add_and_get(self, conn):
        cid = add_company(conn, name="TestCo")
        jid = add_job(conn, source="greenhouse", title="SDE-2",
                      company_id=cid, location="Bangalore")
        assert jid > 0
        jobs = get_jobs(conn)
        assert len(jobs) == 1
        assert jobs[0]["title"] == "SDE-2"
        assert jobs[0]["status"] == "new"

    def test_get_job_by_id(self, conn):
        jid = add_job(conn, source="lever", title="Backend Engineer")
        job = get_job(conn, jid)
        assert job is not None
        assert job["title"] == "Backend Engineer"

    def test_get_job_not_found(self, conn):
        assert get_job(conn, 99999) is None

    def test_update_status(self, conn):
        jid = add_job(conn, source="test", title="Role")
        update_job_status(conn, jid, "applied")
        job = get_job(conn, jid)
        assert job["status"] == "applied"

    def test_filter_by_status(self, conn):
        add_job(conn, source="a", title="Job1")
        jid2 = add_job(conn, source="b", title="Job2")
        update_job_status(conn, jid2, "applied")
        applied = get_jobs(conn, filters={"status": "applied"})
        assert len(applied) == 1
        assert applied[0]["title"] == "Job2"


class TestDeduplication:

    def test_dedup_by_source_job_id(self, conn):
        add_job(conn, source="greenhouse", title="SDE", source_job_id="gh-123")
        dup = find_duplicate_job(conn, source_job_id="gh-123")
        assert dup is not None
        assert dup["source_job_id"] == "gh-123"

    def test_dedup_by_source_job_id_no_match(self, conn):
        add_job(conn, source="greenhouse", title="SDE", source_job_id="gh-123")
        assert find_duplicate_job(conn, source_job_id="gh-999") is None

    def test_company_title_location_are_not_identity(self, conn):
        cid = add_company(conn, name="BigCorp")
        add_job(conn, source="lever", title="Backend Engineer",
                company_id=cid, location="Remote")
        assert find_duplicate_job(
            conn, company_name="BigCorp", title="Backend Engineer", location="Remote"
        ) is None

    def test_similarity_is_diagnostic_only(self, conn):
        cid = add_company(conn, name="BigCorp")
        add_job(conn, source="lever", title="Backend Engineer",
                company_id=cid, location="Remote")
        assert find_duplicate_job(
            conn, company_name="bigcorp", title="backend engineer", location="remote"
        ) is None

    def test_no_match_returns_none(self, conn):
        assert find_duplicate_job(conn, company_name="Nobody", title="Nothing") is None


class TestAICallLog:

    def test_log_and_retrieve(self, conn):
        log_ai_call(conn, function_name="tailor_resume", tier="quality",
                    model="claude-sonnet", input_tokens=1500, output_tokens=800,
                    duration_ms=2300)
        rows = conn.execute("SELECT * FROM ai_call_log").fetchall()
        assert len(rows) == 1
        assert rows[0]["function_name"] == "tailor_resume"
        assert rows[0]["tier"] == "quality"
        assert rows[0]["input_tokens_approx"] == 1500
