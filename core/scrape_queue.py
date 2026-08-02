"""Durable scrape requests and globally coalesced physical work items.

This module is the only admission and queue mutation boundary used by HTTP,
HTMX, CLI, and scheduled execution. Network adapters never choose targets.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable

from core.ats_contracts import normalize_board_id
from core.company_discovery import evaluate_scrape_eligibility
from core.db import get_company_by_id, transaction


Clock = Callable[[], datetime]
ACTIVE_REQUEST_STATUSES = {"queued", "running", "cancel_requested"}
TERMINAL_REQUEST_STATUSES = {"succeeded", "partial", "failed", "cancelled"}
WAITING_WORK_STATUSES = {"queued", "retry_wait"}
TERMINAL_WORK_STATUSES = {"succeeded", "partial", "failed", "cancelled", "superseded"}
SUPPORTED_PLATFORMS = {"greenhouse", "lever"}


class ScrapeQueueError(RuntimeError):
    """Base exception for stable queue contract errors."""


class ScrapeRequestNotFound(ScrapeQueueError):
    pass


class ScrapeQueueConflict(ScrapeQueueError):
    pass


class WorkItemFencedError(ScrapeQueueError):
    pass


@dataclass(frozen=True)
class EnqueueResult:
    request: dict
    created: bool


@dataclass(frozen=True)
class WorkClaim:
    id: str
    company_id: int
    company_name: str
    platform: str
    source_scope: str
    config_revision: int
    originating_request_id: str
    notification_request_id: str
    priority: int
    attempt_number: int
    lease_owner: str
    lease_token: str
    lease_generation: int

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "WorkClaim":
        return cls(
            id=str(row["id"]),
            company_id=int(row["company_id"]),
            company_name=str(row["company_name"]),
            platform=str(row["platform"]),
            source_scope=str(row["source_scope"]),
            config_revision=int(row["config_revision"]),
            originating_request_id=str(row["originating_request_id"]),
            notification_request_id=str(
                row["notification_request_id"] or row["originating_request_id"]
            ),
            priority=int(row["priority"]),
            attempt_number=int(row["claim_count"]),
            lease_owner=str(row["lease_owner"]),
            lease_token=str(row["lease_token"]),
            lease_generation=int(row["lease_generation"]),
        )


def _utc_datetime(value: datetime | str | None = None) -> datetime:
    if value is None:
        parsed = datetime.now(timezone.utc)
    elif isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def utc_now(clock: Clock | None = None) -> str:
    return _utc_datetime(clock() if clock else None).isoformat()


def _later(seconds: float, clock: Clock | None = None) -> str:
    return (_utc_datetime(clock() if clock else None) + timedelta(seconds=seconds)).isoformat()


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha(value: object) -> str:
    raw = value if isinstance(value, str) else _canonical_json(value)
    return hashlib.sha256(str(raw).encode("utf-8")).hexdigest()


def _priority(trigger: str) -> int:
    if trigger == "manual_company":
        return 100
    if trigger in {"manual_all", "run_now", "retry"}:
        return 80
    return 50


def _request_input_fingerprint(
    *, trigger: str, company_id: int | None, platform: str | None,
    parent_request_id: str | None, scheduled_boundary_at: str | None,
) -> str:
    # Scheduled requests have a separate boundary uniqueness layer. Manual
    # fingerprints intentionally represent caller input, not volatile targets.
    kind = "scheduled" if trigger in {"scheduled", "scheduled_catch_up"} else trigger
    return _sha({
        "trigger": kind,
        "company_id": company_id,
        "platform": platform,
        "parent_request_id": parent_request_id,
        "scheduled_boundary_at": scheduled_boundary_at,
    })


def _eligible_target(conn: sqlite3.Connection, company_id: int) -> tuple[dict | None, str]:
    company = get_company_by_id(conn, company_id)
    if company is None:
        return None, "company_not_found"
    eligible, reason = evaluate_scrape_eligibility(conn, company_id)
    if not eligible:
        return None, reason
    state = conn.execute(
        "SELECT * FROM company_discovery_state WHERE company_id=?", (company_id,)
    ).fetchone()
    if state is None:
        return None, "discovery_not_ready"
    platform = str(state["accepted_platform"] or "").strip().lower()
    if platform not in SUPPORTED_PLATFORMS:
        return None, "unsupported_platform"
    try:
        scope = normalize_board_id(state["accepted_board_id"] or "")
    except ValueError:
        return None, "invalid_board_id"
    return {
        "company_id": int(company["id"]),
        "company_name": str(company["name"]),
        "platform": platform,
        "source_scope": scope,
        "config_revision": int(state["config_revision"]),
    }, "eligible"


def _candidate_rows(
    conn: sqlite3.Connection,
    *, company_id: int | None, platform: str | None,
    selected_company_ids: Iterable[int] | None = None,
) -> list[sqlite3.Row]:
    if selected_company_ids is not None:
        ids = sorted({int(value) for value in selected_company_ids})
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        return list(conn.execute(
            f"SELECT * FROM companies WHERE id IN ({placeholders}) ORDER BY id", ids
        ))
    if company_id is not None:
        row = get_company_by_id(conn, company_id)
        if row is None:
            raise ScrapeRequestNotFound("Company not found")
        return [row]
    if platform:
        return list(conn.execute(
            """SELECT * FROM companies
               WHERE is_watchlist=1 AND lower(trim(COALESCE(ats_platform,'')))=?
               ORDER BY id""",
            (platform,),
        ))
    return list(conn.execute(
        "SELECT * FROM companies WHERE is_watchlist=1 ORDER BY id"
    ))


def enqueue_scrape_request(
    conn: sqlite3.Connection,
    *,
    trigger: str,
    company_id: int | None = None,
    platform: str | None = None,
    idempotency_key: str | None = None,
    parent_request_id: str | None = None,
    schedule_revision: int | None = None,
    scheduled_boundary_at: str | None = None,
    missed_interval_count: int = 0,
    selected_company_ids: Iterable[int] | None = None,
    clock: Clock | None = None,
) -> EnqueueResult:
    """Materialize one durable logical request and coalesced physical work.

    Explicit companies fail admission when ineligible. Bulk and scheduled
    selections preserve exclusion counts and may succeed as zero-target no-ops.
    """
    if trigger not in {
        "manual_company", "manual_all", "run_now", "scheduled",
        "scheduled_catch_up", "retry",
    }:
        raise ValueError("Unsupported scrape trigger")
    clean_platform = (platform or "").strip().lower() or None
    if clean_platform and clean_platform not in SUPPORTED_PLATFORMS:
        raise ValueError("Platform must be greenhouse or lever")
    clean_key = (idempotency_key or "").strip() or None
    if clean_key and len(clean_key) > 512:
        raise ValueError("Idempotency-Key must be 512 characters or fewer")
    if trigger in {"scheduled", "scheduled_catch_up"}:
        if schedule_revision is None or not scheduled_boundary_at:
            raise ValueError("Scheduled requests require a revision and boundary")
    now = utc_now(clock)
    fingerprint = _request_input_fingerprint(
        trigger=trigger, company_id=company_id, platform=clean_platform,
        parent_request_id=parent_request_id,
        scheduled_boundary_at=scheduled_boundary_at,
    )
    key_hash = _sha(clean_key) if clean_key else None

    with transaction(conn, immediate=True):
        if key_hash:
            prior = conn.execute(
                "SELECT * FROM scrape_requests WHERE idempotency_key_hash=?", (key_hash,)
            ).fetchone()
            if prior:
                if prior["request_fingerprint"] != fingerprint:
                    raise ScrapeQueueConflict(
                        "Idempotency-Key was already used with different input"
                    )
                return EnqueueResult(serialize_request(conn, str(prior["id"])), False)
        if trigger in {"manual_company", "manual_all", "run_now"}:
            prior = conn.execute(
                """SELECT * FROM scrape_requests
                   WHERE request_fingerprint=?
                     AND trigger IN ('manual_company','manual_all','run_now')
                     AND status IN ('queued','running','cancel_requested')
                   ORDER BY requested_at, id LIMIT 1""",
                (fingerprint,),
            ).fetchone()
            if prior:
                return EnqueueResult(serialize_request(conn, str(prior["id"])), False)

        candidates = _candidate_rows(
            conn, company_id=company_id, platform=clean_platform,
            selected_company_ids=selected_company_ids,
        )
        evaluated: list[tuple[sqlite3.Row, dict | None, str]] = []
        exclusions: dict[str, int] = {}
        for company in candidates:
            target, reason = _eligible_target(conn, int(company["id"]))
            if target and clean_platform and target["platform"] != clean_platform:
                target, reason = None, "company_platform_mismatch"
            if target is None:
                exclusions[reason] = exclusions.get(reason, 0) + 1
            evaluated.append((company, target, reason))

        if company_id is not None and evaluated and evaluated[0][1] is None:
            reason = evaluated[0][2]
            raise ScrapeQueueConflict(
                f"Company is not scrape eligible: {reason.replace('_', ' ')}"
            )
        if trigger == "retry" and not any(target for _, target, _ in evaluated):
            raise ScrapeQueueConflict("No failed or partial targets are currently scrape eligible")

        request_id = str(uuid.uuid4())
        selection = {
            "company_id": company_id,
            "platform": clean_platform,
            "candidate_company_ids": [int(row["id"]) for row, _, _ in evaluated],
        }
        initial_status = "queued" if any(target for _, target, _ in evaluated) else "succeeded"
        finished_at = now if initial_status == "succeeded" else None
        reason_code = "zero_eligible_targets" if initial_status == "succeeded" else "queued"
        message = (
            "No eligible targets; request completed without network access."
            if initial_status == "succeeded" else "Scrape request queued."
        )
        conn.execute(
            """INSERT INTO scrape_requests(
                   id, trigger, selection_snapshot, request_fingerprint,
                   idempotency_key_hash, parent_request_id, schedule_revision,
                   scheduled_boundary_at, missed_interval_count, status,
                   requested_count, completed_count, excluded_count, exclusion_counts,
                   reason_code, message, requested_at, finished_at, duration_ms
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                request_id, trigger, _canonical_json(selection), fingerprint, key_hash,
                parent_request_id, schedule_revision, scheduled_boundary_at,
                max(0, int(missed_interval_count)), initial_status, len(evaluated),
                sum(exclusions.values()), sum(exclusions.values()),
                _canonical_json(exclusions), reason_code,
                message, now, finished_at, 0 if finished_at else None,
            ),
        )

        owned_count = 0
        coalesced_count = 0
        for company, target, reason in evaluated:
            company_key = int(company["id"])
            if target is None:
                conn.execute(
                    """INSERT INTO scrape_request_targets(
                           request_id, company_id, company_name, disposition,
                           reason_code, created_at, updated_at
                       ) VALUES (?, ?, ?, 'skipped', ?, ?, ?)""",
                    (request_id, company_key, company["name"], reason, now, now),
                )
                continue
            work = conn.execute(
                """SELECT * FROM scrape_work_items
                   WHERE company_id=? AND platform=? AND source_scope=?
                     AND config_revision=?
                     AND status IN ('queued','retry_wait','running')
                   ORDER BY created_at, id LIMIT 1""",
                (
                    target["company_id"], target["platform"], target["source_scope"],
                    target["config_revision"],
                ),
            ).fetchone()
            if work is None:
                work_id = str(uuid.uuid4())
                disposition = "owned"
                owned_count += 1
                conn.execute(
                    """INSERT INTO scrape_work_items(
                           id, company_id, company_name, platform, source_scope,
                           config_revision, originating_request_id,
                           notification_request_id, priority, status, available_at,
                           reason_code, message, created_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, 'queued',
                                 'Physical scrape work queued.', ?)""",
                    (
                        work_id, target["company_id"], target["company_name"],
                        target["platform"], target["source_scope"],
                        target["config_revision"], request_id, request_id,
                        _priority(trigger), now, now,
                    ),
                )
                _execution_event(
                    conn, work_id, request_id, "queued", reason_code="request_materialized",
                    occurred_at=now,
                )
            else:
                work_id = str(work["id"])
                disposition = "coalesced"
                coalesced_count += 1
                conn.execute(
                    """UPDATE scrape_work_items SET priority=MAX(priority, ?)
                       WHERE id=? AND status IN ('queued','retry_wait')""",
                    (_priority(trigger), work_id),
                )
                _execution_event(
                    conn, work_id, request_id, "coalesced",
                    reason_code="identical_active_scope", occurred_at=now,
                )
            conn.execute(
                """INSERT INTO scrape_request_targets(
                       request_id, company_id, company_name, platform, source_scope,
                       config_revision, work_item_id, disposition, reason_code,
                       created_at, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    request_id, target["company_id"], target["company_name"],
                    target["platform"], target["source_scope"],
                    target["config_revision"], work_id, disposition,
                    "new_work" if disposition == "owned" else "shared_work",
                    now, now,
                ),
            )
        conn.execute(
            "UPDATE scrape_requests SET owned_count=?, coalesced_count=? WHERE id=?",
            (owned_count, coalesced_count, request_id),
        )
        return EnqueueResult(serialize_request(conn, request_id), True)


def _execution_event(
    conn: sqlite3.Connection,
    work_item_id: str,
    request_id: str | None,
    event_kind: str,
    *, lease_generation: int | None = None, attempt_number: int | None = None,
    reason_code: str | None = None, message: str | None = None,
    occurred_at: str | None = None,
) -> None:
    conn.execute(
        """INSERT INTO scrape_execution_events(
               work_item_id, request_id, event_kind, lease_generation,
               attempt_number, reason_code, message, occurred_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            work_item_id, request_id, event_kind, lease_generation,
            attempt_number, reason_code, message, occurred_at or utc_now(),
        ),
    )


