"""Transactional identity-safe ingestion for every source adapter."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, is_dataclass
from typing import Any

from core.db import quarantine_record, transaction, _now
from core.identity import IdentityError, resolve_job_identity, urls_structurally_related


@dataclass(frozen=True)
class IngestOutcome:
    action: str  # inserted, updated, quarantined
    job_id: int | None = None
    quarantine_id: int | None = None
    reason: str | None = None
    reopened: bool = False


def serialize_raw_payload(raw: Any) -> tuple[str, str]:
    if is_dataclass(raw):
        raw = asdict(raw)
    try:
        payload = json.dumps(raw, sort_keys=True, default=str, ensure_ascii=False)
    except (TypeError, ValueError):
        payload = repr(raw)
    bounded = payload[:32768]
    return hashlib.sha256(payload.encode("utf-8")).hexdigest(), bounded


def _quarantine(
    conn,
    *,
    scrape_run_id: int | None,
    company_id: int | None,
    source: str | None,
    source_scope: str | None,
    reason: str,
    raw: Any,
) -> IngestOutcome:
    raw_hash, payload = serialize_raw_payload(raw)
    quarantine_id = quarantine_record(
        conn,
        scrape_run_id=scrape_run_id,
        company_id=company_id,
        source=source,
        source_scope=source_scope,
        reason=reason,
        raw_hash=raw_hash,
        raw_payload=payload,
    )
    return IngestOutcome("quarantined", quarantine_id=quarantine_id, reason=reason)


def ingest_job(
    conn,
    *,
    source: str,
    source_scope: str,
    company_id: int,
    native_job_id: str | int | None,
    title: str,
    job_url: str | None = None,
    description: str | None = None,
    location: str | None = None,
    salary_range: str | None = None,
    posted_date: str | None = None,
    scrape_run_id: int | None = None,
    snapshot_at: str | None = None,
    raw: Any = None,
) -> IngestOutcome:
    """Insert/update one source occurrence without touching user-owned fields."""
    raw_value = raw if raw is not None else {
        "source": source, "source_scope": source_scope,
        "native_job_id": native_job_id, "title": title, "job_url": job_url,
    }
    clean_title = " ".join((title or "").split())
    if not clean_title:
        return _quarantine(
            conn, scrape_run_id=scrape_run_id, company_id=company_id,
            source=source, source_scope=source_scope,
            reason="missing_title", raw=raw_value,
        )
    try:
        identity = resolve_job_identity(
            source=source, source_scope=source_scope,
            native_job_id=native_job_id, job_url=job_url,
        )
    except IdentityError as exc:
        return _quarantine(
            conn, scrape_run_id=scrape_run_id, company_id=company_id,
            source=source, source_scope=source_scope,
            reason=f"missing_or_invalid_identity: {exc}", raw=raw_value,
        )

    if (snapshot_at is None) != (scrape_run_id is None):
        raise ValueError("snapshot_at and scrape_run_id must be supplied together")
    now = _now()
    with transaction(conn, immediate=True):
        existing = conn.execute(
            """SELECT * FROM jobs
               WHERE source = ? AND source_scope = ? AND source_job_id = ?""",
            (identity.source, identity.source_scope, identity.source_job_id),
        ).fetchone()
        if existing:
            conflict_reasons: list[str] = []
            if existing["company_id"] != company_id:
                conflict_reasons.append("company changed")
            if not urls_structurally_related(existing["job_url"], job_url):
                conflict_reasons.append("job URL domain changed")
            if conflict_reasons:
                return _quarantine(
                    conn, scrape_run_id=scrape_run_id, company_id=company_id,
                    source=source, source_scope=source_scope,
                    reason="identity_conflict: " + ", ".join(conflict_reasons),
                    raw=raw_value,
                )

            # Source-owned fields only. Status, application dates, resume,
            # notes, response fields, and relevance are intentionally absent.
            reopened = bool(
                snapshot_at is not None and existing["source_state"] == "closed_at_source"
            )
            if snapshot_at is not None:
                conn.execute(
                    """UPDATE jobs SET
                           title = ?, description = ?, location = ?, salary_range = ?,
                           job_url = ?, posted_date = ?, identity_method = ?, updated_at = ?,
                           last_seen_at = ?, last_seen_scrape_id = ?, source_state = 'open',
                           closed_at_source_at = NULL
                       WHERE id = ?""",
                    (
                        clean_title, description, location, salary_range, job_url,
                        posted_date, identity.identity_method, now, snapshot_at,
                        scrape_run_id, existing["id"],
                    ),
                )
            else:
                conn.execute(
                    """UPDATE jobs SET
                           title = ?, description = ?, location = ?, salary_range = ?,
                           job_url = ?, posted_date = ?, identity_method = ?, updated_at = ?
                       WHERE id = ?""",
                    (
                        clean_title, description, location, salary_range, job_url,
                        posted_date, identity.identity_method, now, existing["id"],
                    ),
                )
            if reopened:
                from core.lifecycle import record_source_transition
                record_source_transition(
                    conn, job_id=int(existing["id"]), scrape_run_id=scrape_run_id,
                    from_state="closed_at_source", to_state="open",
                    occurred_at=snapshot_at,
                )
            return IngestOutcome(
                "updated", job_id=int(existing["id"]), reopened=reopened
            )

        cursor = conn.execute(
            """INSERT INTO jobs (
                   source, source_scope, source_job_id, identity_method, title,
                   company_id, description, location, salary_range, job_url,
                   status, posted_date, discovered_date, created_at, updated_at,
                   last_seen_at, last_seen_scrape_id
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?, ?, ?, ?, ?)""",
            (
                identity.source, identity.source_scope, identity.source_job_id,
                identity.identity_method, clean_title, company_id, description,
                location, salary_range, job_url, posted_date, now, now, now,
                snapshot_at, scrape_run_id,
            ),
        )
        return IngestOutcome("inserted", job_id=int(cursor.lastrowid))
