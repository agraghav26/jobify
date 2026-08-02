"""Authoritative exact-scope source lifecycle acceptance tests."""

from __future__ import annotations

import asyncio
import sqlite3
from unittest.mock import patch
import httpx
import pytest

from core.db import add_company, add_job, get_connection, get_job, init_db, update_job_status
from scrapers.base_scraper import BaseScraper, JobData, SourceSnapshot
from scrapers.greenhouse import GreenhouseScraper
from scrapers.lever import LeverScraper


class SnapshotScraper(BaseScraper):
    platform = "greenhouse"

    def __init__(self, conn, snapshots):
        super().__init__(conn=conn, client=None)
        self.snapshots = list(snapshots)

    async def fetch_jobs(self, slug: str) -> SourceSnapshot:
        value = self.snapshots.pop(0)
        if isinstance(value, BaseException):
            raise value
        return value

    def parse_job(self, raw: dict) -> JobData:
        if raw.get("parse_error"):
            raise ValueError("injected parse failure")
        return JobData(
            source_job_id=raw.get("id"), title=raw.get("title", ""),
            location=raw.get("location"), description=raw.get("description"),
            job_url=raw.get("url"),
        )


@pytest.fixture
def lifecycle_db(tmp_path):
    path = tmp_path / "lifecycle.db"
    init_db(path)
    conn = get_connection(path)
    company_id = add_company(
        conn, name="Lifecycle Co", ats_platform="greenhouse",
        ats_slug="lifecycle-co",
    )
    first = add_job(
        conn, source="greenhouse", source_scope="lifecycle-co",
        source_job_id="one", title="One", company_id=company_id,
        job_url="https://boards.greenhouse.io/lifecycle-co/jobs/one",
    )
    second = add_job(
        conn, source="greenhouse", source_scope="lifecycle-co",
        source_job_id="two", title="Two", company_id=company_id,
        job_url="https://boards.greenhouse.io/lifecycle-co/jobs/two",
    )
    yield conn, company_id, first, second
    conn.close()


def _snapshot(records, at="2026-08-02T10:00:00+00:00", complete=True):
    return SourceSnapshot(records, complete, at)


def _run(conn, company_id, *snapshots):
    scraper = SnapshotScraper(conn, snapshots)
    return [
        asyncio.run(scraper.scrape_company(company_id, "Lifecycle Co", "lifecycle-co"))
        for _snapshot_value in snapshots
    ]


def test_complete_empty_board_closes_exact_scope_once(lifecycle_db):
    conn, company_id, first, second = lifecycle_db
    first_result = _run(conn, company_id, _snapshot([]))[0]
    assert first_result.newly_closed == 2
    assert first_result.currently_open == 0
    assert first_result.reconciliation_status == "reconciled"
    closed_at = get_job(conn, first)["closed_at_source_at"]
    second_result = _run(
        conn, company_id, _snapshot([], "2026-08-02T11:00:00+00:00")
    )[0]
    assert second_result.newly_closed == 0
    assert get_job(conn, first)["closed_at_source_at"] == closed_at
    assert conn.execute("SELECT COUNT(*) FROM job_source_state_events").fetchone()[0] == 2
    assert get_job(conn, second)["source_state"] == "closed_at_source"


@pytest.mark.parametrize(
    "snapshot",
    [
        _snapshot([{"parse_error": True}], complete=True),
        _snapshot([{"id": None, "title": "No identity"}], complete=True),
        _snapshot([], complete=False),
    ],
)
def test_partial_parse_or_identity_failure_closes_nothing(lifecycle_db, snapshot):
    conn, company_id, first, second = lifecycle_db
    result = _run(conn, company_id, snapshot)[0]
    assert result.reconciliation_status == "skipped_incomplete"
    assert result.newly_closed == 0
    assert get_job(conn, first)["source_state"] == "open"
    assert get_job(conn, second)["source_state"] == "open"


def test_fetch_failure_and_cancellation_close_nothing(lifecycle_db):
    conn, company_id, first, _second = lifecycle_db
    request = httpx.Request("GET", "https://example.test")
    failure = httpx.HTTPStatusError(
        "gone", request=request, response=httpx.Response(404, request=request)
    )
    result = _run(conn, company_id, failure)[0]
    assert result.status == "failed"
    assert get_job(conn, first)["source_state"] == "open"

    scraper = SnapshotScraper(conn, [asyncio.CancelledError()])
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scraper.scrape_company(company_id, "Lifecycle Co", "lifecycle-co"))
    assert get_job(conn, first)["source_state"] == "open"


def test_reappearance_reopens_and_preserves_user_application_data(lifecycle_db):
    conn, company_id, first, _second = lifecycle_db
    update_job_status(conn, first, "applied")
    conn.execute(
        """UPDATE jobs SET notes='keep', resume_version_used='resume-v2',
                  response_received=1, relevance_score=.95 WHERE id=?""",
        (first,),
    )
    application_before = tuple(conn.execute(
        "SELECT * FROM applications WHERE job_id=?", (first,)
    ).fetchone())
    _run(conn, company_id, _snapshot([]))
    record = {
        "id": "one", "title": "One updated", "location": "Remote",
        "description": "new source data",
        "url": "https://boards.greenhouse.io/lifecycle-co/jobs/one",
    }
    result = _run(
        conn, company_id,
        _snapshot([record, {**record}], "2026-08-02T11:00:00+00:00", complete=False),
    )[0]
    job = get_job(conn, first)
    assert result.reopened == 1
    assert result.existing_updated == 1
    assert result.duplicates_skipped == 1
    assert result.reconciliation_status == "skipped_incomplete"
    assert job["source_state"] == "open"
    assert job["closed_at_source_at"] is None
    assert job["title"] == "One updated"
    assert job["status"] == "applied"
    assert job["notes"] == "keep"
    assert job["resume_version_used"] == "resume-v2"
    assert job["response_received"] == 1
    assert job["relevance_score"] == .95
    assert tuple(conn.execute(
        "SELECT * FROM applications WHERE job_id=?", (first,)
    ).fetchone()) == application_before
    transitions = conn.execute(
        "SELECT from_state, to_state FROM job_source_state_events WHERE job_id=? ORDER BY id",
        (first,),
    ).fetchall()
    assert [tuple(row) for row in transitions] == [
        ("open", "closed_at_source"), ("closed_at_source", "open")
    ]


