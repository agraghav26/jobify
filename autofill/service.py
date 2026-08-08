"""Durable reviewed-autofill preview and capability service."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import uuid
from datetime import timedelta
from typing import Any, Mapping, Sequence

from .contracts import (
    AutofillAuthenticationError,
    AutofillConflictError,
    AutofillNotFoundError,
    AutofillStaleError,
    AutofillValidationError,
    canonical_hash,
    parse_application_target,
    parse_utc,
    row_dict,
    utc_iso,
    utc_now,
    validate_uuid,
)
from .documents import get_document_version, read_document_version
from .mapping import MAPPING_CONTRACT_VERSION, build_preview, validate_inventory
from .pairing import authenticate_pairing
from .profile import (
    _transaction,
    get_job_application_selection,
    get_profile_revision,
)


_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,99}$")
_ADAPTER_RE = re.compile(r"^(greenhouse|lever)_v([1-9][0-9]{0,2})$")
_ACTION_OUTCOMES = frozenset({"filled", "partial", "stale", "manual_fallback", "success_offer"})
_TERMINAL_SESSION_STATES = frozenset({"filled", "partial", "stale", "manual_fallback", "confirmed", "expired"})


def _instant(now: object = None):
    return utc_now() if now is None else parse_utc(utc_iso(now))


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _idempotency_hash(value: str) -> str:
    cleaned = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._:-]{8,128}", cleaned):
        raise AutofillValidationError("Idempotency key is invalid")
    return _token_hash(cleaned)


def _adapter_name(adapter: object, source: str) -> str:
    if isinstance(adapter, str):
        value = adapter.strip().lower()
    elif isinstance(adapter, Mapping):
        platform = str(adapter.get("platform") or adapter.get("source") or "").strip().lower()
        version = adapter.get("version")
        if isinstance(version, int):
            value = f"{platform}_v{version}"
        else:
            raw_version = str(version or "").strip().lower().removeprefix("v")
            value = f"{platform}_v{raw_version}"
    else:
        raise AutofillValidationError("Adapter contract is invalid")
    match = _ADAPTER_RE.fullmatch(value)
    if not match or match.group(1) != source:
        raise AutofillValidationError(
            "Adapter does not match the application target", reason_code="adapter_mismatch"
        )
    return value


def _target_from_payload(payload: object):
    if not isinstance(payload, Mapping):
        raise AutofillValidationError("Application target must be an object")
    if set(payload) - {"platform", "source", "source_scope", "source_job_id", "canonical_url"}:
        raise AutofillValidationError("Application target contains unsupported properties")
    target = parse_application_target(str(payload.get("canonical_url") or ""))
    claimed_source = str(payload.get("platform") or payload.get("source") or "").strip().lower()
    claimed = (
        claimed_source,
        str(payload.get("source_scope") or "").strip().lower(),
        str(payload.get("source_job_id") or "").strip(),
    )
    actual = (target.source, target.source_scope, target.source_job_id)
    if claimed != actual:
        raise AutofillConflictError(
            "Claimed target does not match its URL", reason_code="target_contract_mismatch"
        )
    return target


def compute_form_fingerprint(*, target: object, adapter: object, inventory: object) -> str:
    parsed = _target_from_payload(target)
    adapter_name = _adapter_name(adapter, parsed.source)
    validated = validate_inventory(inventory)
    fields = validated["fields"]
    structural = validated["structural_controls"]
    return canonical_hash({
        "adapter": adapter_name,
        "target": {
            "platform": parsed.source,
            "sourceScope": parsed.source_scope,
            "sourceJobId": parsed.source_job_id,
            "canonicalUrl": parsed.canonical_url,
        },
        "fields": [
            {
                "fieldId": field["field_id"],
                "semanticKey": field["semantic_key"],
                "controlType": field["control_type"],
                "required": field["required"],
                "disabled": field["disabled"],
                "readonly": field["readonly"],
                "nonblank": field["nonblank"],
                "valueDigest": field["value_digest"],
                "optionDigest": field["option_digest"],
                "groupKind": field["group_kind"],
                "groupIndex": field["group_index"],
            }
            for field in fields
        ],
        "structuralControls": [
            {
                "action": item["action"],
                "controlId": item["control_id"],
                "label": item["label"],
            }
            for item in structural
        ],
    })


def _resolve_job(conn: sqlite3.Connection, target, explicit_job_id: int | None) -> dict[str, Any]:
    params: tuple[Any, ...]
    if explicit_job_id is not None:
        if not isinstance(explicit_job_id, int) or isinstance(explicit_job_id, bool) or explicit_job_id <= 0:
            raise AutofillValidationError("Job ID must be positive")
        sql = """SELECT j.*, COALESCE(c.name, '') AS company_name
                 FROM jobs j LEFT JOIN companies c ON c.id=j.company_id
                 WHERE j.id=? AND j.source=? AND j.source_scope=? AND j.source_job_id=?"""
        params = (explicit_job_id, target.source, target.source_scope, target.source_job_id)
    else:
        sql = """SELECT j.*, COALESCE(c.name, '') AS company_name
                 FROM jobs j LEFT JOIN companies c ON c.id=j.company_id
                 WHERE j.source=? AND j.source_scope=? AND j.source_job_id=?"""
        params = (target.source, target.source_scope, target.source_job_id)
    row = conn.execute(sql, params).fetchone()
    if row is None:
        raise AutofillNotFoundError(
            "No retained job matches the application target", reason_code="job_target_not_found"
        )
    return row_dict(row) or {}


def _selection_snapshot(conn: sqlite3.Connection, job_id: int) -> dict[str, Any]:
    selection = get_job_application_selection(conn, job_id)
    revision_id = selection.get("profile_revision_id")
    if not revision_id:
        raise AutofillConflictError(
            "Approve an application profile before creating a preview",
            reason_code="application_profile_missing",
        )
    revision = get_profile_revision(conn, revision_id, include_sensitive=True)
    snapshot: dict[str, Any] = {
        "profile": revision,
        "application_country": selection.get("application_country"),
        "resume_document_version_id": selection.get("resume_document_version_id"),
        "cover_letter_document_version_id": selection.get("cover_letter_document_version_id"),
    }
    for kind, key in (
        ("resume", "resume_document_version_id"),
        ("cover_letter", "cover_letter_document_version_id"),
    ):
        version_id = snapshot[key]
        if version_id:
            document = get_document_version(conn, version_id)
            if document["kind"] != kind or document["import_state"] != "available" or document["archived_at"]:
                raise AutofillConflictError(
                    f"Selected {kind.replace('_', ' ')} is unavailable",
                    reason_code="selected_document_unavailable",
                )
            snapshot[f"{kind}_document"] = document
    return snapshot


def _selection_matches(conn: sqlite3.Connection, session: Mapping[str, Any]) -> bool:
    try:
        selection = _selection_snapshot(conn, int(session["job_id"]))
    except (AutofillConflictError, AutofillNotFoundError):
        return False
    return (
        selection["profile"]["id"] == session["profile_revision_id"]
        and selection.get("application_country") == session.get("application_country")
        and selection.get("resume_document_version_id") == session["resume_document_version_id"]
        and selection.get("cover_letter_document_version_id") == session["cover_letter_document_version_id"]
    )


def _event(
    conn: sqlite3.Connection,
    session: Mapping[str, Any],
    event_kind: str,
    timestamp: str,
    *,
    reason_code: str | None = None,
    validation_count: int = 0,
    restored_count: int = 0,
    failed_count: int = 0,
) -> None:
    conn.execute(
        """INSERT INTO autofill_events(
               session_id, pairing_id, event_kind, reason_code,
               ready_count, review_count, missing_count, sensitive_count,
               unsupported_count, validation_count, restored_count, failed_count,
               occurred_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            session["id"], session["pairing_id"], event_kind, reason_code,
            session["ready_count"], session["review_count"], session["missing_count"],
            session["sensitive_count"], session["unsupported_count"], validation_count,
            restored_count, failed_count, timestamp,
        ),
    )