def _duration_ms(started_at: str | None, finished_at: str) -> int:
    if not started_at:
        return 0
    return max(0, int((_utc_datetime(finished_at) - _utc_datetime(started_at)).total_seconds() * 1000))


def aggregate_request(
    conn: sqlite3.Connection, request_id: str, *, clock: Clock | None = None
) -> dict:
    """Rebuild request state from durable target/work facts."""
    row = conn.execute("SELECT * FROM scrape_requests WHERE id=?", (request_id,)).fetchone()
    if row is None:
        raise ScrapeRequestNotFound("Scrape request not found")
    targets = conn.execute(
        """SELECT t.*, w.status AS work_status, w.total_found, w.new_added,
                  w.existing_updated, w.duplicates_skipped, w.quarantined,
                  w.error_count, w.seen_count, w.newly_closed, w.reopened
           FROM scrape_request_targets t
           LEFT JOIN scrape_work_items w ON w.id=t.work_item_id
           WHERE t.request_id=? ORDER BY t.id""",
        (request_id,),
    ).fetchall()
    work_rows: dict[str, sqlite3.Row] = {}
    for target in targets:
        if target["work_item_id"] and target["disposition"] in {"owned", "coalesced"}:
            work_rows.setdefault(str(target["work_item_id"]), target)
    statuses = [str(item["work_status"]) for item in work_rows.values()]
    active = any(value in {"queued", "retry_wait", "running"} for value in statuses)
    cancellation = bool(row["cancellation_requested"])
    usable = sum(value in {"succeeded", "partial"} for value in statuses)
    succeeded = statuses.count("succeeded")
    partial = statuses.count("partial")
    failed = statuses.count("failed")
    cancelled = statuses.count("cancelled")
    superseded = statuses.count("superseded")
    skipped = sum(target["disposition"] == "skipped" for target in targets)
    cancelled_links = sum(target["disposition"] == "cancelled" for target in targets)

    if active:
        status = "cancel_requested" if cancellation else (
            "running" if any(value == "running" for value in statuses) else "queued"
        )
        finished_at = None
        reason = "cancel_requested" if cancellation else status
        message = (
            "Cancellation requested; shared work may continue for other requests."
            if cancellation else "Scrape request is running." if status == "running"
            else "Scrape request is queued."
        )
    elif not statuses:
        status = "cancelled" if cancellation and cancelled_links else "succeeded"
        finished_at = row["finished_at"] or utc_now(clock)
        reason = "user_cancelled" if status == "cancelled" else "zero_eligible_targets"
        message = (
            "Request cancelled before work committed." if status == "cancelled"
            else "No eligible targets; request completed without network access."
        )
    elif cancellation and usable == 0:
        status = "cancelled"
        finished_at = row["finished_at"] or utc_now(clock)
        reason = "user_cancelled"
        message = "Request cancelled before any target committed a usable result."
    elif failed or cancelled or superseded or partial:
        status = "partial" if usable else "failed"
        finished_at = row["finished_at"] or utc_now(clock)
        reason = "mixed_target_outcomes" if status == "partial" else "no_usable_results"
        message = (
            "Request completed with mixed target outcomes."
            if status == "partial" else "No target committed a usable result."
        )
    else:
        status = "succeeded"
        finished_at = row["finished_at"] or utc_now(clock)
        reason = "completed"
        message = "All executed targets reconciled successfully."

    totals = {
        name: sum(int(item[name] or 0) for item in work_rows.values())
        for name in (
            "total_found", "new_added", "existing_updated", "duplicates_skipped",
            "quarantined", "error_count", "seen_count", "newly_closed", "reopened",
        )
    }
    completed_count = sum(value in TERMINAL_WORK_STATUSES for value in statuses) + skipped + cancelled_links
    duration = _duration_ms(row["requested_at"], finished_at) if finished_at else None
    conn.execute(
        """UPDATE scrape_requests SET
               status=?, completed_count=?, succeeded_count=?, partial_count=?,
               failed_count=?, cancelled_count=?, superseded_count=?,
               total_found=?, new_added=?, existing_updated=?, duplicates_skipped=?,
               quarantined=?, error_count=?, seen_count=?, newly_closed=?, reopened=?,
               reason_code=?, message=?, started_at=CASE
                   WHEN ? IN ('running','cancel_requested') THEN COALESCE(started_at, ?)
                   ELSE started_at END,
               finished_at=?, duration_ms=?
           WHERE id=?""",
        (
            status, completed_count, succeeded, partial, failed, cancelled,
            superseded, totals["total_found"], totals["new_added"],
            totals["existing_updated"], totals["duplicates_skipped"],
            totals["quarantined"], totals["error_count"], totals["seen_count"],
            totals["newly_closed"], totals["reopened"], reason, message,
            status, utc_now(clock), finished_at, duration, request_id,
        ),
    )
    return serialize_request(conn, request_id)


