"""UTC interval scheduling and atomic scheduled-request materialization."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from core.company_discovery import evaluate_scrape_eligibility
from core.db import transaction
from core.scrape_queue import (
    Clock,
    enqueue_scrape_request,
    queue_summary,
    serialize_request,
    utc_now,
)


class ScheduleConflictError(RuntimeError):
    pass


def _as_utc(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def validate_timezone(value: str) -> str:
    clean = (value or "").strip()
    if not clean or len(clean) > 100:
        raise ValueError("Timezone must be a valid IANA timezone")
    try:
        ZoneInfo(clean)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Timezone must be a valid IANA timezone") from exc
    return clean


def validate_interval(value: int) -> int:
    try:
        interval = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Interval must be an integer number of minutes") from exc
    if not 60 <= interval <= 10080:
        raise ValueError("Interval must be between 60 and 10080 minutes")
    return interval


def _display(value: str | None, timezone_name: str) -> str | None:
    if not value:
        return None
    return _as_utc(value).astimezone(ZoneInfo(timezone_name)).isoformat()


def get_schedule(conn: sqlite3.Connection) -> dict:
    row = conn.execute(
        "SELECT * FROM scrape_schedule_state WHERE singleton_id=1"
    ).fetchone()
    if row is None:
        raise RuntimeError("Schedule state is missing")
    result = dict(row)
    result["enabled"] = bool(result["enabled"])
    result["next_due_display"] = _display(
        result["next_due_at"], result["display_timezone"]
    )
    result["last_materialized_boundary_display"] = _display(
        result["last_materialized_boundary_at"], result["display_timezone"]
    )
    result["timezone"] = result["display_timezone"]
    return result


def update_schedule(
    conn: sqlite3.Connection,
    *,
    revision: int,
    enabled: bool | None = None,
    interval_minutes: int | None = None,
    timezone_name: str | None = None,
    clock: Clock | None = None,
) -> dict:
    if interval_minutes is not None:
        interval_minutes = validate_interval(interval_minutes)
    if timezone_name is not None:
        timezone_name = validate_timezone(timezone_name)
    with transaction(conn, immediate=True):
        old = conn.execute(
            "SELECT * FROM scrape_schedule_state WHERE singleton_id=1"
        ).fetchone()
        if old is None:
            raise RuntimeError("Schedule state is missing")
        if int(old["revision"]) != int(revision):
            raise ScheduleConflictError("Schedule revision is stale")
        new_enabled = bool(old["enabled"]) if enabled is None else bool(enabled)
        new_interval = int(old["interval_minutes"] if interval_minutes is None else interval_minutes)
        new_timezone = str(old["display_timezone"] if timezone_name is None else timezone_name)
        enabled_changed = new_enabled != bool(old["enabled"])
        interval_changed = new_interval != int(old["interval_minutes"])
        timezone_changed = new_timezone != old["display_timezone"]
        if not (enabled_changed or interval_changed or timezone_changed):
            return get_schedule(conn)
        now = utc_now(clock)
        next_due: str | None
        if not new_enabled:
            next_due = None
        elif enabled_changed or interval_changed or not old["next_due_at"]:
            next_due = (_as_utc(now) + timedelta(minutes=new_interval)).isoformat()
        else:
            next_due = str(old["next_due_at"])
        new_revision = int(old["revision"]) + 1
        conn.execute(
            """UPDATE scrape_schedule_state SET enabled=?, interval_minutes=?,
                   display_timezone=?, next_due_at=?, revision=?, updated_at=?
               WHERE singleton_id=1 AND revision=?""",
            (
                int(new_enabled), new_interval, new_timezone, next_due,
                new_revision, now, revision,
            ),
        )
        events: list[tuple[str, str]] = []
        if enabled_changed:
            events.append(("enabled" if new_enabled else "disabled", "operator_update"))
        if interval_changed:
            events.append(("interval_changed", "operator_update"))
        if timezone_changed:
            events.append(("timezone_changed", "display_only_update"))
        for kind, reason in events:
            conn.execute(
                """INSERT INTO scrape_schedule_events(
                       event_kind, old_revision, new_revision, reason, occurred_at
                   ) VALUES (?, ?, ?, ?, ?)""",
                (kind, int(old["revision"]), new_revision, reason, now),
            )
        return get_schedule(conn)


def materialize_due_request(
    conn: sqlite3.Connection, *, clock: Clock | None = None
) -> dict | None:
    """Create at most one due request and advance to the next future boundary."""
    with transaction(conn, immediate=True):
        schedule = conn.execute(
            "SELECT * FROM scrape_schedule_state WHERE singleton_id=1"
        ).fetchone()
        if not schedule or not schedule["enabled"] or not schedule["next_due_at"]:
            return None
        now_text = utc_now(clock)
        now = _as_utc(now_text)
        boundary = _as_utc(str(schedule["next_due_at"]))
        if now < boundary:
            return None
        interval = timedelta(minutes=int(schedule["interval_minutes"]))
        due_count = int((now - boundary).total_seconds() // interval.total_seconds()) + 1
        next_due = boundary + (interval * due_count)
        active = conn.execute(
            """SELECT * FROM scrape_requests
               WHERE trigger IN ('scheduled','scheduled_catch_up')
                 AND status IN ('queued','running','cancel_requested')
               ORDER BY requested_at, id LIMIT 1"""
        ).fetchone()
        revision = int(schedule["revision"])
        if active:
            conn.execute(
                """UPDATE scrape_requests
                   SET missed_interval_count=missed_interval_count+?
                   WHERE id=?""",
                (due_count, active["id"]),
            )
            conn.execute(
                """UPDATE scrape_schedule_state SET next_due_at=?,
                       last_materialized_boundary_at=?, updated_at=? WHERE singleton_id=1""",
                (next_due.isoformat(), boundary.isoformat(), now_text),
            )
            conn.execute(
                """INSERT INTO scrape_schedule_events(
                       event_kind, old_revision, new_revision, request_id, boundary_at,
                       missed_interval_count, reason, occurred_at
                   ) VALUES ('coalesced_tick', ?, ?, ?, ?, ?, ?, ?)""",
                (
                    revision, revision, active["id"], boundary.isoformat(), due_count,
                    "A prior scheduled request was still active.", now_text,
                ),
            )
            return serialize_request(conn, str(active["id"]))

        # Worker wake-ups are never perfectly aligned with the stored boundary.
        # A request is a catch-up only when at least one *additional* interval
        # was missed, not merely because materialization happened a few
        # milliseconds after the due instant.
        catch_up = due_count > 1
        result = enqueue_scrape_request(
            conn,
            trigger="scheduled_catch_up" if catch_up else "scheduled",
            schedule_revision=revision,
            scheduled_boundary_at=boundary.isoformat(),
            missed_interval_count=max(0, due_count - 1),
            clock=lambda: now,
        )
        conn.execute(
            """UPDATE scrape_schedule_state SET next_due_at=?,
                   last_materialized_boundary_at=?, updated_at=? WHERE singleton_id=1""",
            (next_due.isoformat(), boundary.isoformat(), now_text),
        )
        conn.execute(
            """INSERT INTO scrape_schedule_events(
                   event_kind, old_revision, new_revision, request_id, boundary_at,
                   missed_interval_count, reason, occurred_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "catch_up" if catch_up else "due", revision, revision,
                result.request["id"], boundary.isoformat(), max(0, due_count - 1),
                "Materialized one coalesced catch-up." if catch_up
                else "Materialized the due interval.", now_text,
            ),
        )
        return result.request


