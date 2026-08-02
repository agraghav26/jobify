from __future__ import annotations

import asyncio

import httpx

from core.db import add_company, get_connection, init_db
from notifications.service import (
    create_pending_event,
    finalize_reconciliation,
    list_notifications,
    mark_all_read,
    notification_summary,
)
from notifications.telegram import TelegramAdapter


def _event_database(tmp_path):
    path = tmp_path / "notifications.db"
    init_db(path, backup_dir=tmp_path / "backups")
    conn = get_connection(path)
    company_id = add_company(conn, name="Notify Co", is_watchlist=True)
    conn.execute(
        """INSERT INTO scrape_requests(
               id, trigger, selection_snapshot, request_fingerprint, status,
               requested_at, finished_at, duration_ms
           ) VALUES ('request-1','run_now','{}',?, 'succeeded',
                     '2026-08-02T00:00:00+00:00','2026-08-02T00:00:01+00:00',1000)""",
        ("a" * 64,),
    )
    conn.execute(
        """INSERT INTO scrape_work_items(
               id, company_id, company_name, platform, source_scope,
               config_revision, originating_request_id, notification_request_id,
               priority, status, available_at, created_at, finished_at
           ) VALUES ('work-1',?,'Notify Co','greenhouse','notify-co',0,
                     'request-1','request-1',80,'succeeded',
                     '2026-08-02T00:00:00+00:00','2026-08-02T00:00:00+00:00',
                     '2026-08-02T00:00:01+00:00')""",
        (company_id,),
    )
    scrape_id = conn.execute(
        """INSERT INTO scrape_log(
               company_id, platform, source_scope, started_at, finished_at,
               status, reconciliation_status, scrape_work_item_id, attempt_number
           ) VALUES (?,'greenhouse','notify-co','2026-08-02T00:00:00+00:00',
                     '2026-08-02T00:00:01+00:00','partial','skipped_incomplete',
                     'work-1',1)""",
        (company_id,),
    ).lastrowid
    job_id = conn.execute(
        """INSERT INTO jobs(
               source, source_scope, source_job_id, identity_method, title,
               company_id, status, discovered_date, created_at, updated_at,
               source_state
           ) VALUES ('greenhouse','notify-co','job-1','native_id','Engineer',?,
                     'new','2026-08-02T00:00:00+00:00','2026-08-02T00:00:00+00:00',
                     '2026-08-02T00:00:00+00:00','open')""",
        (company_id,),
    ).lastrowid
    return conn, company_id, int(scrape_id), int(job_id)


def test_partial_candidate_is_hidden_until_complete_confirmation(tmp_path):
    conn, company_id, scrape_id, job_id = _event_database(tmp_path)
    create_pending_event(
        conn, job_id=job_id, company_id=company_id, source="greenhouse",
        source_scope="notify-co", source_job_id="job-1", scrape_id=scrape_id,
        work_item_id="work-1",
    )
    finalize_reconciliation(
        conn, source="greenhouse", source_scope="notify-co", seen_job_ids=[job_id],
        scrape_id=scrape_id, work_item_id="work-1", request_id="request-1",
        authoritative_complete=False,
    )
    assert list_notifications(conn) == []
    finalize_reconciliation(
        conn, source="greenhouse", source_scope="notify-co", seen_job_ids=[job_id],
        scrape_id=scrape_id, work_item_id="work-1", request_id="request-1",
        authoritative_complete=True,
    )
    assert len(list_notifications(conn)) == 1
    assert notification_summary(conn)["unread"] == 1
    assert mark_all_read(conn) == 1
    assert notification_summary(conn)["unread"] == 0
    conn.close()


def test_telegram_classifies_success_without_exposing_credentials():
    async def transport(token, chat_id, text):
        assert token == "secret-token"
        assert chat_id == "chat"
        assert text == "digest"
        return httpx.Response(
            200,
            json={"ok": True, "result": {"message_id": 42}},
            request=httpx.Request("POST", "https://api.telegram.org/redacted"),
        )

    result = asyncio.run(TelegramAdapter(
        token="secret-token", chat_id="chat", transport=transport
    ).deliver("digest"))
    assert result.outcome == "succeeded"
    assert result.provider_message_id == "42"
    assert "secret-token" not in repr(result)