def _parse_json(value: str, fallback):
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback


def serialize_request(conn: sqlite3.Connection, request_id: str) -> dict:
    row = conn.execute("SELECT * FROM scrape_requests WHERE id=?", (request_id,)).fetchone()
    if row is None:
        raise ScrapeRequestNotFound("Scrape request not found")
    targets = [dict(item) for item in conn.execute(
        """SELECT t.*, w.status AS work_status, w.claim_count AS attempts,
                  w.failure_count, w.reason_code AS work_reason_code,
                  w.message AS work_message, w.final_scrape_log_id
           FROM scrape_request_targets t
           LEFT JOIN scrape_work_items w ON w.id=t.work_item_id
           WHERE t.request_id=? ORDER BY t.id""",
        (request_id,),
    )]
    item = dict(row)
    item["selection_snapshot"] = _parse_json(item["selection_snapshot"], {})
    item["exclusion_counts"] = _parse_json(item["exclusion_counts"], {})
    item["targets"] = targets
    active = item["status"] in ACTIVE_REQUEST_STATUSES
    completed = int(item["completed_count"])
    requested = int(item["requested_count"])
    item["poll_url"] = f"/api/scrape/requests/{request_id}"
    item["scheduled_for"] = item["scheduled_boundary_at"]
    item["progress"] = {
        "requested": requested,
        "completed": completed,
        "active": active,
        "percent": 100 if not active else (int(completed * 100 / requested) if requested else 0),
    }
    item["totals"] = {
        name: int(item[name]) for name in (
            "total_found", "new_added", "existing_updated", "duplicates_skipped",
            "quarantined", "error_count", "seen_count", "newly_closed", "reopened",
        )
    }
    actions: list[str] = []
    if active and not item["cancellation_requested"]:
        actions.append("cancel")
    if item["status"] in {"partial", "failed"}:
        actions.append("retry")
    item["next_actions"] = actions
    return item


