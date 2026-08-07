"""Explicit, idempotent post-submit confirmation."""

from __future__ import annotations

import hashlib
import sqlite3
import uuid
from typing import Any

from .contracts import (
    AutofillConflictError,
    AutofillNotFoundError,
    AutofillValidationError,
    row_dict,
    utc_iso,
    validate_uuid,
)
from .documents import get_document_version
from .profile import _transaction, get_profile_revision


_CONFIRMABLE_SESSION_STATES = frozenset({
    "filled", "partial", "manual_fallback", "success_offer", "confirmed",
})


def _idempotency_hash(value: str) -> str:
    cleaned = str(value or "").strip()
    if not 8 <= len(cleaned) <= 200 or any(ord(char) < 32 for char in cleaned):
        raise AutofillValidationError("Idempotency key must be 8 to 200 safe characters")
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()


def get_application_submission(conn: sqlite3.Connection, job_id: int) -> dict[str, Any] | None:
    if not isinstance(job_id, int) or isinstance(job_id, bool) or job_id <= 0:
        raise AutofillValidationError("Job ID must be positive")
    row = conn.execute(
        """SELECT s.*, a.status AS application_status, a.applied_date,
                  j.status AS job_status
           FROM application_submissions s
           JOIN applications a ON a.id=s.application_id
           JOIN jobs j ON j.id=s.job_id
           WHERE s.job_id=?""",
        (job_id,),
    ).fetchone()
    return row_dict(row) if row is not None else None


def _validate_document(conn, version_id: str | None, kind: str) -> str | None:
    if version_id is None:
        return None
    version = get_document_version(conn, version_id)
    if version["kind"] != kind or version["import_state"] != "available":
        raise AutofillConflictError(f"Confirmed {kind.replace('_', ' ')} is unavailable")
    return version["id"]


