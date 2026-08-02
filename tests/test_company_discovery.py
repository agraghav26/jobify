from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from core.ats_contracts import endpoint_url
from core.company_discovery import (
    DiscoveryEvidence, DiscoveryOutcome, add_or_reactivate_and_enqueue,
    apply_discovery_outcome, discover_company, enqueue_discovery,
    evaluate_scrape_eligibility, get_discovery, store_evidence,
)
from core.db import add_job, get_connection, init_db
from core.http_safety import SafeResponse


FIXTURES = Path(__file__).parent / "fixtures"


class MapClient:
    def __init__(self, responses):
        self.responses = responses
        self.requested = []

    async def get(self, url):
        self.requested.append(url)
        value = self.responses.get(url)
        if value is None:
            return SafeResponse(404, url, {}, b"")
        status, body = value
        return SafeResponse(status, url, {}, body)


def test_unique_empty_greenhouse_endpoint_is_ready_and_all_candidates_complete():
    url = endpoint_url("greenhouse", "exampleco")
    client = MapClient({url: (200, b'{"jobs": []}')})
    outcome = asyncio.run(discover_company("Example Co", http_client=client))
    assert outcome.state == "ready_to_scrape"
    assert (outcome.accepted_platform, outcome.accepted_board_id) == ("greenhouse", "exampleco")
    assert outcome.completed_probe_count == outcome.planned_probe_count
    assert len(client.requested) > 1


def test_multiple_strict_supported_targets_require_input():
    client = MapClient({
        endpoint_url("greenhouse", "exampleco"): (200, b'{"jobs": []}'),
        endpoint_url("lever", "exampleco"): (200, b"[]"),
    })
    outcome = asyncio.run(discover_company("Example Co", http_client=client))
    assert outcome.state == "needs_input"
    assert outcome.reason_code == "multiple_verified_targets"


def test_manual_career_page_is_scanned_without_suppressing_endpoint_probes():
    career = "https://example.com/careers"
    html = (FIXTURES / "career_page_with_lever.html").read_bytes()
    client = MapClient({
        career: (200, html),
        endpoint_url("lever", "exampleco"): (200, b"[]"),
    })
    outcome = asyncio.run(
        discover_company("Example Co", career_page_url=career, http_client=client)
    )
    assert outcome.state == "ready_to_scrape"
    assert outcome.accepted_platform == "lever"
    assert career in client.requested
    assert any("boards-api.greenhouse.io" in url for url in client.requested)


def test_rippling_style_platform_signature_is_unsupported_and_url_retained():
    career = "https://example.com/careers"
    html = (FIXTURES / "career_page_rippling_custom.html").read_bytes()
    outcome = asyncio.run(discover_company(
        "Example Co", career_page_url=career,
        http_client=MapClient({career: (200, html)}),
    ))
    assert outcome.state == "unsupported"
    assert outcome.accepted_platform == "custom"
    assert outcome.accepted_career_page_url == career


def test_atomic_add_is_idempotent_and_discovery_does_not_touch_job_or_scrape_tables(tmp_path):
    path = tmp_path / "discovery.db"
    init_db(path)
    conn = get_connection(path)
    created = add_or_reactivate_and_enqueue(conn, "  Example   Co ")
    repeated = add_or_reactivate_and_enqueue(conn, "example co")
    assert created["company_id"] == repeated["company_id"]
    assert created["run_id"] == repeated["run_id"]
    add_job(
        conn, source="manual", source_scope="manual", source_job_id="keep",
        title="Preserved", company_id=created["company_id"],
    )
    before = {
        table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in ("jobs", "scrape_log", "job_source_state_events", "applications")
    }
    evidence = DiscoveryEvidence(
        "endpoint_verified", "ats_endpoint", "name_derived", "verified",
        "greenhouse", "exampleco", endpoint_url("greenhouse", "exampleco"),
        200, "a" * 64,
    )
    store_evidence(conn, created["run_id"], created["company_id"], evidence)
    apply_discovery_outcome(conn, created["run_id"], DiscoveryOutcome(
        "ready_to_scrape", "unique_endpoint_verified", "verified", (evidence,),
        1, 1, "greenhouse", "exampleco", None, "endpoint_verified",
        selected_evidence_index=0,
    ))
    after = {
        table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in before
    }
    assert after == before
    assert evaluate_scrape_eligibility(conn, created["company_id"]) == (True, "eligible")
    assert get_discovery(conn, created["company_id"])["state"] == "ready_to_scrape"
    conn.close()


def test_changed_input_supersedes_queued_request_and_events_are_append_only(tmp_path):
    path = tmp_path / "supersede.db"
    init_db(path)
    conn = get_connection(path)
    result = add_or_reactivate_and_enqueue(conn, "Supersede Co")
    with conn:
        second, queued = enqueue_discovery(
            conn, result["company_id"], career_page_url="https://example.com/careers",
            trigger="user_input", explicit=False,
        )
    assert queued and second != result["run_id"]
    assert conn.execute(
        "SELECT status FROM company_discovery_runs WHERE id=?", (result["run_id"],)
    ).fetchone()[0] == "superseded"
    event_id = conn.execute("SELECT id FROM company_discovery_events LIMIT 1").fetchone()[0]
    with pytest.raises(Exception):
        conn.execute("DELETE FROM company_discovery_events WHERE id=?", (event_id,))
    conn.close()