def list_requests(
    conn: sqlite3.Connection, *, limit: int = 50, offset: int = 0
) -> list[dict]:
    rows = conn.execute(
        "SELECT id FROM scrape_requests ORDER BY requested_at DESC, id DESC LIMIT ? OFFSET ?",
        (min(200, max(1, limit)), max(0, offset)),
    ).fetchall()
    return [serialize_request(conn, str(row["id"])) for row in rows]


def _target_still_exact(conn: sqlite3.Connection, row: sqlite3.Row) -> tuple[bool, str]:
    target, reason = _eligible_target(conn, int(row["company_id"]))
    if target is None:
        return False, reason
    if (
        target["platform"] != row["platform"]
        or target["source_scope"] != row["source_scope"]
        or int(target["config_revision"]) != int(row["config_revision"])
    ):
        return False, "stale_configuration"
    return True, "eligible"


def claim_work_item(
    conn: sqlite3.Connection,
    *, owner: str,
    lease_seconds: float = 30,
    clock: Clock | None = None,
) -> WorkClaim | None:
    """Claim one exact eligible item, superseding stale candidates in place."""
    while True:
        with transaction(conn, immediate=True):
            now = utc_now(clock)
            row = conn.execute(
                """SELECT * FROM scrape_work_items
                   WHERE status IN ('queued','retry_wait') AND available_at <= ?
                     AND cancellation_requested=0 AND claim_count < max_attempts
                   ORDER BY priority DESC, available_at, created_at, id LIMIT 1""",
                (now,),
            ).fetchone()
            if row is None:
                return None
            exact, reason = _target_still_exact(conn, row)
            if not exact:
                conn.execute(
                    """UPDATE scrape_work_items SET status='superseded', finished_at=?,
                           duration_ms=?, reason_code=?, message=?, lease_owner=NULL,
                           lease_token=NULL, lease_expires_at=NULL WHERE id=?""",
                    (
                        now, _duration_ms(row["created_at"], now), reason,
                        "Captured scrape target is no longer eligible or current.", row["id"],
                    ),
                )
                conn.execute(
                    """UPDATE scrape_request_targets SET disposition='superseded',
                           reason_code=?, updated_at=? WHERE work_item_id=?
                           AND disposition IN ('owned','coalesced')""",
                    (reason, now, row["id"]),
                )
                _execution_event(
                    conn, str(row["id"]), None, "superseded",
                    reason_code=reason, occurred_at=now,
                )
                for request in conn.execute(
                    "SELECT DISTINCT request_id FROM scrape_request_targets WHERE work_item_id=?",
                    (row["id"],),
                ):
                    aggregate_request(conn, str(request["request_id"]), clock=clock)
                continue
            token = str(uuid.uuid4())
            generation = int(row["lease_generation"]) + 1
            updated = conn.execute(
                """UPDATE scrape_work_items SET status='running', claim_count=claim_count+1,
                       lease_owner=?, lease_token=?, lease_generation=?, lease_expires_at=?,
                       started_at=COALESCE(started_at, ?), reason_code='running',
                       message='Fetching an authoritative source snapshot.'
                   WHERE id=? AND status IN ('queued','retry_wait')""",
                (
                    owner, token, generation, _later(lease_seconds, clock), now, row["id"],
                ),
            )
            if updated.rowcount != 1:
                continue
            claimed = conn.execute(
                "SELECT * FROM scrape_work_items WHERE id=?", (row["id"],)
            ).fetchone()
            _execution_event(
                conn, str(row["id"]), str(row["originating_request_id"]), "claimed",
                lease_generation=generation, attempt_number=int(claimed["claim_count"]),
                reason_code="lease_acquired", occurred_at=now,
            )
            for request in conn.execute(
                "SELECT DISTINCT request_id FROM scrape_request_targets WHERE work_item_id=?",
                (row["id"],),
            ):
                aggregate_request(conn, str(request["request_id"]), clock=clock)
            return WorkClaim.from_row(claimed)