def automation_summary(conn: sqlite3.Connection, *, clock: Clock | None = None) -> dict:
    exclusions: dict[str, int] = {}
    eligible = 0
    for company in conn.execute("SELECT id FROM companies WHERE is_watchlist=1 ORDER BY id"):
        ok, reason = evaluate_scrape_eligibility(conn, int(company["id"]))
        if ok:
            eligible += 1
        else:
            exclusions[reason] = exclusions.get(reason, 0) + 1
    leader = conn.execute(
        "SELECT * FROM background_worker_leases WHERE name='automation_dispatcher'"
    ).fetchone()
    now = _as_utc(clock() if clock else datetime.now(timezone.utc))
    worker = {"state": "disabled", "owner": None, "heartbeat_at": None, "heartbeat_age_seconds": None}
    if leader:
        heartbeat = _as_utc(str(leader["heartbeat_at"]))
        expires = _as_utc(str(leader["expires_at"]))
        worker = {
            "state": "leader" if expires >= now else "stale",
            "owner": str(leader["owner"]),
            "heartbeat_at": str(leader["heartbeat_at"]),
            "heartbeat_age_seconds": max(0, int((now - heartbeat).total_seconds())),
        }
    last_success = conn.execute(
        """SELECT finished_at FROM scrape_requests WHERE status='succeeded'
           ORDER BY finished_at DESC LIMIT 1"""
    ).fetchone()
    request_statuses = {
        str(row["status"]): int(row["count"])
        for row in conn.execute(
            "SELECT status, COUNT(*) AS count FROM scrape_requests GROUP BY status"
        )
    }
    request_origins = {
        str(row["trigger"]): int(row["count"])
        for row in conn.execute(
            "SELECT trigger, COUNT(*) AS count FROM scrape_requests GROUP BY trigger"
        )
    }
    schedule_audit = conn.execute(
        """SELECT COALESCE(SUM(missed_interval_count),0) AS missed,
                  COALESCE(SUM(CASE WHEN event_kind='coalesced_tick' THEN 1 ELSE 0 END),0)
                      AS coalesced_ticks
           FROM scrape_schedule_events"""
    ).fetchone()
    execution_audit = conn.execute(
        """SELECT
               COALESCE(SUM(CASE WHEN event_kind='recovered' THEN 1 ELSE 0 END),0) AS recovered,
               COALESCE(SUM(CASE WHEN event_kind IN (
                   'superseded','supersession_requested'
               ) THEN 1 ELSE 0 END),0) AS fenced
           FROM scrape_execution_events"""
    ).fetchone()
    lifecycle = conn.execute(
        """SELECT COALESCE(SUM(total_found),0), COALESCE(SUM(new_added),0),
                  COALESCE(SUM(existing_updated),0), COALESCE(SUM(newly_closed),0),
                  COALESCE(SUM(reopened),0), COALESCE(SUM(quarantined),0)
           FROM scrape_work_items WHERE status IN ('succeeded','partial')"""
    ).fetchone()
    from notifications.service import notification_summary

    return {
        "schedule": get_schedule(conn),
        "eligible_target_count": eligible,
        "excluded_target_count": sum(exclusions.values()),
        "exclusion_counts": exclusions,
        "queue": queue_summary(conn, clock=clock),
        "worker": worker,
        "last_successful_run_at": last_success["finished_at"] if last_success else None,
        "requests_by_status": request_statuses,
        "requests_by_origin": request_origins,
        "missed_interval_count": int(schedule_audit["missed"]),
        "coalesced_tick_count": int(schedule_audit["coalesced_ticks"]),
        "lease_recovery_count": int(execution_audit["recovered"]),
        "fenced_result_count": int(execution_audit["fenced"]),
        "lifecycle_totals": {
            "found": int(lifecycle[0]), "new": int(lifecycle[1]),
            "updated": int(lifecycle[2]), "closed": int(lifecycle[3]),
            "reopened": int(lifecycle[4]), "quarantined": int(lifecycle[5]),
        },
        "notifications": notification_summary(conn),
        "recent_schedule_events": [dict(row) for row in conn.execute(
            "SELECT * FROM scrape_schedule_events ORDER BY id DESC LIMIT 10"
        )],
        "recent_execution_events": [dict(row) for row in conn.execute(
            "SELECT * FROM scrape_execution_events ORDER BY id DESC LIMIT 20"
        )],
        "recent_delivery_attempts": [dict(row) for row in conn.execute(
            "SELECT * FROM notification_delivery_attempts ORDER BY id DESC LIMIT 10"
        )],
    }