def _safe_session(row) -> dict[str, Any]:
    session = row_dict(row) or {}
    session["requires_repreview"] = bool(session.get("requires_repreview", 0))
    for key in (
        "eligible_action_ids_json", "sensitive_action_ids_json", "default_action_ids_json",
        "selected_action_ids_json", "document_action_ids_json",
    ):
        session[key.removesuffix("_json")] = json.loads(session.pop(key, "[]"))
    session.pop("fill_capability_hash", None)
    for key in (
        "preview_idempotency_hash", "preview_payload_hash",
        "approval_idempotency_hash", "approval_payload_hash",
        "result_idempotency_hash", "result_payload_hash",
        "undo_idempotency_hash", "undo_payload_hash",
    ):
        session.pop(key, None)
    return session


def get_autofill_session(conn: sqlite3.Connection, session_id: str) -> dict[str, Any]:
    session_id = validate_uuid(session_id, field="Autofill session ID")
    row = conn.execute("SELECT * FROM autofill_sessions WHERE id=?", (session_id,)).fetchone()
    if row is None:
        raise AutofillNotFoundError("Autofill session not found")
    return _safe_session(row)


def list_autofill_sessions(
    conn: sqlite3.Connection,
    *,
    job_id: int | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    bounded = min(200, max(1, int(limit)))
    if job_id is None:
        rows = conn.execute(
            "SELECT * FROM autofill_sessions ORDER BY created_at DESC, id DESC LIMIT ?",
            (bounded,),
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT * FROM autofill_sessions WHERE job_id=?
               ORDER BY created_at DESC, id DESC LIMIT ?""",
            (job_id, bounded),
        ).fetchall()
    return [_safe_session(row) for row in rows]


def _preview_wire_response(
    session: Mapping[str, Any],
    *,
    job: Mapping[str, Any],
    profile_revision_id: str,
    preview: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "preview_id": session["id"],
        "expires_at": session["expires_at"],
        "form_fingerprint": session["form_fingerprint"],
        "plan_fingerprint": session["plan_fingerprint"],
        "profile_revision_id": profile_revision_id,
        "application_country": session.get("application_country"),
        "mapping_contract_version": session.get("mapping_contract_version"),
        "job": {
            "id": int(job["id"]), "title": str(job["title"])[:500],
            "company": job["company_name"] or "Unknown company",
            "source_state": job.get("source_state", "open"),
        },
        "actions": preview["actions"],
        "unresolved": preview["unresolved"],
    }


def create_autofill_preview(
    conn: sqlite3.Connection,
    *,
    bearer_token: str,
    extension_origin: str,
    target: object,
    adapter: object,
    form_fingerprint: str,
    captured_at: object,
    inventory: object,
    idempotency_key: str,
    job_id: int | None = None,
    now: object = None,
) -> dict[str, Any]:
    pairing = authenticate_pairing(
        conn, token=bearer_token, extension_origin=extension_origin, now=now
    )
    parsed_target = _target_from_payload(target)
    adapter_name = _adapter_name(adapter, parsed_target.source)
    if not isinstance(form_fingerprint, str) or not _HASH_RE.fullmatch(form_fingerprint):
        raise AutofillValidationError("Form fingerprint is invalid")
    computed = compute_form_fingerprint(target=target, adapter=adapter, inventory=inventory)
    if not hmac.compare_digest(form_fingerprint, computed):
        raise AutofillStaleError(
            "Form fingerprint does not match its inventory", reason_code="form_fingerprint_mismatch"
        )
    instant = _instant(now)
    captured = parse_utc(utc_iso(captured_at))
    if captured < instant - timedelta(minutes=5) or captured > instant + timedelta(minutes=2):
        raise AutofillStaleError("Form inventory capture is stale", reason_code="inventory_capture_stale")
    job = _resolve_job(conn, parsed_target, job_id)
    idempotency_hash = _idempotency_hash(idempotency_key)
    request_payload_hash = canonical_hash({
        "target": dict(target), "adapter": adapter_name,
        "form_fingerprint": form_fingerprint, "captured_at": utc_iso(captured),
    })
    selection = _selection_snapshot(conn, int(job["id"]))
    profile = selection["profile"]
    selected_document_ids = {
        "resume": selection.get("resume_document_version_id"),
        "cover_letter": selection.get("cover_letter_document_version_id"),
    }
    selected_documents = {
        kind: selection.get(f"{kind}_document")
        for kind in ("resume", "cover_letter")
    }
    preview = build_preview(
        facts=profile["facts"],
        sensitive_facts=profile.get("sensitive_facts", {}),
        inventory=inventory,
        source=parsed_target.source,
        source_scope=parsed_target.source_scope,
        application_country=selection.get("application_country"),
        selected_documents=selected_documents,
    )
    document_hashes = sorted([
        action["sha256"] for action in preview["actions"]
        if action["kind"] == "upload_document"
    ])
    plan_fingerprint = canonical_hash({
        "formFingerprint": form_fingerprint,
        "profileRevisionId": profile["id"],
        "applicationCountry": selection.get("application_country"),
        "mappingContractVersion": preview["mapping_contract_version"],
        "documentHashes": document_hashes,
        "actionIds": [action["action_id"] for action in preview["actions"]],
    })
    eligible = [
        action["action_id"] for action in preview["actions"]
    ]
    sensitive = [
        action["action_id"] for action in preview["actions"]
        if action["classification"] == "sensitive"
    ]
    defaults = [
        action["action_id"] for action in preview["actions"]
        if action["classification"] == "ready"
    ]
    document_action_ids = {
        action["document_kind"]: action["action_id"]
        for action in preview["actions"] if action["kind"] == "upload_document"
    }
    session_id = str(uuid.uuid4())
    timestamp = utc_iso(instant)
    expires = utc_iso(instant + timedelta(minutes=30))
    counts = preview["counts"]
    existing_row = conn.execute(
        """SELECT * FROM autofill_sessions
           WHERE pairing_id=? AND preview_idempotency_hash=?""",
        (pairing["id"], idempotency_hash),
    ).fetchone()
    if existing_row is not None:
        existing = row_dict(existing_row) or {}
        if existing["preview_payload_hash"] != request_payload_hash:
            raise AutofillConflictError(
                "Preview idempotency key was reused with different input",
                reason_code="idempotency_key_conflict",
            )
        if (
            existing["form_fingerprint"] != form_fingerprint
            or existing["plan_fingerprint"] != plan_fingerprint
            or existing["profile_revision_id"] != profile["id"]
            or not _selection_matches(conn, existing)
        ):
            raise AutofillStaleError("Idempotent preview is stale")
        return _preview_wire_response(
            existing, job=job, profile_revision_id=profile["id"], preview=preview
        )
    materialized: dict[str, Any] | None = None
    with _transaction(conn):
        concurrent_row = conn.execute(
            """SELECT * FROM autofill_sessions
               WHERE pairing_id=? AND preview_idempotency_hash=?""",
            (pairing["id"], idempotency_hash),
        ).fetchone()
        if concurrent_row is not None:
            materialized = row_dict(concurrent_row) or {}
        else:
            conn.execute(
            """INSERT INTO autofill_sessions(
                   id, pairing_id, job_id, source, source_scope, source_job_id,
                   application_origin, application_path, adapter_version,
                   profile_revision_id, resume_document_version_id,
                   cover_letter_document_version_id, application_country,
                   mapping_contract_version,
                   form_fingerprint, plan_fingerprint,
                   preview_idempotency_hash, preview_payload_hash,
                   status, ready_count, review_count, missing_count, sensitive_count,
                   unsupported_count, eligible_action_ids_json, sensitive_action_ids_json,
                   default_action_ids_json, document_action_ids_json,
                   expires_at, created_at, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'preview_ready',
                         ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                session_id, pairing["id"], job["id"], parsed_target.source,
                parsed_target.source_scope, parsed_target.source_job_id,
                parsed_target.origin, parsed_target.path, adapter_name, profile["id"],
                selected_document_ids["resume"], selected_document_ids["cover_letter"],
                selection.get("application_country"),
                preview["mapping_contract_version"],
                form_fingerprint, plan_fingerprint, idempotency_hash,
                request_payload_hash, counts["ready"], counts["review"],
                counts["missing"], counts["sensitive"], counts["unsupported"],
                json.dumps(eligible), json.dumps(sensitive), json.dumps(defaults),
                json.dumps(document_action_ids, sort_keys=True),
                expires, timestamp, timestamp,
                ),
            )
            materialized = row_dict(conn.execute(
                "SELECT * FROM autofill_sessions WHERE id=?", (session_id,)
            ).fetchone()) or {}
            _event(conn, materialized, "preview_created", timestamp)
    assert materialized is not None
    if materialized["preview_payload_hash"] != request_payload_hash:
        raise AutofillConflictError(
            "Preview idempotency key was reused with different input",
            reason_code="idempotency_key_conflict",
        )
    if (
        materialized["form_fingerprint"] != form_fingerprint
        or materialized["plan_fingerprint"] != plan_fingerprint
        or materialized["profile_revision_id"] != profile["id"]
        or not _selection_matches(conn, materialized)
    ):
        raise AutofillStaleError("Idempotent preview is stale")
    return _preview_wire_response(
        materialized, job=job, profile_revision_id=profile["id"], preview=preview
    )


def _owned_session(conn, session_id: str, pairing_id: str) -> dict[str, Any]:
    session_id = validate_uuid(session_id, field="Autofill session ID")
    row = conn.execute(
        "SELECT * FROM autofill_sessions WHERE id=? AND pairing_id=?",
        (session_id, pairing_id),
    ).fetchone()
    if row is None:
        raise AutofillNotFoundError("Autofill session not found")
    return row_dict(row) or {}


def approve_autofill_preview(
    conn: sqlite3.Connection,
    *,
    bearer_token: str,
    extension_origin: str,
    session_id: str,
    plan_fingerprint: str,
    form_fingerprint: str,
    approved_action_ids: Sequence[str] | None = None,
    sensitive_action_ids: Sequence[str] | None = None,
    idempotency_key: str,
    now: object = None,
) -> dict[str, Any]:
    pairing = authenticate_pairing(
        conn, token=bearer_token, extension_origin=extension_origin, now=now
    )
    session = _owned_session(conn, session_id, pairing["id"])
    if session.get("mapping_contract_version") != MAPPING_CONTRACT_VERSION:
        raise AutofillStaleError(
            "Preview mapping contract changed; create a new preview",
            reason_code="mapping_contract_changed",
        )
    instant = _instant(now)
    if parse_utc(session["expires_at"]) < instant:
        with _transaction(conn):
            conn.execute(
                """UPDATE autofill_sessions SET status='expired', reason_code='preview_expired',
                       updated_at=?, finished_at=? WHERE id=? AND status='preview_ready'""",
                (utc_iso(instant), utc_iso(instant), session["id"]),
            )
        raise AutofillStaleError("Preview expired", reason_code="preview_expired")
    if (
        not hmac.compare_digest(str(plan_fingerprint), session["plan_fingerprint"])
        or not hmac.compare_digest(str(form_fingerprint), session["form_fingerprint"])
        or not _selection_matches(conn, session)
    ):
        raise AutofillStaleError("Profile, documents, or form changed after preview")
    eligible = set(json.loads(session["eligible_action_ids_json"]))
    defaults = list(json.loads(session["default_action_ids_json"]))
    selected = list(defaults if approved_action_ids is None else approved_action_ids)
    if len(selected) != len(set(selected)) or any(
        not isinstance(item, str) or not _HASH_RE.fullmatch(item) or item not in eligible
        for item in selected
    ):
        raise AutofillValidationError("Selected actions are not part of this preview")
    sensitive = set(json.loads(session["sensitive_action_ids_json"]))
    confirmed_sensitive = set(sensitive_action_ids or [])
    required_sensitive = set(selected) & sensitive
    if confirmed_sensitive != required_sensitive:
        raise AutofillValidationError(
            "Every selected sensitive answer requires explicit confirmation",
            reason_code="sensitive_confirmation_required",
        )
    idempotency_hash = _idempotency_hash(idempotency_key)
    approval_payload_hash = canonical_hash({
        "form_fingerprint": form_fingerprint,
        "plan_fingerprint": plan_fingerprint,
        "approved_action_ids": selected,
        "sensitive_action_ids": sorted(confirmed_sensitive),
    })
    if session["status"] != "preview_ready":
        if (
            session["status"] == "approved"
            and session["approval_idempotency_hash"] == idempotency_hash
            and session["approval_payload_hash"] == approval_payload_hash
            and session["capability_consumed_at"] is None
        ):
            capability = secrets.token_urlsafe(32)
            capability_expires = instant + timedelta(seconds=60)
            with _transaction(conn):
                rotated = conn.execute(
                    """UPDATE autofill_sessions
                       SET fill_capability_hash=?, capability_expires_at=?, updated_at=?
                       WHERE id=? AND status='approved' AND capability_consumed_at IS NULL""",
                    (
                        _token_hash(capability), utc_iso(capability_expires), utc_iso(instant),
                        session["id"],
                    ),
                )
                if rotated.rowcount != 1:
                    raise AutofillConflictError(
                        "Approval capability changed while it was being replayed"
                    )
            return {
                "preview_id": session["id"], "approval_id": session["approval_id"],
                "capability": capability, "expires_at": utc_iso(capability_expires),
                "form_fingerprint": session["form_fingerprint"],
                "plan_fingerprint": session["plan_fingerprint"],
                "approved_action_ids": selected,
            }
        if session["approval_idempotency_hash"] == idempotency_hash:
            raise AutofillConflictError("Approval replay can no longer rotate its capability")
        raise AutofillStaleError("Preview is no longer approvable")
    capability = secrets.token_urlsafe(32)
    capability_expires = instant + timedelta(seconds=60)
    approval_id = str(uuid.uuid4())
    timestamp = utc_iso(instant)
    approval_materialized = False
    with _transaction(conn):
        updated = conn.execute(
            """UPDATE autofill_sessions SET
                   status='approved', selected_action_ids_json=?, approval_id=?, approved_at=?,
                   approval_idempotency_hash=?, approval_payload_hash=?,
                   fill_capability_hash=?, capability_expires_at=?, updated_at=?
               WHERE id=? AND status='preview_ready'""",
            (
                json.dumps(selected), approval_id, timestamp, idempotency_hash,
                approval_payload_hash, _token_hash(capability),
                utc_iso(capability_expires), timestamp, session["id"],
            ),
        )
        if updated.rowcount != 1:
            latest = row_dict(conn.execute(
                "SELECT * FROM autofill_sessions WHERE id=?", (session["id"],)
            ).fetchone()) or {}
            if (
                latest.get("status") == "approved"
                and latest.get("approval_idempotency_hash") == idempotency_hash
                and latest.get("approval_payload_hash") == approval_payload_hash
                and latest.get("capability_consumed_at") is None
            ):
                approval_id = latest["approval_id"]
                conn.execute(
                    """UPDATE autofill_sessions
                       SET fill_capability_hash=?, capability_expires_at=?, updated_at=?
                       WHERE id=? AND status='approved' AND capability_consumed_at IS NULL""",
                    (
                        _token_hash(capability), utc_iso(capability_expires), timestamp,
                        session["id"],
                    ),
                )
            else:
                raise AutofillConflictError("Preview state changed during approval")
        else:
            approval_materialized = True
        updated_session = row_dict(conn.execute(
            "SELECT * FROM autofill_sessions WHERE id=?", (session["id"],)
        ).fetchone()) or {}
        if approval_materialized:
            _event(conn, updated_session, "preview_approved", timestamp)
    return {
        "preview_id": session["id"],
        "approval_id": approval_id,
        "capability": capability,
        "expires_at": utc_iso(capability_expires),
        "form_fingerprint": session["form_fingerprint"],
        "plan_fingerprint": session["plan_fingerprint"],
        "approved_action_ids": selected,
    }


def _authorize_capability(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    pairing_id: str,
    approval_id: str | None,
    capability: str,
    now: object = None,
    allow_consumed: bool = False,
) -> dict[str, Any]:
    session = _owned_session(conn, session_id, pairing_id)
    instant = _instant(now)
    valid = (
        session["status"] in {"approved", "filling"}
        and session.get("mapping_contract_version") == MAPPING_CONTRACT_VERSION
        and (
            approval_id is None
            or session["approval_id"] == validate_uuid(approval_id, field="Approval ID")
        )
        and session["fill_capability_hash"] is not None
        and isinstance(capability, str)
        and hmac.compare_digest(session["fill_capability_hash"], _token_hash(capability))
        and parse_utc(session["capability_expires_at"]) >= instant
        and (allow_consumed or session["capability_consumed_at"] is None)
        and _selection_matches(conn, session)
    )
    pairing = conn.execute(
        "SELECT revoked_at FROM extension_pairings WHERE id=?", (pairing_id,)
    ).fetchone()
    if pairing is None or pairing[0] is not None:
        valid = False
    if not valid:
        raise AutofillStaleError(
            "Fill capability is invalid, expired, revoked, consumed, or stale",
            reason_code="fill_capability_invalid",
        )
    return session


def read_preview_document(
    conn: sqlite3.Connection,
    *,
    storage_dir,
    session_id: str,
    kind: str,
    capability: str,
    bearer_token: str,
    extension_origin: str,
    now: object = None,
) -> tuple[dict[str, Any], bytes]:
    if kind not in {"resume", "cover_letter"}:
        raise AutofillValidationError("Document kind is invalid")
    pairing_id = authenticate_pairing(
        conn, token=bearer_token, extension_origin=extension_origin, now=now
    )["id"]
    session = _authorize_capability(
        conn, session_id=session_id, pairing_id=pairing_id, approval_id=None,
        capability=capability, now=now,
    )
    column = f"{kind}_document_version_id"
    version_id = session[column]
    if not version_id:
        raise AutofillNotFoundError(f"No {kind.replace('_', ' ')} was selected")
    document_action_id = json.loads(session["document_action_ids_json"]).get(kind)
    selected_action_ids = set(json.loads(session["selected_action_ids_json"]))
    if document_action_id is None or document_action_id not in selected_action_ids:
        raise AutofillAuthenticationError(
            "Document upload was not approved for this preview",
            reason_code="document_action_not_approved",
        )
    timestamp = utc_iso(now)
    if session["status"] == "approved":
        with _transaction(conn):
            changed = conn.execute(
                """UPDATE autofill_sessions SET status='filling', updated_at=?
                   WHERE id=? AND status='approved'""",
                (timestamp, session["id"]),
            )
            if changed.rowcount:
                session["status"] = "filling"
                _event(conn, session, "fill_started", timestamp)
    return read_document_version(conn, storage_dir=storage_dir, version_id=version_id)


def record_autofill_result(
    conn: sqlite3.Connection,
    *,
    bearer_token: str,
    extension_origin: str,
    session_id: str,
    approval_id: str,
    capability: str,
    plan_fingerprint: str,
    status: str,
    applied_action_ids: Sequence[str],
    failed_action_id: str | None = None,
    reason_code: str | None = None,
    requires_repreview: bool = False,
    validation_count: int = 0,
    idempotency_key: str,
    now: object = None,
) -> dict[str, Any]:
    pairing = authenticate_pairing(
        conn, token=bearer_token, extension_origin=extension_origin, now=now
    )
    normalized_outcome = str(status or "").strip().lower()
    if normalized_outcome not in _ACTION_OUTCOMES:
        raise AutofillValidationError("Autofill result outcome is invalid")
    if failed_action_id is not None and (
        not isinstance(failed_action_id, str) or not _HASH_RE.fullmatch(failed_action_id)
    ):
        raise AutofillValidationError("Failed action ID is invalid")
    if reason_code is not None and (
        not isinstance(reason_code, str) or not _REASON_RE.fullmatch(reason_code)
    ):
        raise AutofillValidationError("Autofill reason code is invalid")
    if not isinstance(validation_count, int) or isinstance(validation_count, bool) or not 0 <= validation_count <= 500:
        raise AutofillValidationError("Validation count is invalid")
    if not isinstance(requires_repreview, bool):
        raise AutofillValidationError("Re-preview flag is invalid")
    idempotency_hash = _idempotency_hash(idempotency_key)
    result_payload_hash = canonical_hash({
        "approval_id": approval_id, "plan_fingerprint": plan_fingerprint,
        "status": normalized_outcome, "applied_action_ids": list(applied_action_ids),
        "failed_action_id": failed_action_id, "reason_code": reason_code,
        "requires_repreview": requires_repreview, "validation_count": validation_count,
    })
    existing = _owned_session(conn, session_id, pairing["id"])
    if existing["result_idempotency_hash"] is not None:
        if (
            existing["result_idempotency_hash"] == idempotency_hash
            and existing["result_payload_hash"] == result_payload_hash
        ):
            return get_autofill_session(conn, existing["id"])
        raise AutofillConflictError(
            "Result idempotency key was reused with different input",
            reason_code="idempotency_key_conflict",
        )
    session = _authorize_capability(
        conn, session_id=session_id, pairing_id=pairing["id"], approval_id=approval_id,
        capability=capability, now=now,
    )
    if not hmac.compare_digest(str(plan_fingerprint), session["plan_fingerprint"]):
        raise AutofillStaleError("Autofill result plan changed")
    selected = set(json.loads(session["selected_action_ids_json"]))
    applied = list(applied_action_ids)
    if len(applied) != len(set(applied)) or any(
        not isinstance(item, str) or not _HASH_RE.fullmatch(item) or item not in selected
        for item in applied
    ):
        raise AutofillValidationError("Applied action IDs do not match the approval")
    if failed_action_id is not None and failed_action_id not in selected:
        raise AutofillValidationError("Failed action ID does not match the approval")
    if normalized_outcome == "filled" and set(applied) != selected:
        raise AutofillValidationError("A filled result must include every approved action")
    if normalized_outcome == "filled" and requires_repreview:
        raise AutofillValidationError("A filled result cannot require a new preview")
    if normalized_outcome == "stale" and applied:
        raise AutofillValidationError("A stale result cannot report applied actions")
    status = normalized_outcome
    reason = reason_code or ("repreview_required" if requires_repreview else None)
    event_kind = {
        "filled": "fill_completed",
        "partial": "fill_partial",
        "stale": "stale",
        "manual_fallback": "manual_fallback",
        "success_offer": "success_offered",
    }[status]
    timestamp = utc_iso(now)
    finished_at = timestamp if status in _TERMINAL_SESSION_STATES else None
    with _transaction(conn):
        updated = conn.execute(
            """UPDATE autofill_sessions SET status=?, capability_consumed_at=?,
                   reason_code=?, requires_repreview=?,
                   result_idempotency_hash=?, result_payload_hash=?,
                   updated_at=?, finished_at=?
               WHERE id=? AND status IN ('approved','filling')
                 AND capability_consumed_at IS NULL""",
            (
                status, timestamp, reason, int(requires_repreview),
                idempotency_hash, result_payload_hash,
                timestamp, finished_at, session["id"],
            ),
        )
        if updated.rowcount != 1:
            latest = row_dict(conn.execute(
                "SELECT * FROM autofill_sessions WHERE id=?", (session["id"],)
            ).fetchone()) or {}
            if not (
                latest.get("result_idempotency_hash") == idempotency_hash
                and latest.get("result_payload_hash") == result_payload_hash
            ):
                raise AutofillConflictError("Autofill result was already recorded")
        else:
            session["status"] = status
            if validation_count:
                _event(
                    conn, session, "validation", timestamp,
                    reason_code="browser_validation_failed",
                    validation_count=validation_count,
                )
            _event(conn, session, event_kind, timestamp, reason_code=reason)
    return get_autofill_session(conn, session["id"])


def record_autofill_undo(
    conn: sqlite3.Connection,
    *,
    bearer_token: str,
    extension_origin: str,
    session_id: str,
    approval_id: str,
    idempotency_key: str,
    restored_count: int,
    failed_count: int,
    now: object = None,
) -> dict[str, Any]:
    """Append a value-free audit after a page-memory undo attempt."""
    pairing = authenticate_pairing(
        conn, token=bearer_token, extension_origin=extension_origin, now=now
    )
    approval_id = validate_uuid(approval_id, field="Approval ID")
    for label, value in (("Restored count", restored_count), ("Failed count", failed_count)):
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 500:
            raise AutofillValidationError(f"{label} is invalid")
    if restored_count + failed_count == 0:
        raise AutofillValidationError("Undo must report at least one attempted restoration")
    idempotency_hash = _idempotency_hash(idempotency_key)
    payload_hash = canonical_hash({
        "approval_id": approval_id,
        "restored_count": restored_count,
        "failed_count": failed_count,
    })
    session = _owned_session(conn, session_id, pairing["id"])
    if session["approval_id"] != approval_id:
        raise AutofillConflictError("Undo does not match the approved preview")
    if session["undo_idempotency_hash"] is not None:
        if (
            session["undo_idempotency_hash"] == idempotency_hash
            and session["undo_payload_hash"] == payload_hash
        ):
            return get_autofill_session(conn, session["id"])
        raise AutofillConflictError(
            "Undo idempotency key was reused with different input",
            reason_code="idempotency_key_conflict",
        )
    undoable = session["status"] in {"filled", "partial"} or (
        session["status"] == "stale" and session["reason_code"] == "repreview_required"
    )
    if not undoable:
        raise AutofillConflictError(
            "Only a completed or partial fill can be undone",
            reason_code="undo_not_available",
        )
    selected_count = len(json.loads(session["selected_action_ids_json"]))
    if restored_count + failed_count > selected_count:
        raise AutofillValidationError("Undo counts exceed the approved action count")
    timestamp = utc_iso(now)
    next_status = "undone" if failed_count == 0 else "manual_fallback"
    reason = "undo_completed" if failed_count == 0 else "undo_partial"
    with _transaction(conn):
        updated = conn.execute(
            """UPDATE autofill_sessions SET status=?, reason_code=?,
                   undo_idempotency_hash=?, undo_payload_hash=?, updated_at=?, finished_at=?
               WHERE id=? AND (
                    status IN ('filled','partial')
                    OR (status='stale' AND reason_code='repreview_required')
               )
                 AND undo_idempotency_hash IS NULL""",
            (
                next_status, reason, idempotency_hash, payload_hash, timestamp,
                timestamp, session["id"],
            ),
        )
        if updated.rowcount != 1:
            latest = row_dict(conn.execute(
                "SELECT * FROM autofill_sessions WHERE id=?", (session["id"],)
            ).fetchone()) or {}
            if not (
                latest.get("undo_idempotency_hash") == idempotency_hash
                and latest.get("undo_payload_hash") == payload_hash
            ):
                raise AutofillConflictError("Undo state changed concurrently")
        else:
            session["status"] = next_status
            _event(
                conn, session, "undo", timestamp, reason_code=reason,
                restored_count=restored_count, failed_count=failed_count,
            )
    return get_autofill_session(conn, session["id"])