def assert_work_item_fence(conn: sqlite3.Connection, claim: WorkClaim) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM scrape_work_items WHERE id=?", (claim.id,)).fetchone()
    if row is None:
        raise WorkItemFencedError("work_item_missing")
    if (
        row["status"] != "running"
        or row["lease_owner"] != claim.lease_owner
        or row["lease_token"] != claim.lease_token
        or int(row["lease_generation"]) != claim.lease_generation
    ):
        raise WorkItemFencedError("stale_work_item_lease")
    if row["cancellation_requested"]:
        raise WorkItemFencedError("work_item_cancelled")
    exact, reason = _target_still_exact(conn, row)
    if not exact:
        raise WorkItemFencedError(reason)
    return row


def heartbeat_work_items(
    conn: sqlite3.Connection, *, owner: str, lease_seconds: float = 30,
    clock: Clock | None = None,
) -> int:
    with transaction(conn, immediate=True):
        cursor = conn.execute(
            """UPDATE scrape_work_items SET lease_expires_at=?
               WHERE status='running' AND lease_owner=?""",
            (_later(lease_seconds, clock), owner),
        )
        return int(cursor.rowcount)


def work_cancellation_requested(conn: sqlite3.Connection, claim: WorkClaim) -> bool:
    row = conn.execute(
        """SELECT status, cancellation_requested, lease_owner, lease_token,
                  lease_generation FROM scrape_work_items WHERE id=?""",
        (claim.id,),
    ).fetchone()
    return bool(
        row is None or row["status"] != "running" or row["cancellation_requested"]
        or row["lease_owner"] != claim.lease_owner
        or row["lease_token"] != claim.lease_token
        or int(row["lease_generation"]) != claim.lease_generation
    )


