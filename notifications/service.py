"""Transactional notification events, inbox state, and Telegram digests."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable

from core.db import transaction


Clock = Callable[[], datetime]


class NotificationNotFound(RuntimeError):
    pass


class NotificationConflict(RuntimeError):
    pass


def _now(clock: Clock | None = None) -> str:
    value = clock() if clock else datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _later(seconds: float, clock: Clock | None = None) -> str:
    value = clock() if clock else datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return (value.astimezone(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def _event_key(source: str, scope: str, source_job_id: str) -> str:
    value = json.dumps(
        ["new_job", source, scope, source_job_id],
        separators=(",", ":"), ensure_ascii=False,
    )
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def create_pending_event(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    company_id: int,
    source: str,
    source_scope: str,
    source_job_id: str,
    scrape_id: int,
    work_item_id: str,
    clock: Clock | None = None,
) -> int:
    """Record a hidden candidate in the same transaction as a new job insert."""
    now = _now(clock)
    conn.execute(
        """INSERT INTO job_notification_events(
               event_key, event_type, source, source_scope, source_job_id,
               job_id, company_id, first_seen_scrape_id, first_seen_work_item_id,
               state, reason_code, created_at
           ) VALUES (?, 'new_job', ?, ?, ?, ?, ?, ?, ?,
                     'pending_reconciliation', 'awaiting_complete_snapshot', ?)
           ON CONFLICT(event_type, source, source_scope, source_job_id) DO NOTHING""",
        (
            _event_key(source, source_scope, source_job_id), source, source_scope,
            source_job_id, job_id, company_id, scrape_id, work_item_id, now,
        ),
    )
    row = conn.execute(
        """SELECT id FROM job_notification_events
           WHERE event_type='new_job' AND source=? AND source_scope=? AND source_job_id=?""",
        (source, source_scope, source_job_id),
    ).fetchone()
    if row is None:
        raise RuntimeError("Could not materialize notification candidate")
    return int(row["id"])


def finalize_reconciliation(
    conn: sqlite3.Connection,
    *,
    source: str,
    source_scope: str,
    seen_job_ids: Iterable[int],
    scrape_id: int,
    work_item_id: str,
    request_id: str,
    authoritative_complete: bool,
    clock: Clock | None = None,
) -> dict:
    """Promote seen candidates, or leave every candidate hidden on partials."""
    if not authoritative_complete:
        return {"ready": 0, "suppressed": 0}
    now = _now(clock)
    seen = sorted({int(value) for value in seen_job_ids})
    promoted = 0
    if seen:
        placeholders = ",".join("?" for _ in seen)
        cursor = conn.execute(
            f"""UPDATE job_notification_events
                SET state='ready', reason_code='authoritative_confirmation',
                    release_scrape_id=?, release_work_item_id=?, release_request_id=?,
                    ready_at=?
                WHERE source=? AND source_scope=? AND state='pending_reconciliation'
                  AND job_id IN ({placeholders})""",
            (scrape_id, work_item_id, request_id, now, source, source_scope, *seen),
        )
        promoted = int(cursor.rowcount)
    if seen:
        placeholders = ",".join("?" for _ in seen)
        cursor = conn.execute(
            f"""UPDATE job_notification_events
                SET state='suppressed', reason_code='absent_from_complete_snapshot',
                    suppressed_at=?
                WHERE source=? AND source_scope=? AND state='pending_reconciliation'
                  AND job_id NOT IN ({placeholders})""",
            (now, source, source_scope, *seen),
        )
    else:
        cursor = conn.execute(
            """UPDATE job_notification_events
               SET state='suppressed', reason_code='absent_from_complete_snapshot',
                   suppressed_at=?
               WHERE source=? AND source_scope=? AND state='pending_reconciliation'""",
            (now, source, source_scope),
        )
    suppressed = int(cursor.rowcount)
    conn.execute(
        """INSERT INTO notification_inbox(event_id, created_at)
           SELECT id, ready_at FROM job_notification_events
           WHERE state='ready' AND source=? AND source_scope=?
             AND release_scrape_id=?
           ON CONFLICT(event_id) DO NOTHING""",
        (source, source_scope, scrape_id),
    )
    return {"ready": promoted, "suppressed": suppressed}


def list_notifications(
    conn: sqlite3.Connection,
    *,
    unread_only: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    where = "WHERE i.read_at IS NULL" if unread_only else ""
    rows = conn.execute(
        f"""SELECT i.id, i.created_at, i.read_at, e.id AS event_id,
                   e.ready_at AS discovered_at, e.release_request_id AS request_id,
                   e.source, e.source_scope, e.source_job_id,
                   j.id AS job_id, j.title, j.location, j.job_url,
                   c.id AS company_id, c.name AS company_name
            FROM notification_inbox i
            JOIN job_notification_events e ON e.id=i.event_id
            JOIN jobs j ON j.id=e.job_id
            JOIN companies c ON c.id=e.company_id
            {where}
            ORDER BY i.created_at DESC, i.id DESC LIMIT ? OFFSET ?""",
        (min(200, max(1, limit)), max(0, offset)),
    ).fetchall()
    return [dict(row) for row in rows]


def notification_summary(conn: sqlite3.Connection) -> dict:
    unread = int(conn.execute(
        "SELECT COUNT(*) FROM notification_inbox WHERE read_at IS NULL"
    ).fetchone()[0])
    total = int(conn.execute("SELECT COUNT(*) FROM notification_inbox").fetchone()[0])
    pending = int(conn.execute(
        "SELECT COUNT(*) FROM job_notification_events WHERE state='pending_reconciliation'"
    ).fetchone()[0])
    channel = conn.execute(
        "SELECT * FROM notification_channel_state WHERE channel='telegram'"
    ).fetchone()
    digest_counts = {
        str(row["status"]): int(row["count"])
        for row in conn.execute(
            "SELECT status, COUNT(*) AS count FROM notification_digests GROUP BY status"
        )
    }
    return {
        "unread": unread,
        "total": total,
        "pending_reconciliation": pending,
        "telegram": dict(channel) if channel else None,
        "deliveries": {
            "queued": digest_counts.get("queued", 0),
            "retry_wait": digest_counts.get("retry_wait", 0),
            "failed": digest_counts.get("failed", 0),
            "delivery_unknown": digest_counts.get("delivery_unknown", 0),
        },
    }


def mark_read(
    conn: sqlite3.Connection, inbox_id: int, *, clock: Clock | None = None
) -> dict:
    with transaction(conn, immediate=True):
        row = conn.execute(
            "SELECT * FROM notification_inbox WHERE id=?", (inbox_id,)
        ).fetchone()
        if row is None:
            raise NotificationNotFound("Notification not found")
        conn.execute(
            "UPDATE notification_inbox SET read_at=COALESCE(read_at, ?) WHERE id=?",
            (_now(clock), inbox_id),
        )
        return dict(conn.execute(
            "SELECT * FROM notification_inbox WHERE id=?", (inbox_id,)
        ).fetchone())


def mark_all_read(conn: sqlite3.Connection, *, clock: Clock | None = None) -> int:
    with transaction(conn, immediate=True):
        cursor = conn.execute(
            "UPDATE notification_inbox SET read_at=? WHERE read_at IS NULL", (_now(clock),)
        )
        return int(cursor.rowcount)


def observe_telegram_configuration(
    conn: sqlite3.Connection,
    *,
    enabled: bool,
    token: str | None,
    chat_id: str | None,
    clock: Clock | None = None,
) -> dict:
    """Persist only booleans/health and establish an activation watermark."""
    configured = bool((token or "").strip() and (chat_id or "").strip())
    effective = bool(enabled and configured)
    health = "healthy" if effective else ("misconfigured" if enabled else "disabled")
    with transaction(conn, immediate=True):
        old = conn.execute(
            "SELECT * FROM notification_channel_state WHERE channel='telegram'"
        ).fetchone()
        activation = old["activation_event_id"] if old else None
        if effective and (not old or not old["enabled"]):
            activation = conn.execute(
                "SELECT MAX(id) FROM job_notification_events"
            ).fetchone()[0]
        conn.execute(
            """UPDATE notification_channel_state SET configured=?, enabled=?,
                   activation_event_id=?, health=?, last_error=?, updated_at=?
               WHERE channel='telegram'""",
            (
                int(configured), int(effective), activation, health,
                "Telegram is enabled but token or chat ID is missing." if enabled and not configured else None,
                _now(clock),
            ),
        )
        return dict(conn.execute(
            "SELECT * FROM notification_channel_state WHERE channel='telegram'"
        ).fetchone())


def _digest_entry(row: sqlite3.Row) -> str:
    location = str(row["location"] or "Location not listed").strip()
    link = str(row["job_url"] or "").strip()
    suffix = f"\n{link}" if link else ""
    return f"• {row['company_name']} — {row['title']}\n{location}{suffix}"


def render_digest(conn: sqlite3.Connection, digest_id: str) -> str:
    digest = conn.execute(
        "SELECT * FROM notification_digests WHERE id=?", (digest_id,)
    ).fetchone()
    if digest is None:
        raise NotificationNotFound("Delivery not found")
    rows = conn.execute(
        """SELECT j.title, j.location, j.job_url, c.name AS company_name
           FROM notification_digest_items di
           JOIN job_notification_events e ON e.id=di.event_id
           JOIN jobs j ON j.id=e.job_id
           JOIN companies c ON c.id=e.company_id
           WHERE di.digest_id=? ORDER BY di.position""",
        (digest_id,),
    ).fetchall()
    heading = "Jobify new jobs"
    if int(digest["part_count"]) > 1:
        heading += f" ({digest['part_number']}/{digest['part_count']})"
    return heading + "\n\n" + "\n\n".join(_digest_entry(row) for row in rows)


def materialize_request_digests(
    conn: sqlite3.Connection,
    request_id: str,
    *,
    max_entries: int = 20,
    max_chars: int = 3500,
    clock: Clock | None = None,
) -> list[str]:
    """Create deterministic bounded parts only after the canonical request ends."""
    with transaction(conn, immediate=True):
        request = conn.execute(
            "SELECT * FROM scrape_requests WHERE id=?", (request_id,)
        ).fetchone()
        if request is None:
            raise NotificationNotFound("Scrape request not found")
        if request["status"] not in {"succeeded", "partial", "failed", "cancelled"}:
            return []
        channel = conn.execute(
            "SELECT * FROM notification_channel_state WHERE channel='telegram'"
        ).fetchone()
        if not channel or not channel["enabled"] or not channel["configured"]:
            return []
        existing = conn.execute(
            "SELECT id FROM notification_digests WHERE request_id=? ORDER BY part_number",
            (request_id,),
        ).fetchall()
        if existing:
            return [str(row["id"]) for row in existing]
        watermark = int(channel["activation_event_id"] or 0)
        rows = conn.execute(
            """SELECT e.id, j.title, j.location, j.job_url, c.name AS company_name
               FROM job_notification_events e
               JOIN jobs j ON j.id=e.job_id
               JOIN companies c ON c.id=e.company_id
               WHERE e.state='ready' AND e.release_request_id=? AND e.id > ?
                 AND NOT EXISTS (
                     SELECT 1 FROM notification_digest_items di WHERE di.event_id=e.id
                 )
               ORDER BY lower(c.name), lower(j.title), e.source, e.source_scope,
                        e.source_job_id, e.id""",
            (request_id, watermark),
        ).fetchall()
        parts: list[list[sqlite3.Row]] = []
        current: list[sqlite3.Row] = []
        current_chars = 0
        for row in rows:
            length = len(_digest_entry(row)) + 2
            if current and (len(current) >= max_entries or current_chars + length > max_chars):
                parts.append(current)
                current, current_chars = [], 0
            current.append(row)
            current_chars += length
        if current:
            parts.append(current)
        now = _now(clock)
        ids: list[str] = []
        for part_number, part in enumerate(parts, start=1):
            digest_id = str(uuid.uuid4())
            heading = "Jobify new jobs"
            if len(parts) > 1:
                heading += f" ({part_number}/{len(parts)})"
            payload = heading + "\n\n" + "\n\n".join(
                _digest_entry(row) for row in part
            )
            payload_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
            conn.execute(
                """INSERT INTO notification_digests(
                       id, request_id, part_number, part_count, payload_hash,
                       status, available_at, created_at
                   ) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?)""",
                (
                    digest_id, request_id, part_number, len(parts), payload_hash,
                    now, now,
                ),
            )
            conn.executemany(
                """INSERT INTO notification_digest_items(digest_id, event_id, position)
                   VALUES (?, ?, ?)""",
                [(digest_id, int(row["id"]), position) for position, row in enumerate(part)],
            )
            ids.append(digest_id)
        return ids


def materialize_terminal_digests(conn: sqlite3.Connection, *, clock: Clock | None = None) -> int:
    requests = conn.execute(
        """SELECT DISTINCT e.release_request_id AS id
           FROM job_notification_events e
           JOIN scrape_requests r ON r.id=e.release_request_id
           WHERE e.state='ready' AND e.release_request_id IS NOT NULL
             AND r.status IN ('succeeded','partial','failed','cancelled')
             AND NOT EXISTS (
                 SELECT 1 FROM notification_digests d WHERE d.request_id=e.release_request_id
             ) ORDER BY e.release_request_id"""
    ).fetchall()
    return sum(len(materialize_request_digests(conn, str(row["id"]), clock=clock)) for row in requests)


def claim_digest(
    conn: sqlite3.Connection,
    *,
    owner: str,
    lease_seconds: float = 30,
    clock: Clock | None = None,
) -> dict | None:
    with transaction(conn, immediate=True):
        now = _now(clock)
        row = conn.execute(
            """SELECT * FROM notification_digests
               WHERE status IN ('queued','retry_wait') AND available_at <= ?
                 AND EXISTS (
                     SELECT 1 FROM notification_channel_state
                     WHERE channel='telegram' AND enabled=1 AND configured=1
                 )
               ORDER BY available_at, request_id, part_number LIMIT 1""",
            (now,),
        ).fetchone()
        if row is None:
            return None
        token = str(uuid.uuid4())
        generation = int(row["lease_generation"]) + 1
        conn.execute(
            """UPDATE notification_digests SET status='running', attempts=attempts+1,
                   lease_owner=?, lease_token=?, lease_generation=?, lease_expires_at=?,
                   started_at=COALESCE(started_at, ?), last_error=NULL
               WHERE id=? AND status IN ('queued','retry_wait')""",
            (owner, token, generation, _later(lease_seconds, clock), now, row["id"]),
        )
        claimed = dict(conn.execute(
            "SELECT * FROM notification_digests WHERE id=?", (row["id"],)
        ).fetchone())
        claimed["text"] = render_digest(conn, str(row["id"]))
        return claimed


def finalize_delivery(
    conn: sqlite3.Connection,
    claim: dict,
    *,
    outcome: str,
    duration_ms: int,
    http_status: int | None = None,
    error_code: str | None = None,
    provider_message_id: str | None = None,
    clock: Clock | None = None,
) -> str:
    allowed = {
        "succeeded", "definitive_transient_failure", "permanent_failure", "delivery_unknown"
    }
    if outcome not in allowed:
        raise ValueError("Invalid delivery outcome")
    with transaction(conn, immediate=True):
        row = conn.execute(
            "SELECT * FROM notification_digests WHERE id=?", (claim["id"],)
        ).fetchone()
        if not row or row["status"] != "running" or (
            row["lease_owner"] != claim["lease_owner"]
            or row["lease_token"] != claim["lease_token"]
            or int(row["lease_generation"]) != int(claim["lease_generation"])
        ):
            raise NotificationConflict("Stale delivery lease")
        now = _now(clock)
        if outcome == "succeeded":
            status, available, finished = "succeeded", row["available_at"], now
        elif outcome == "definitive_transient_failure" and int(row["attempts"]) < 3:
            status, available, finished = "retry_wait", _later(60 if int(row["attempts"]) == 1 else 300, clock), None
        elif outcome == "delivery_unknown":
            status, available, finished = "delivery_unknown", row["available_at"], now
        else:
            status, available, finished = "failed", row["available_at"], now
        conn.execute(
            """INSERT INTO notification_delivery_attempts(
                   digest_id, attempt_number, outcome, http_status, ambiguous,
                   error_code, duration_ms, occurred_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                row["id"], int(row["attempts"]), outcome, http_status,
                int(outcome == "delivery_unknown"), (error_code or "")[:200] or None,
                max(0, int(duration_ms)), now,
            ),
        )
        conn.execute(
            """UPDATE notification_digests SET status=?, available_at=?,
                   provider_message_id=?, last_error=?, finished_at=?,
                   lease_owner=NULL, lease_token=NULL, lease_expires_at=NULL
               WHERE id=?""",
            (
                status, available, provider_message_id,
                None if outcome == "succeeded" else (error_code or outcome)[:2000],
                finished, row["id"],
            ),
        )
        if outcome == "succeeded":
            conn.execute(
                """UPDATE notification_channel_state SET health='healthy',
                       last_success_at=?, last_error=NULL, updated_at=?
                   WHERE channel='telegram'""",
                (now, now),
            )
        else:
            conn.execute(
                """UPDATE notification_channel_state SET health='degraded',
                       last_error=?, updated_at=? WHERE channel='telegram'""",
                ((error_code or outcome)[:2000], now),
            )
        return status