def test_source_and_scope_isolation(lifecycle_db):
    conn, company_id, first, _second = lifecycle_db
    other_scope = add_job(
        conn, source="greenhouse", source_scope="other-scope",
        source_job_id="one", title="Other scope", company_id=company_id,
    )
    other_source = add_job(
        conn, source="lever", source_scope="lifecycle-co",
        source_job_id="one", title="Other source", company_id=company_id,
    )
    _run(conn, company_id, _snapshot([]))
    assert get_job(conn, first)["source_state"] == "closed_at_source"
    assert get_job(conn, other_scope)["source_state"] == "open"
    assert get_job(conn, other_source)["source_state"] == "open"


def test_scope_ownership_conflict_fails_without_mutation(lifecycle_db):
    conn, _company_id, first, _second = lifecycle_db
    other_company = add_company(conn, name="Other Co", ats_slug="lifecycle-co")
    result = _run(conn, other_company, _snapshot([]))[0]
    assert result.status == "failed"
    assert result.reconciliation_status == "failed"
    assert get_job(conn, first)["source_state"] == "open"


def test_identity_conflict_is_quarantined_and_closes_nothing(lifecycle_db):
    conn, company_id, first, second = lifecycle_db
    result = _run(conn, company_id, _snapshot([{
        "id": "one", "title": "Hostile replacement",
        "url": "https://unrelated.example/jobs/one",
    }]))[0]
    assert result.status == "partial"
    assert result.quarantined == 1
    assert result.newly_closed == 0
    assert get_job(conn, first)["title"] == "One"
    assert get_job(conn, first)["source_state"] == "open"
    assert get_job(conn, second)["source_state"] == "open"


def test_database_failure_rolls_back_jobs_events_watermark_and_success_counts(lifecycle_db):
    conn, company_id, first, second = lifecycle_db
    from scrapers import base_scraper

    original_finalize = base_scraper.finalize_scrape
    calls = 0

    def fail_first_finalize(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise sqlite3.OperationalError("injected finalization failure")
        return original_finalize(*args, **kwargs)

    observed = [{
        "id": "one", "title": "Mutated title",
        "url": "https://boards.greenhouse.io/lifecycle-co/jobs/one",
    }]
    with patch("scrapers.base_scraper.finalize_scrape", side_effect=fail_first_finalize):
        result = _run(conn, company_id, _snapshot(observed))[0]

    assert result.status == "failed"
    assert get_job(conn, first)["title"] == "One"
    assert get_job(conn, first)["last_seen_at"] is None
    assert get_job(conn, second)["source_state"] == "open"
    assert conn.execute("SELECT COUNT(*) FROM job_source_state_events").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM source_scope_sync").fetchone()[0] == 0
    log = conn.execute("SELECT * FROM scrape_log ORDER BY id DESC LIMIT 1").fetchone()
    assert log["status"] == "failed"
    assert log["new_added"] == log["existing_updated"] == log["newly_closed"] == 0


def test_newer_partial_watermark_supersedes_older_complete_snapshot(lifecycle_db):
    conn, company_id, first, _second = lifecycle_db
    newer = _snapshot(
        [{"id": "one", "title": "One", "url": "https://boards.greenhouse.io/lifecycle-co/jobs/one"}],
        "2026-08-02T12:00:00+00:00", complete=False,
    )
    older = _snapshot([], "2026-08-02T11:00:00+00:00", complete=True)
    first_result = _run(conn, company_id, newer)[0]
    second_result = _run(conn, company_id, older)[0]
    assert first_result.reconciliation_status == "skipped_incomplete"
    assert second_result.reconciliation_status == "superseded"
    assert get_job(conn, first)["source_state"] == "open"


def test_adapters_reject_malformed_empty_envelopes_and_accept_real_empty_lists():
    class Response:
        status_code = 200
        headers = {}

        def __init__(self, value):
            self.value = value

        def raise_for_status(self):
            return None

        def json(self):
            return self.value

    class Client:
        def __init__(self, value):
            self.value = value

        async def get(self, *_args, **_kwargs):
            return Response(self.value)

    with pytest.raises(ValueError):
        asyncio.run(GreenhouseScraper(None, Client({})).fetch_jobs("scope"))
    assert asyncio.run(
        GreenhouseScraper(None, Client({"jobs": []})).fetch_jobs("scope")
    ).is_complete
    with pytest.raises(ValueError):
        asyncio.run(LeverScraper(None, Client({})).fetch_jobs("scope"))
    assert asyncio.run(LeverScraper(None, Client([])).fetch_jobs("scope")).is_complete