def finalize_work_item_in_transaction(
    conn: sqlite3.Connection,
    claim: WorkClaim,
    *,
    status: str,
    scrape_log_id: int,
    result: dict,
    reason_code: str | None = None,
    message: str | None = None,
    clock: Clock | None = None,
) -> None:
    if status not in {"succeeded", "partial", "superseded"}:
        raise ValueError("Committed work status must be succeeded, partial, or superseded")
    row = assert_work_item_fence(conn, claim)
    now = utc_now(clock)
    conn.execute(
        """UPDATE scrape_work_items SET status=?, total_found=?, new_added=?,
               existing_updated=?, duplicates_skipped=?, quarantined=?, error_count=?,
               seen_count=?, newly_closed=?, reopened=?, final_scrape_log_id=?,
               reason_code=?, message=?, finished_at=?, duration_ms=?,
               lease_owner=NULL, lease_token=NULL, lease_expires_at=NULL
           WHERE id=? AND status='running' AND lease_owner=? AND lease_token=?
             AND lease_generation=?""",
        (
            status, int(result.get("total_found", 0)), int(result.get("new_added", 0)),
            int(result.get("existing_updated", 0)),
            int(result.get("duplicates_skipped", 0)), int(result.get("quarantined", 0)),
            int(result.get("error_count", 0)), int(result.get("seen_count", 0)),
            int(result.get("newly_closed", 0)), int(result.get("reopened", 0)),
            scrape_log_id, reason_code or status, message or f"Scrape work {status}.",
            now, _duration_ms(row["started_at"], now), claim.id, claim.lease_owner,
            claim.lease_token, claim.lease_generation,
        ),
    )
    _execution_event(
        conn, claim.id, claim.notification_request_id, status,
        lease_generation=claim.lease_generation, attempt_number=claim.attempt_number,
        reason_code=reason_code or status, occurred_at=now,
    )
    for request in conn.execute(
        "SELECT DISTINCT request_id FROM scrape_request_targets WHERE work_item_id=?",
        (claim.id,),
    ):
        aggregate_request(conn, str(request["request_id"]), clock=clock)


def fail_work_item(
    conn: sqlite3.Connection,
    claim: WorkClaim,
    *,
    reason_code: str,
    message: str,
    retryable: bool,
    scrape_log_id: int | None = None,
    clock: Clock | None = None,
) -> str:
    with transaction(conn, immediate=True):
        row = conn.execute(
            "SELECT * FROM scrape_work_items WHERE id=?", (claim.id,)
        ).fetchone()
        if row is None or (
            row["status"] != "running"
            or row["lease_owner"] != claim.lease_owner
            or row["lease_token"] != claim.lease_token
            or int(row["lease_generation"]) != claim.lease_generation
        ):
            raise WorkItemFencedError("stale_work_item_lease")
        forced_status: str | None = None
        if not row["cancellation_requested"] and reason_code not in {"http_404", "http_410"}:
            exact, stale_reason = _target_still_exact(conn, row)
            if not exact:
                forced_status = "superseded"
                retryable = False
                reason_code = stale_reason
                message = "Captured scrape target changed before the result could be applied."
        now = utc_now(clock)
        if forced_status:
            status = forced_status
        elif row["cancellation_requested"]:
            status = (
                "superseded" if row["reason_code"] in {
                    "company_paused", "configuration_changed", "stale_configuration"
                } else "cancelled"
            )
        elif retryable and int(row["claim_count"]) < int(row["max_attempts"]):
            status = "retry_wait"
        else:
            status = "failed"
        finished_at = now if status in TERMINAL_WORK_STATUSES else None
        delay = 60 if int(row["claim_count"]) == 1 else 300
        available = _later(delay, clock) if status == "retry_wait" else row["available_at"]
        conn.execute(
            """UPDATE scrape_work_items SET status=?, failure_count=failure_count+1,
                   available_at=?, final_scrape_log_id=COALESCE(?, final_scrape_log_id),
                   reason_code=?, message=?, finished_at=?, duration_ms=?,
                   lease_owner=NULL, lease_token=NULL, lease_expires_at=NULL
               WHERE id=? AND status='running' AND lease_owner=? AND lease_token=?
                 AND lease_generation=?""",
            (
                status, available, scrape_log_id, reason_code, message, finished_at,
                _duration_ms(row["started_at"], now) if finished_at else None,
                claim.id, claim.lease_owner, claim.lease_token, claim.lease_generation,
            ),
        )
        _execution_event(
            conn, claim.id, claim.notification_request_id,
            "retry_scheduled" if status == "retry_wait" else status,
            lease_generation=claim.lease_generation, attempt_number=claim.attempt_number,
            reason_code=reason_code, message=message, occurred_at=now,
        )
        for request in conn.execute(
            "SELECT DISTINCT request_id FROM scrape_request_targets WHERE work_item_id=?",
            (claim.id,),
        ):
            aggregate_request(conn, str(request["request_id"]), clock=clock)
        return status