def retry_delivery(
    conn: sqlite3.Connection,
    digest_id: str,
    *,
    confirm_possible_duplicate: bool = False,
    clock: Clock | None = None,
) -> dict:
    with transaction(conn, immediate=True):
        row = conn.execute(
            "SELECT * FROM notification_digests WHERE id=?", (digest_id,)
        ).fetchone()
        if row is None:
            raise NotificationNotFound("Delivery not found")
        if row["status"] == "succeeded":
            raise NotificationConflict("Successful deliveries cannot be retried")
        if row["status"] == "delivery_unknown" and not confirm_possible_duplicate:
            raise NotificationConflict(
                "Delivery outcome is unknown; confirm possible duplication before retrying"
            )
        if row["status"] not in {"failed", "delivery_unknown"}:
            raise NotificationConflict("Delivery is not eligible for an operator retry")
        conn.execute(
            """UPDATE notification_digests SET status='queued', available_at=?,
                   finished_at=NULL, last_error=NULL WHERE id=?""",
            (_now(clock), digest_id),
        )
        return dict(conn.execute(
            "SELECT * FROM notification_digests WHERE id=?", (digest_id,)
        ).fetchone())


def recover_expired_deliveries(
    conn: sqlite3.Connection, *, clock: Clock | None = None
) -> int:
    """A crash after transmission is ambiguous and is never auto-retried."""
    with transaction(conn, immediate=True):
        now = _now(clock)
        rows = conn.execute(
            """SELECT * FROM notification_digests
               WHERE status='running' AND lease_expires_at < ?""",
            (now,),
        ).fetchall()
        for row in rows:
            conn.execute(
                """INSERT OR IGNORE INTO notification_delivery_attempts(
                       digest_id, attempt_number, outcome, ambiguous, error_code,
                       duration_ms, occurred_at
                   ) VALUES (?, ?, 'delivery_unknown', 1,
                             'worker_lost_after_delivery_claim', 0, ?)""",
                (row["id"], row["attempts"], now),
            )
            conn.execute(
                """UPDATE notification_digests SET status='delivery_unknown',
                       last_error='Worker lease expired after the provider attempt began.',
                       finished_at=?, lease_owner=NULL, lease_token=NULL,
                       lease_expires_at=NULL WHERE id=?""",
                (now, row["id"]),
            )
        return len(rows)
