"""Acceptance tests for source-scoped occurrence identity and retention."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from core.db import (
    add_company,
    get_connection,
    get_job,
    init_db,
    update_job_status,
)
from core.identity import canonicalize_job_url, derive_url_identity
from core.ingestion import ingest_job


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "identity.db"
    init_db(path)
    conn = get_connection(path)
    company_id = add_company(
        conn, name="Identity Co", ats_platform="greenhouse",
        ats_slug="identity-co", is_watchlist=True,
    )
    conn.close()
    return str(path), company_id


def _ingest(conn, company_id, external_id, **overrides):
    data = {
        "source": "greenhouse",
        "source_scope": "identity-co",
        "company_id": company_id,
        "native_job_id": external_id,
        "title": "Software Engineer",
        "location": "Bengaluru",
        "job_url": f"https://boards.greenhouse.io/identity-co/jobs/{external_id}",
        "description": "Initial description",
        "posted_date": "2026-08-01T00:00:00Z",
    }
    data.update(overrides)
    return ingest_job(conn, **data)


def test_same_company_title_location_with_different_ids_creates_two(database):
    path, company_id = database
    conn = get_connection(path)
    assert _ingest(conn, company_id, "req-1").action == "inserted"
    assert _ingest(conn, company_id, "req-2").action == "inserted"
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2
    conn.close()


def test_same_identity_updates_source_fields_and_preserves_user_fields(database):
    path, company_id = database
    conn = get_connection(path)
    first = _ingest(conn, company_id, "req-1")
    update_job_status(conn, first.job_id, "applied")
    conn.execute(
        """UPDATE jobs SET resume_version_used='resume-v2', notes='call recruiter',
                  response_received=1, response_date='2026-08-02', relevance_score=0.92
           WHERE id=?""",
        (first.job_id,),
    )

    second = _ingest(
        conn, company_id, "req-1", title="Senior Software Engineer",
        location="Remote - India", description="Updated source description",
        salary_range="₹40L–₹50L",
    )
    assert second.action == "updated"
    assert second.job_id == first.job_id
    job = get_job(conn, first.job_id)
    assert job["title"] == "Senior Software Engineer"
    assert job["location"] == "Remote - India"
    assert job["description"] == "Updated source description"
    assert job["status"] == "applied"
    assert job["applied_date"] is not None
    assert job["resume_version_used"] == "resume-v2"
    assert job["notes"] == "call recruiter"
    assert job["response_received"] == 1
    assert job["relevance_score"] == 0.92
    assert conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 1
    conn.close()


def test_same_raw_id_from_different_sources_creates_two(database):
    path, company_id = database
    conn = get_connection(path)
    _ingest(conn, company_id, "shared-id")
    outcome = ingest_job(
        conn, source="lever", source_scope="identity-co", company_id=company_id,
        native_job_id="shared-id", title="Software Engineer", location="Bengaluru",
        job_url="https://jobs.lever.co/identity-co/shared-id",
    )
    assert outcome.action == "inserted"
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2
    conn.close()


def test_same_raw_id_from_different_scopes_creates_two(database):
    path, company_id = database
    conn = get_connection(path)
    _ingest(conn, company_id, "shared-id")
    outcome = ingest_job(
        conn, source="greenhouse", source_scope="acquired-board",
        company_id=company_id, native_job_id="shared-id",
        title="Software Engineer", location="Bengaluru",
        job_url="https://boards.greenhouse.io/acquired-board/jobs/shared-id",
    )
    assert outcome.action == "inserted"
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2
    conn.close()


def test_canonical_url_fallback_is_stable_and_removes_only_tracking(database):
    path, company_id = database
    first_url = "HTTPS://Jobs.Example.COM/posting/42?view=full&utm_source=email#details"
    second_url = "https://jobs.example.com/posting/42?utm_medium=alert&view=full"
    assert canonicalize_job_url(first_url) == "https://jobs.example.com/posting/42?view=full"
    assert derive_url_identity(first_url) == derive_url_identity(second_url)

    conn = get_connection(path)
    first = ingest_job(
        conn, source="custom", source_scope="example", company_id=company_id,
        native_job_id=None, title="Engineer", job_url=first_url,
    )
    second = ingest_job(
        conn, source="custom", source_scope="example", company_id=company_id,
        native_job_id=None, title="Engineer II", job_url=second_url,
    )
    assert first.action == "inserted"
    assert second.action == "updated"
    assert first.job_id == second.job_id
    job = get_job(conn, first.job_id)
    assert job["identity_method"] == "canonical_url"
    assert job["source_job_id"].startswith("url:")
    conn.close()


def test_non_tracking_query_parameters_are_identity_significant():
    first = derive_url_identity("https://example.com/job?posting=1")
    second = derive_url_identity("https://example.com/job?posting=2")
    assert first != second


def test_missing_identity_enters_quarantine(database):
    path, company_id = database
    conn = get_connection(path)
    result = ingest_job(
        conn, source="custom", source_scope="example", company_id=company_id,
        native_job_id=None, job_url=None, title="Unidentified role",
        raw={"title": "Unidentified role"},
    )
    assert result.action == "quarantined"
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    quarantine = conn.execute("SELECT * FROM ingest_quarantine").fetchone()
    assert quarantine["resolution_state"] == "pending"
    assert "neither" in quarantine["reason"]
    conn.close()


def test_conflicting_identity_reuse_is_quarantined_without_overwrite(database):
    path, company_id = database
    conn = get_connection(path)
    other_company = add_company(conn, name="Different Co", is_watchlist=True)
    first = _ingest(conn, company_id, "req-conflict")
    update_job_status(conn, first.job_id, "applied")
    result = _ingest(
        conn, other_company, "req-conflict", title="Unrelated Role",
        job_url="https://malicious.example/jobs/req-conflict",
    )
    assert result.action == "quarantined"
    job = get_job(conn, first.job_id)
    assert job["company_id"] == company_id
    assert job["title"] == "Software Engineer"
    assert job["status"] == "applied"
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM ingest_quarantine").fetchone()[0] == 1
    conn.close()


def test_unrelated_url_reuse_for_same_company_is_quarantined(database):
    path, company_id = database
    conn = get_connection(path)
    first = _ingest(conn, company_id, "req-url")
    result = _ingest(
        conn, company_id, "req-url",
        job_url="https://unrelated.example/opportunities/req-url",
    )
    assert result.action == "quarantined"
    assert get_job(conn, first.job_id)["job_url"].startswith("https://boards.greenhouse.io")
    conn.close()


def test_application_sync_only_after_first_applied(database):
    path, company_id = database
    conn = get_connection(path)
    job_id = _ingest(conn, company_id, "req-flow").job_id
    update_job_status(conn, job_id, "rejected")
    assert conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 0
    update_job_status(conn, job_id, "applied")
    applied_date = get_job(conn, job_id)["applied_date"]
    update_job_status(conn, job_id, "interview")
    application = conn.execute("SELECT * FROM applications WHERE job_id=?", (job_id,)).fetchone()
    assert application["status"] == "interview"
    assert application["applied_date"] == applied_date
    update_job_status(conn, job_id, "offer")
    assert conn.execute(
        "SELECT status FROM applications WHERE job_id=?", (job_id,)
    ).fetchone()[0] == "offer"
    conn.close()


def test_concurrent_same_identity_persists_exactly_one_row(database):
    path, company_id = database
    barrier = Barrier(8)

    def worker(index: int):
        conn = get_connection(path)
        try:
            barrier.wait()
            return _ingest(
                conn, company_id, "req-race", description=f"description-{index}"
            ).action
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=8) as pool:
        actions = list(pool.map(worker, range(8)))
    conn = get_connection(path)
    assert conn.execute(
        """SELECT COUNT(*) FROM jobs
           WHERE source='greenhouse' AND source_scope='identity-co'
             AND source_job_id='req-race'"""
    ).fetchone()[0] == 1
    assert actions.count("inserted") == 1
    assert actions.count("updated") == 7
    conn.close()