def cancel_request(
    conn: sqlite3.Connection, request_id: str, *, clock: Clock | None = None
) -> dict:
    with transaction(conn, immediate=True):
        request = conn.execute(
            "SELECT * FROM scrape_requests WHERE id=?", (request_id,)
        ).fetchone()
        if request is None:
            raise ScrapeRequestNotFound("Scrape request not found")
        if request["status"] in TERMINAL_REQUEST_STATUSES:
            return serialize_request(conn, request_id)
        now = utc_now(clock)
        conn.execute(
            """UPDATE scrape_requests SET cancellation_requested=1,
                   status='cancel_requested', reason_code='cancel_requested',
                   message='Cancellation requested.' WHERE id=?""",
            (request_id,),
        )
        work_ids = [str(row["work_item_id"]) for row in conn.execute(
            """SELECT DISTINCT t.work_item_id FROM scrape_request_targets t
               JOIN scrape_work_items w ON w.id=t.work_item_id
               WHERE t.request_id=? AND t.work_item_id IS NOT NULL
                 AND t.disposition IN ('owned','coalesced')
                 AND w.status IN ('queued','retry_wait','running')""",
            (request_id,),
        )]
        conn.execute(
            """UPDATE scrape_request_targets SET disposition='cancelled',
                   reason_code='request_cancelled', updated_at=?
               WHERE request_id=? AND disposition IN ('owned','coalesced')
                 AND work_item_id IN (
                     SELECT id FROM scrape_work_items
                     WHERE status IN ('queued','retry_wait','running')
                 )""",
            (now, request_id),
        )
        for work_id in work_ids:
            interested = conn.execute(
                """SELECT 1 FROM scrape_request_targets t
                   JOIN scrape_requests r ON r.id=t.request_id
                   WHERE t.work_item_id=? AND t.disposition IN ('owned','coalesced')
                     AND r.status IN ('queued','running','cancel_requested')
                     AND r.cancellation_requested=0 LIMIT 1""",
                (work_id,),
            ).fetchone()
            if interested:
                work = conn.execute(
                    "SELECT notification_request_id FROM scrape_work_items WHERE id=?",
                    (work_id,),
                ).fetchone()
                if work and work["notification_request_id"] == request_id:
                    replacement = conn.execute(
                        """SELECT t.request_id FROM scrape_request_targets t
                           JOIN scrape_requests r ON r.id=t.request_id
                           WHERE t.work_item_id=?
                             AND t.disposition IN ('owned','coalesced')
                             AND r.status IN ('queued','running','cancel_requested')
                             AND r.cancellation_requested=0
                           ORDER BY r.requested_at, r.id LIMIT 1""",
                        (work_id,),
                    ).fetchone()
                    if replacement:
                        conn.execute(
                            "UPDATE scrape_work_items SET notification_request_id=? WHERE id=?",
                            (replacement["request_id"], work_id),
                        )
                continue
            work = conn.execute(
                "SELECT * FROM scrape_work_items WHERE id=?", (work_id,)
            ).fetchone()
            if not work or work["status"] in TERMINAL_WORK_STATUSES:
                continue
            if work["status"] == "running":
                conn.execute(
                    "UPDATE scrape_work_items SET cancellation_requested=1 WHERE id=?",
                    (work_id,),
                )
                kind = "cancellation_requested"
            else:
                conn.execute(
                    """UPDATE scrape_work_items SET status='cancelled',
                           cancellation_requested=1, finished_at=?, duration_ms=?,
                           reason_code='no_active_request_interest',
                           message='Cancelled because no active request still needs this work.'
                       WHERE id=?""",
                    (now, _duration_ms(work["created_at"], now), work_id),
                )
                kind = "cancelled"
            _execution_event(
                conn, work_id, request_id, kind, reason_code="request_cancelled",
                occurred_at=now,
            )
        return aggregate_request(conn, request_id, clock=clock)


def supersede_company_work_in_transaction(
    conn: sqlite3.Connection,
    company_id: int,
    *,
    reason_code: str,
    clock: Clock | None = None,
) -> int:
    """Fence unfinished work after a pause or accepted revision change."""
    now = utc_now(clock)
    rows = conn.execute(
        """SELECT * FROM scrape_work_items WHERE company_id=?
           AND status IN ('queued','retry_wait','running')""",
        (company_id,),
    ).fetchall()
    affected_requests: set[str] = set()
    for row in rows:
        if row["status"] == "running":
            conn.execute(
                """UPDATE scrape_work_items SET cancellation_requested=1,
                       reason_code=?, message=? WHERE id=?""",
                (
                    reason_code,
                    "Captured work was fenced by a company configuration change.",
                    row["id"],
                ),
            )
            kind = "supersession_requested"
        else:
            conn.execute(
                """UPDATE scrape_work_items SET status='superseded',
                       cancellation_requested=1, reason_code=?, message=?,
                       finished_at=?, duration_ms=? WHERE id=?""",
                (
                    reason_code,
                    "Captured work was superseded before execution.", now,
                    _duration_ms(row["created_at"], now), row["id"],
                ),
            )
            conn.execute(
                """UPDATE scrape_request_targets SET disposition='superseded',
                       reason_code=?, updated_at=? WHERE work_item_id=?
                       AND disposition IN ('owned','coalesced')""",
                (reason_code, now, row["id"]),
            )
            kind = "superseded"
        _execution_event(
            conn, str(row["id"]), None, kind,
            reason_code=reason_code, occurred_at=now,
        )
        affected_requests.update(str(item["request_id"]) for item in conn.execute(
            "SELECT request_id FROM scrape_request_targets WHERE work_item_id=?",
            (row["id"],),
        ))
    for request_id in affected_requests:
        aggregate_request(conn, request_id, clock=clock)
    return len(rows)