def confirm_application(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    confirmed: bool,
    idempotency_key: str,
    profile_revision_id: str | None = None,
    resume_document_version_id: str | None = None,
    cover_letter_document_version_id: str | None = None,
    autofill_session_id: str | None = None,
    applied_via: str = "dashboard_manual",
    now: object = None,
) -> dict[str, Any]:
    """Record application history only after the user's affirmative action."""
    if confirmed is not True:
        raise AutofillValidationError(
            "Application confirmation must be explicit",
            reason_code="explicit_confirmation_required",
        )
    if not isinstance(job_id, int) or isinstance(job_id, bool) or job_id <= 0:
        raise AutofillValidationError("Job ID must be positive")
    if applied_via not in {"extension", "dashboard_manual"}:
        raise AutofillValidationError("Application confirmation origin is invalid")
    if applied_via == "dashboard_manual" and autofill_session_id is not None:
        raise AutofillConflictError(
            "Manual confirmation cannot claim reviewed-autofill session provenance",
            reason_code="confirmation_session_mismatch",
        )
    key_hash = _idempotency_hash(idempotency_key)
    if profile_revision_id is None:
        if applied_via == "extension" or autofill_session_id is not None:
            raise AutofillConflictError(
                "Extension confirmation requires an exact reviewed profile",
                reason_code="confirmation_profile_missing",
            )
    else:
        profile_revision_id = validate_uuid(
            profile_revision_id, field="Profile revision ID"
        )
        get_profile_revision(conn, profile_revision_id)
    resume_id = _validate_document(conn, resume_document_version_id, "resume")
    cover_id = _validate_document(conn, cover_letter_document_version_id, "cover_letter")
    session = None
    if autofill_session_id is not None:
        autofill_session_id = validate_uuid(autofill_session_id, field="Autofill session ID")
        session = conn.execute(
            "SELECT * FROM autofill_sessions WHERE id=?", (autofill_session_id,)
        ).fetchone()
        if session is None:
            raise AutofillNotFoundError("Autofill session not found")
        if (
            int(session["job_id"]) != job_id
            or session["profile_revision_id"] != profile_revision_id
            or session["resume_document_version_id"] != resume_id
            or session["cover_letter_document_version_id"] != cover_id
            or session["status"] not in _CONFIRMABLE_SESSION_STATES
        ):
            raise AutofillConflictError(
                "Confirmation does not match the reviewed autofill session",
                reason_code="confirmation_session_mismatch",
            )
    timestamp = utc_iso(now)
    with _transaction(conn):
        existing_key = conn.execute(
            "SELECT job_id FROM application_submissions WHERE idempotency_key_hash=?",
            (key_hash,),
        ).fetchone()
        if existing_key is not None and int(existing_key[0]) != job_id:
            raise AutofillConflictError(
                "Idempotency key was already used for another application",
                reason_code="idempotency_key_conflict",
            )
        existing = get_application_submission(conn, job_id)
        if existing is not None:
            existing["idempotent"] = True
            return existing
        job = conn.execute(
            "SELECT id, status, applied_date FROM jobs WHERE id=?", (job_id,)
        ).fetchone()
        if job is None:
            raise AutofillNotFoundError("Job not found", reason_code="job_not_found")
        from_status = str(job["status"])
        to_status = "applied" if from_status == "new" else from_status
        applied_date = job["applied_date"] or timestamp
        conn.execute(
            """UPDATE jobs SET status=?, applied_date=?, updated_at=? WHERE id=?""",
            (to_status, applied_date, timestamp, job_id),
        )
        application = conn.execute(
            "SELECT id, status FROM applications WHERE job_id=?", (job_id,)
        ).fetchone()
        if application is None:
            cursor = conn.execute(
                """INSERT INTO applications(
                       job_id, status, applied_via, resume_version, cover_letter_version,
                       applied_date, created_at, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    job_id, to_status, applied_via, resume_id, cover_id, applied_date,
                    timestamp, timestamp,
                ),
            )
            application_id = int(cursor.lastrowid)
        else:
            application_id = int(application["id"])
            application_status = str(application["status"])
            if application_status == "applied" and to_status in {"interview", "offer", "rejected"}:
                application_status = to_status
            conn.execute(
                """UPDATE applications SET
                       status=?, applied_via=COALESCE(applied_via, ?),
                       resume_version=COALESCE(resume_version, ?),
                       cover_letter_version=COALESCE(cover_letter_version, ?),
                       updated_at=? WHERE id=?""",
                (
                    application_status, applied_via, resume_id, cover_id, timestamp,
                    application_id,
                ),
            )
        workflow = conn.execute(
            """INSERT INTO job_workflow_events(
                   job_id, event_kind, idempotency_key_hash, from_status, to_status,
                   autofill_session_id, profile_revision_id, occurred_at
               ) VALUES (?, 'application_confirmed', ?, ?, ?, ?, ?, ?)""",
            (
                job_id, key_hash, from_status, to_status, autofill_session_id,
                profile_revision_id, timestamp,
            ),
        )
        submission_id = str(uuid.uuid4())
        conn.execute(
            """INSERT INTO application_submissions(
                   id, job_id, application_id, profile_revision_id,
                   resume_document_version_id, cover_letter_document_version_id,
                   autofill_session_id, idempotency_key_hash, applied_via,
                   confirmed_at, created_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                submission_id, job_id, application_id, profile_revision_id, resume_id,
                cover_id, autofill_session_id, key_hash, applied_via, timestamp, timestamp,
            ),
        )
        if session is not None and session["status"] != "confirmed":
            conn.execute(
                """UPDATE autofill_sessions SET status='confirmed', updated_at=?, finished_at=?
                   WHERE id=?""",
                (timestamp, timestamp, autofill_session_id),
            )
            conn.execute(
                """INSERT INTO autofill_events(
                       session_id, pairing_id, event_kind, ready_count, review_count,
                       missing_count, sensitive_count, unsupported_count, occurred_at
                   ) VALUES (?, ?, 'application_confirmed', ?, ?, ?, ?, ?, ?)""",
                (
                    autofill_session_id, session["pairing_id"], session["ready_count"],
                    session["review_count"], session["missing_count"],
                    session["sensitive_count"], session["unsupported_count"], timestamp,
                ),
            )
        del workflow
    result = get_application_submission(conn, job_id)
    assert result is not None
    result["idempotent"] = False
    return result
