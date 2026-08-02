from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core.db import add_company, get_connection, init_db
from core.scrape_queue import (
    claim_work_item,
    enqueue_scrape_request,
    recover_expired_work,
)


def test_expired_claim_is_recovered_without_applying_a_result(tmp_path):
    path = tmp_path / "worker.db"
    init_db(path, backup_dir=tmp_path / "backups")
    conn = get_connection(path)
    company_id = add_company(
        conn, name="Worker Co", ats_platform="lever",
        ats_slug="worker-co", is_watchlist=True,
    )
    conn.execute(
        """UPDATE company_discovery_state SET state='ready_to_scrape',
               reason_code='verified', accepted_platform='lever',
               accepted_board_id='worker-co', verification_kind='endpoint_verified',
               verified_at='2026-08-02T00:00:00+00:00', invalidated=0
           WHERE company_id=?""",
        (company_id,),
    )
    now = datetime(2026, 8, 2, tzinfo=timezone.utc)
    enqueue_scrape_request(
        conn, trigger="manual_company", company_id=company_id, clock=lambda: now
    )
    claim = claim_work_item(conn, owner="lost", lease_seconds=30, clock=lambda: now)
    assert claim is not None
    assert recover_expired_work(
        conn, clock=lambda: now + timedelta(seconds=31)
    ) == 1
    row = conn.execute("SELECT * FROM scrape_work_items WHERE id=?", (claim.id,)).fetchone()
    assert row["status"] == "retry_wait"
    assert row["lease_token"] is None
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    conn.close()
