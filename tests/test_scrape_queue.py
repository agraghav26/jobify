from __future__ import annotations

from datetime import datetime, timezone
import asyncio

import httpx
import pytest

from core.db import add_company, get_connection, init_db
from core.scrape_queue import (
    WorkItemFencedError,
    assert_work_item_fence,
    cancel_request,
    claim_work_item,
    enqueue_scrape_request,
    serialize_request,
)
from scrapers.greenhouse import GreenhouseScraper


def _ready_database(tmp_path):
    path = tmp_path / "queue.db"
    init_db(path, backup_dir=tmp_path / "backups")
    conn = get_connection(path)
    company_id = add_company(
        conn, name="Queue Co", ats_platform="greenhouse",
        ats_slug="queue-co", is_watchlist=True,
    )
    conn.execute(
        """UPDATE company_discovery_state SET state='ready_to_scrape',
               reason_code='test_verified', accepted_platform='greenhouse',
               accepted_board_id='queue-co', verification_kind='endpoint_verified',
               verified_at='2026-08-02T00:00:00+00:00', invalidated=0
           WHERE company_id=?""",
        (company_id,),
    )
    return conn, company_id


def test_manual_and_scheduled_requests_share_one_physical_item(tmp_path):
    conn, company_id = _ready_database(tmp_path)
    manual = enqueue_scrape_request(
        conn, trigger="manual_company", company_id=company_id
    ).request
    scheduled = enqueue_scrape_request(
        conn, trigger="scheduled", schedule_revision=0,
        scheduled_boundary_at="2026-08-02T04:00:00+00:00",
        clock=lambda: datetime(2026, 8, 2, 4, tzinfo=timezone.utc),
    ).request
    assert manual["owned_count"] == 1
    assert scheduled["coalesced_count"] == 1
    assert conn.execute("SELECT COUNT(*) FROM scrape_work_items").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM scrape_requests").fetchone()[0] == 2
    conn.close()


def test_explicit_idempotency_key_conflicts_only_for_changed_input(tmp_path):
    conn, company_id = _ready_database(tmp_path)
    first = enqueue_scrape_request(
        conn, trigger="manual_company", company_id=company_id,
        idempotency_key="stable-key",
    )
    again = enqueue_scrape_request(
        conn, trigger="manual_company", company_id=company_id,
        idempotency_key="stable-key",
    )
    assert again.created is False
    assert again.request["id"] == first.request["id"]
    with pytest.raises(Exception, match="different input"):
        enqueue_scrape_request(
            conn, trigger="manual_all", idempotency_key="stable-key"
        )
    conn.close()


def test_preapply_revision_fence_rejects_stale_claim(tmp_path):
    conn, company_id = _ready_database(tmp_path)
    request = enqueue_scrape_request(
        conn, trigger="manual_company", company_id=company_id
    ).request
    claim = claim_work_item(conn, owner="worker")
    assert claim is not None
    conn.execute(
        "UPDATE company_discovery_state SET config_revision=config_revision+1 WHERE company_id=?",
        (company_id,),
    )
    with pytest.raises(WorkItemFencedError, match="stale_configuration"):
        assert_work_item_fence(conn, claim)
    assert serialize_request(conn, request["id"])["status"] == "running"
    conn.close()


def test_cancelling_one_coalesced_request_preserves_shared_work(tmp_path):
    conn, company_id = _ready_database(tmp_path)
    first = enqueue_scrape_request(
        conn, trigger="manual_company", company_id=company_id
    ).request
    second = enqueue_scrape_request(
        conn, trigger="scheduled", schedule_revision=0,
        scheduled_boundary_at="2026-08-02T04:00:00+00:00",
    ).request
    cancelled = cancel_request(conn, first["id"])
    assert cancelled["status"] == "cancelled"
    work = conn.execute("SELECT * FROM scrape_work_items").fetchone()
    assert work["status"] == "queued"
    assert work["cancellation_requested"] == 0
    assert work["notification_request_id"] == second["id"]
    conn.close()


def test_old_scope_404_cannot_invalidate_new_accepted_revision(tmp_path):
    conn, company_id = _ready_database(tmp_path)
    enqueue_scrape_request(conn, trigger="manual_company", company_id=company_id)
    claim = claim_work_item(conn, owner="worker")
    assert claim is not None

    def switch_then_404(request):
        conn.execute(
            """UPDATE company_discovery_state SET accepted_board_id='new-board',
                   config_revision=config_revision+1 WHERE company_id=?""",
            (company_id,),
        )
        conn.execute(
            "UPDATE companies SET ats_slug='new-board' WHERE id=?", (company_id,)
        )
        return httpx.Response(404, request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(switch_then_404))
    try:
        result = asyncio.run(GreenhouseScraper(
            conn=conn, client=client
        ).scrape_company(company_id, "Queue Co", "queue-co", work_claim=claim))
    finally:
        asyncio.run(client.aclose())
    state = conn.execute(
        "SELECT * FROM company_discovery_state WHERE company_id=?", (company_id,)
    ).fetchone()
    assert result.status == "failed"
    assert state["state"] == "ready_to_scrape"
    assert state["accepted_board_id"] == "new-board"
    assert state["invalidated"] == 0
    conn.close()
