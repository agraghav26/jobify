"""Source-lifecycle ordering, reconciliation, and append-only audit helpers."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone


SOURCE_STATES = {"open", "closed_at_source"}
RECONCILIATION_STATUSES = {
    "not_attempted", "reconciled", "skipped_incomplete", "superseded", "failed"
}


class ScopeOwnershipError(RuntimeError):
    pass


def normalize_source_scope(source: str, source_scope: str) -> tuple[str, str]:
    clean_source = (source or "").strip().lower()
    clean_scope = (source_scope or "").strip().lower()
    if not clean_source:
        raise ValueError("Source is required")
    if not clean_scope:
        raise ValueError("Source scope is required")
    return clean_source, clean_scope


def _parsed_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def validate_scope_ownership(
    conn: sqlite3.Connection,
    *,
    source: str,
    source_scope: str,
    company_id: int,
) -> sqlite3.Row | None:
    watermark = conn.execute(
        """SELECT * FROM source_scope_sync
           WHERE source = ? AND source_scope = ?""",
        (source, source_scope),
    ).fetchone()
    if watermark and int(watermark["company_id"]) != company_id:
        raise ScopeOwnershipError(
            f"Scope {source}/{source_scope} is already owned by company "
            f"{watermark['company_id']}"
        )
    conflicting = conn.execute(
        """SELECT DISTINCT company_id FROM jobs
           WHERE source = ? AND source_scope = ?
             AND company_id IS NOT NULL AND company_id <> ?
           LIMIT 1""",
        (source, source_scope, company_id),
    ).fetchone()
    if conflicting:
        raise ScopeOwnershipError(
            f"Scope {source}/{source_scope} contains jobs owned by company "
            f"{conflicting['company_id']}"
        )
    return watermark


def snapshot_is_superseded(
    watermark: sqlite3.Row | None,
    *,
    snapshot_at: str,
    scrape_id: int,
) -> bool:
    if not watermark:
        return False
    incoming = (_parsed_timestamp(snapshot_at), scrape_id)
    applied = (
        _parsed_timestamp(watermark["latest_applied_snapshot_at"]),
        int(watermark["latest_applied_scrape_id"]),
    )
    return incoming <= applied


def advance_scope_watermark(
    conn: sqlite3.Connection,
    *,
    source: str,
    source_scope: str,
    company_id: int,
    snapshot_at: str,
    scrape_id: int,
    reconciled: bool,
    updated_at: str,
) -> None:
    complete_at = snapshot_at if reconciled else None
    complete_id = scrape_id if reconciled else None
    conn.execute(
        """INSERT INTO source_scope_sync (
               source, source_scope, company_id,
               latest_applied_snapshot_at, latest_applied_scrape_id,
               latest_complete_snapshot_at, latest_complete_scrape_id, updated_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(source, source_scope) DO UPDATE SET
               company_id = excluded.company_id,
               latest_applied_snapshot_at = excluded.latest_applied_snapshot_at,
               latest_applied_scrape_id = excluded.latest_applied_scrape_id,
               latest_complete_snapshot_at = CASE
                   WHEN excluded.latest_complete_snapshot_at IS NOT NULL
                   THEN excluded.latest_complete_snapshot_at
                   ELSE source_scope_sync.latest_complete_snapshot_at END,
               latest_complete_scrape_id = CASE
                   WHEN excluded.latest_complete_scrape_id IS NOT NULL
                   THEN excluded.latest_complete_scrape_id
                   ELSE source_scope_sync.latest_complete_scrape_id END,
               updated_at = excluded.updated_at""",
        (
            source, source_scope, company_id, snapshot_at, scrape_id,
            complete_at, complete_id, updated_at,
        ),
    )


def record_source_transition(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    scrape_run_id: int,
    from_state: str,
    to_state: str,
    occurred_at: str,
) -> None:
    conn.execute(
        """INSERT INTO job_source_state_events (
               job_id, scrape_run_id, from_state, to_state, occurred_at
           ) VALUES (?, ?, ?, ?, ?)""",
        (job_id, scrape_run_id, from_state, to_state, occurred_at),
    )


def close_missing_jobs(
    conn: sqlite3.Connection,
    *,
    source: str,
    source_scope: str,
    scrape_run_id: int,
    snapshot_at: str,
    batch_size: int = 400,
) -> int:
    rows = conn.execute(
        """SELECT id FROM jobs
           WHERE source = ? AND source_scope = ? AND source_state = 'open'
             AND (last_seen_scrape_id IS NULL OR last_seen_scrape_id <> ?)
           ORDER BY id""",
        (source, source_scope, scrape_run_id),
    ).fetchall()
    job_ids = [int(row["id"]) for row in rows]
    for offset in range(0, len(job_ids), batch_size):
        batch = job_ids[offset:offset + batch_size]
        conn.executemany(
            """UPDATE jobs SET source_state = 'closed_at_source',
                   closed_at_source_at = ?
               WHERE id = ? AND source_state = 'open'""",
            [(snapshot_at, job_id) for job_id in batch],
        )
        conn.executemany(
            """INSERT INTO job_source_state_events (
                   job_id, scrape_run_id, from_state, to_state, occurred_at
               ) VALUES (?, ?, 'open', 'closed_at_source', ?)""",
            [(job_id, scrape_run_id, snapshot_at) for job_id in batch],
        )
    return len(job_ids)


def count_open_in_scope(
    conn: sqlite3.Connection, *, source: str, source_scope: str
) -> int:
    return int(conn.execute(
        """SELECT COUNT(*) FROM jobs
           WHERE source = ? AND source_scope = ? AND source_state = 'open'""",
        (source, source_scope),
    ).fetchone()[0])


def get_source_state_history(
    conn: sqlite3.Connection, job_id: int
) -> list[dict]:
    rows = conn.execute(
        """SELECT e.*, sl.platform, sl.source_scope, sl.snapshot_at
           FROM job_source_state_events e
           JOIN scrape_log sl ON sl.id = e.scrape_run_id
           WHERE e.job_id = ?
           ORDER BY e.occurred_at DESC, e.id DESC""",
        (job_id,),
    ).fetchall()
    return [dict(row) for row in rows]