def retry_request(
    conn: sqlite3.Connection, request_id: str, *, clock: Clock | None = None
) -> EnqueueResult:
    parent = conn.execute("SELECT * FROM scrape_requests WHERE id=?", (request_id,)).fetchone()
    if parent is None:
        raise ScrapeRequestNotFound("Scrape request not found")
    if parent["status"] not in {"partial", "failed"}:
        raise ScrapeQueueConflict("Only failed or partial requests can be retried")
    company_ids = [int(row["company_id"]) for row in conn.execute(
        """SELECT DISTINCT t.company_id FROM scrape_request_targets t
           JOIN scrape_work_items w ON w.id=t.work_item_id
           WHERE t.request_id=? AND w.status IN ('partial','failed')
           ORDER BY t.company_id""",
        (request_id,),
    )]
    if not company_ids:
        raise ScrapeQueueConflict("Request has no retryable failed or partial targets")
    return enqueue_scrape_request(
        conn, trigger="retry", parent_request_id=request_id,
        selected_company_ids=company_ids, clock=clock,
    )


def recover_expired_work(
    conn: sqlite3.Connection, *, clock: Clock | None = None
) -> int:
    with transaction(conn, immediate=True):
        now = utc_now(clock)
        rows = conn.execute(
            """SELECT * FROM scrape_work_items
               WHERE status='running' AND lease_expires_at < ? ORDER BY id""",
            (now,),
        ).fetchall()
        affected_requests: set[str] = set()
        for row in rows:
            if row["cancellation_requested"]:
                status, reason, finished = "cancelled", "expired_cancelled_claim", now
            elif int(row["claim_count"]) < int(row["max_attempts"]):
                status, reason, finished = "retry_wait", "worker_lease_expired", None
            else:
                status, reason, finished = "failed", "worker_lease_expired_attempts_exhausted", now
            conn.execute(
                """UPDATE scrape_work_items SET status=?, available_at=?, finished_at=?,
                       duration_ms=?, reason_code=?, message=?, lease_owner=NULL,
                       lease_token=NULL, lease_expires_at=NULL WHERE id=?""",
                (
                    status, now, finished,
                    _duration_ms(row["started_at"], now) if finished else None,
                    reason, "Recovered work after its worker lease expired.", row["id"],
                ),
            )
            conn.execute(
                """UPDATE scrape_log SET status='failed', reconciliation_status='failed',
                       error_count=MAX(error_count, 1),
                       error_messages='[\"Worker lease expired before finalization\"]',
                       finished_at=?, duration_ms=COALESCE(duration_ms, 0)
                   WHERE scrape_work_item_id=? AND status='running'""",
                (now, row["id"]),
            )
            _execution_event(
                conn, str(row["id"]), None, "recovered", reason_code=reason,
                occurred_at=now,
            )
            affected_requests.update(str(item["request_id"]) for item in conn.execute(
                "SELECT request_id FROM scrape_request_targets WHERE work_item_id=?",
                (row["id"],),
            ))
        for request_id in affected_requests:
            aggregate_request(conn, request_id, clock=clock)
        return len(rows)


def release_owner_claims(
    conn: sqlite3.Connection, *, owner: str, clock: Clock | None = None
) -> int:
    """Gracefully return owned work without consuming a durable attempt."""
    with transaction(conn, immediate=True):
        now = utc_now(clock)
        rows = conn.execute(
            "SELECT * FROM scrape_work_items WHERE status='running' AND lease_owner=?",
            (owner,),
        ).fetchall()
        for row in rows:
            status = "cancelled" if row["cancellation_requested"] else "retry_wait"
            conn.execute(
                """UPDATE scrape_work_items SET status=?, claim_count=MAX(0, claim_count-1),
                       available_at=?, finished_at=?, duration_ms=?, reason_code=?,
                       message=?, lease_owner=NULL, lease_token=NULL, lease_expires_at=NULL
                   WHERE id=? AND status='running' AND lease_owner=?""",
                (
                    status, now, now if status == "cancelled" else None,
                    _duration_ms(row["started_at"], now) if status == "cancelled" else None,
                    "graceful_shutdown", "Worker stopped gracefully; work is reclaimable.",
                    row["id"], owner,
                ),
            )
            _execution_event(
                conn, str(row["id"]), None, "graceful_release",
                reason_code="graceful_shutdown", occurred_at=now,
            )
        for request in conn.execute(
            """SELECT DISTINCT t.request_id FROM scrape_request_targets t
               JOIN scrape_work_items w ON w.id=t.work_item_id
               WHERE w.reason_code='graceful_shutdown'"""
        ):
            aggregate_request(conn, str(request["request_id"]), clock=clock)
        return len(rows)


def queue_summary(conn: sqlite3.Connection, *, clock: Clock | None = None) -> dict:
    counts = {
        str(row["status"]): int(row["count"])
        for row in conn.execute(
            "SELECT status, COUNT(*) AS count FROM scrape_work_items GROUP BY status"
        )
    }
    oldest = conn.execute(
        """SELECT created_at FROM scrape_work_items
           WHERE status IN ('queued','retry_wait') ORDER BY created_at LIMIT 1"""
    ).fetchone()
    age = None
    if oldest:
        age = max(0, int((_utc_datetime(clock() if clock else None) - _utc_datetime(oldest[0])).total_seconds()))
    return {
        "queued": counts.get("queued", 0),
        "running": counts.get("running", 0),
        "retry_wait": counts.get("retry_wait", 0),
        "succeeded": counts.get("succeeded", 0),
        "partial": counts.get("partial", 0),
        "failed": counts.get("failed", 0),
        "cancelled": counts.get("cancelled", 0),
        "superseded": counts.get("superseded", 0),
        "oldest_queue_age_seconds": age,
    }
