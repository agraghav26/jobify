"""Dashboard pairing controls and the narrow versioned extension bridge."""

from __future__ import annotations

import sqlite3
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from autofill.contracts import AutofillConflictError
from autofill.pairing import (
    authenticate_pairing,
    create_pairing_attempt,
    exchange_pairing_code,
    list_pairings,
    revoke_pairing,
)
from autofill.profile import get_profile_state
from autofill.service import (
    approve_autofill_preview,
    create_autofill_preview,
    get_autofill_session,
    read_preview_document,
    record_autofill_result,
    record_autofill_undo,
)
from autofill.submissions import confirm_application
from dashboard.deps import get_config, get_db
from dashboard.security import is_extension_origin


router = APIRouter(tags=["reviewed-autofill"])
PROTOCOL_VERSION = "2"


class StrictBridgeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class PairingExchange(StrictBridgeRequest):
    code: str = Field(min_length=6, max_length=200)
    installation_id: str = Field(min_length=8, max_length=128)
    extension_version: str = Field(min_length=1, max_length=32)
    protocol_version: int = Field(default=2)


class SourceTarget(StrictBridgeRequest):
    platform: Literal["greenhouse", "lever"]
    source_scope: str = Field(min_length=1, max_length=300)
    source_job_id: str = Field(min_length=1, max_length=300)
    canonical_url: str = Field(min_length=1, max_length=2048)


class FormInventory(StrictBridgeRequest):
    fields: list[dict[str, Any]] = Field(max_length=500)
    structural_controls: list[dict[str, Any]] = Field(default_factory=list, max_length=100)


class PreviewRequest(StrictBridgeRequest):
    target: SourceTarget
    adapter: Literal["greenhouse_v1", "lever_v1"]
    form_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    captured_at: str = Field(min_length=20, max_length=50)
    inventory: FormInventory


class ApprovePreview(StrictBridgeRequest):
    form_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    plan_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    approved_action_ids: list[str] = Field(max_length=500)
    sensitive_action_ids: list[str] = Field(default_factory=list, max_length=100)


class PreviewResult(StrictBridgeRequest):
    approval_id: str = Field(min_length=1, max_length=100)
    plan_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal["filled", "partial", "stale", "manual_fallback"]
    applied_action_ids: list[str] = Field(default_factory=list, max_length=500)
    failed_action_id: str | None = Field(default=None, max_length=100)
    reason_code: str | None = Field(default=None, max_length=100)
    requires_repreview: bool = False
    validation_count: int = Field(default=0, ge=0, le=500)


class ConfirmSubmission(StrictBridgeRequest):
    job_id: int = Field(gt=0)
    confirmed: bool
    idempotency_key: str = Field(min_length=8, max_length=200)
    preview_id: str = Field(min_length=1, max_length=100)
    approval_id: str = Field(min_length=1, max_length=100)


class UndoReport(StrictBridgeRequest):
    approval_id: str = Field(min_length=1, max_length=100)
    restored_count: int = Field(ge=0, le=500)
    failed_count: int = Field(ge=0, le=500)


def _http_error(exc: Exception) -> HTTPException:
    name = type(exc).__name__.lower()
    message = str(exc) or "Reviewed autofill request failed"
    if "auth" in name or "pairing" in name and "notfound" not in name:
        return HTTPException(status_code=401, detail=message)
    if "notfound" in name or "not_found" in name:
        return HTTPException(status_code=404, detail=message)
    if "conflict" in name:
        return HTTPException(status_code=409, detail=message)
    if "stale" in name:
        return HTTPException(status_code=412, detail=message)
    if "protocol" in name:
        return HTTPException(status_code=426, detail=message)
    if "origin" in name or "target" in name:
        return HTTPException(status_code=403, detail=message)
    return HTTPException(status_code=422, detail=message)


def _bridge_enabled() -> None:
    if not get_config().autofill_bridge_enabled:
        raise HTTPException(status_code=503, detail="Reviewed autofill bridge is disabled")


def _origin(request: Request) -> str:
    origin = request.headers.get("origin")
    if not is_extension_origin(origin):
        raise HTTPException(status_code=403, detail="Exact Chromium extension origin required")
    return str(origin)


def _bearer(authorization: str | None) -> str:
    scheme, separator, value = (authorization or "").partition(" ")
    if not separator or scheme.lower() != "bearer" or not value.strip():
        raise HTTPException(status_code=401, detail="Extension bearer credential required")
    if len(value) > 512:
        raise HTTPException(status_code=401, detail="Invalid extension credential")
    return value.strip()


def _authenticated_pairing(
    conn: sqlite3.Connection, request: Request, authorization: str | None
) -> dict:
    _bridge_enabled()
    protocol = request.headers.get("x-jobify-protocol")
    if protocol != PROTOCOL_VERSION:
        raise HTTPException(status_code=426, detail="Extension protocol version is unsupported")
    try:
        pairing = authenticate_pairing(
            conn,
            token=_bearer(authorization),
            extension_origin=_origin(request),
        )
        if request.headers.get("x-jobify-installation") != pairing["installation_id"]:
            raise HTTPException(
                status_code=403, detail="Extension installation binding changed"
            )
        return pairing
    except ValueError as exc:
        raise _http_error(exc) from exc


def _bridge_credentials(
    conn: sqlite3.Connection, request: Request, authorization: str | None
) -> tuple[str, str]:
    pairing = _authenticated_pairing(conn, request, authorization)
    del pairing
    return _origin(request), _bearer(authorization)


# ---------------------------------------------------------------------------
# Dashboard-owned pairing controls
# ---------------------------------------------------------------------------


@router.get("/api/autofill/pairings")
def paired_extensions(conn: sqlite3.Connection = Depends(get_db)):
    return {
        "bridge_enabled": get_config().autofill_bridge_enabled,
        "pairings": list_pairings(conn),
    }


@router.post("/api/autofill/pairing-attempts", status_code=201)
def begin_pairing(conn: sqlite3.Connection = Depends(get_db)):
    _bridge_enabled()
    attempt = create_pairing_attempt(conn)
    return {
        "id": attempt["id"],
        "code": attempt.get("code", attempt.get("pairing_code")),
        "expires_at": attempt["expires_at"],
        "max_attempts": attempt.get("max_attempts", 5),
    }


@router.post("/api/autofill/pairings/{pairing_id}/revoke")
def revoke_paired_extension(
    pairing_id: str = Path(min_length=1, max_length=100),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        return revoke_pairing(conn, pairing_id)
    except ValueError as exc:
        raise _http_error(exc) from exc


# ---------------------------------------------------------------------------
# Chromium extension protocol v2
# ---------------------------------------------------------------------------


@router.post("/api/extension/v2/pairings/exchange", status_code=201)
def pair_extension(
    body: PairingExchange,
    request: Request,
    x_jobify_protocol: str | None = Header(None),
    conn: sqlite3.Connection = Depends(get_db),
):
    _bridge_enabled()
    if body.protocol_version != 2 or x_jobify_protocol != PROTOCOL_VERSION:
        raise HTTPException(status_code=426, detail="Extension protocol version is unsupported")
    try:
        paired = exchange_pairing_code(
            conn,
            code=body.code,
            installation_id=body.installation_id,
            extension_origin=_origin(request),
            extension_version=body.extension_version,
        )
        public_pairing = paired.get("pairing", paired)
        return {
            "pairing_id": public_pairing.get("pairing_id", public_pairing.get("id")),
            "access_token": paired.get("access_token", paired.get("token")),
            "origin": get_config().autofill_dashboard_origin,
            "protocol_version": 2,
        }
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/api/extension/v2/session")
def extension_session(
    request: Request,
    authorization: str | None = Header(None),
    conn: sqlite3.Connection = Depends(get_db),
):
    pairing = _authenticated_pairing(conn, request, authorization)
    profile = get_profile_state(conn, include_sensitive=False)
    active = profile.get("active_revision")
    return {
        "pairing_id": pairing.get("pairing_id", pairing.get("id")),
        "bridge_enabled": True,
        "profile_ready": active is not None,
        "protocol_version": 2,
    }


@router.get("/api/extension/v2/session")
def extension_session_legacy_get(
    request: Request,
    authorization: str | None = Header(None),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Retain the original strict probe for non-Chromium compatibility.

    Chromium extension fetches can omit ``Origin`` on GET requests, so the
    extension uses the POST route above.  This legacy route deliberately goes
    through the identical authentication and exact-origin checks.
    """
    return extension_session(request, authorization, conn)


@router.post("/api/extension/v2/previews", status_code=201)
def create_preview(
    body: PreviewRequest,
    request: Request,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    authorization: str | None = Header(None),
    conn: sqlite3.Connection = Depends(get_db),
):
    origin, token = _bridge_credentials(conn, request, authorization)
    try:
        return create_autofill_preview(
            conn,
            bearer_token=token,
            extension_origin=origin,
            target=body.target.model_dump(),
            adapter=body.adapter,
            form_fingerprint=body.form_fingerprint,
            captured_at=body.captured_at,
            inventory=body.inventory.model_dump(),
            idempotency_key=idempotency_key,
        )
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/api/extension/v2/previews/{preview_id}/approve")
def approve_preview(
    body: ApprovePreview,
    request: Request,
    preview_id: str = Path(min_length=1, max_length=100),
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    authorization: str | None = Header(None),
    conn: sqlite3.Connection = Depends(get_db),
):
    origin, token = _bridge_credentials(conn, request, authorization)
    try:
        return approve_autofill_preview(
            conn,
            bearer_token=token,
            extension_origin=origin,
            session_id=preview_id,
            form_fingerprint=body.form_fingerprint,
            plan_fingerprint=body.plan_fingerprint,
            approved_action_ids=body.approved_action_ids,
            sensitive_action_ids=body.sensitive_action_ids,
            idempotency_key=idempotency_key,
        )
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/api/extension/v2/previews/{preview_id}/document/{kind}")
def preview_document(
    request: Request,
    preview_id: str = Path(min_length=1, max_length=100),
    kind: Literal["resume", "cover_letter"] = Path(),
    x_jobify_capability: str | None = Header(None),
    authorization: str | None = Header(None),
    conn: sqlite3.Connection = Depends(get_db),
):
    origin, token = _bridge_credentials(conn, request, authorization)
    try:
        metadata, content = read_preview_document(
            conn,
            storage_dir=get_config().application_documents_dir,
            bearer_token=token,
            extension_origin=origin,
            session_id=preview_id,
            kind=kind,
            capability=x_jobify_capability or "",
        )
    except ValueError as exc:
        raise _http_error(exc) from exc
    extension = ".pdf" if metadata["media_type"] == "application/pdf" else ".docx"
    return Response(
        content=content,
        media_type=metadata["media_type"],
        headers={
            "Content-Disposition": f'attachment; filename="jobify-{kind}{extension}"',
            "X-Content-SHA256": metadata["sha256"],
            "Cache-Control": "no-store",
        },
    )


@router.get("/api/extension/v2/previews/{preview_id}/document/{kind}")
def preview_document_legacy_get(
    request: Request,
    preview_id: str = Path(min_length=1, max_length=100),
    kind: Literal["resume", "cover_letter"] = Path(),
    x_jobify_capability: str | None = Header(None),
    authorization: str | None = Header(None),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Retain strict GET compatibility while Chromium uses POST."""
    return preview_document(
        request,
        preview_id,
        kind,
        x_jobify_capability,
        authorization,
        conn,
    )


@router.post("/api/extension/v2/previews/{preview_id}/result")
def record_preview_result(
    body: PreviewResult,
    request: Request,
    preview_id: str = Path(min_length=1, max_length=100),
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    x_jobify_capability: str | None = Header(None),
    authorization: str | None = Header(None),
    conn: sqlite3.Connection = Depends(get_db),
):
    origin, token = _bridge_credentials(conn, request, authorization)
    try:
        return record_autofill_result(
            conn,
            bearer_token=token,
            extension_origin=origin,
            session_id=preview_id,
            approval_id=body.approval_id,
            capability=x_jobify_capability or "",
            plan_fingerprint=body.plan_fingerprint,
            status=body.status,
            applied_action_ids=body.applied_action_ids,
            failed_action_id=body.failed_action_id,
            reason_code=body.reason_code,
            requires_repreview=body.requires_repreview,
            validation_count=body.validation_count,
            idempotency_key=idempotency_key,
        )
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/api/extension/v2/applications/confirm")
def confirm_extension_application(
    body: ConfirmSubmission,
    request: Request,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    authorization: str | None = Header(None),
    conn: sqlite3.Connection = Depends(get_db),
):
    pairing = _authenticated_pairing(conn, request, authorization)
    try:
        if idempotency_key != body.idempotency_key:
            raise AutofillConflictError("Idempotency header and confirmation changed")
        session = get_autofill_session(conn, body.preview_id)
        if (
            session.get("pairing_id") != pairing.get("id")
            or session.get("approval_id") != body.approval_id
            or int(session.get("job_id", 0)) != body.job_id
        ):
            raise AutofillConflictError(
                "Confirmation does not match this reviewed autofill session"
            )
        return confirm_application(
            conn,
            job_id=body.job_id,
            confirmed=body.confirmed,
            idempotency_key=body.idempotency_key,
            profile_revision_id=session["profile_revision_id"],
            resume_document_version_id=session.get("resume_document_version_id"),
            cover_letter_document_version_id=session.get(
                "cover_letter_document_version_id"
            ),
            autofill_session_id=session["id"],
            applied_via="extension",
        )
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/api/extension/v2/previews/{preview_id}/undo")
def record_preview_undo(
    body: UndoReport,
    request: Request,
    preview_id: str = Path(min_length=1, max_length=100),
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    authorization: str | None = Header(None),
    conn: sqlite3.Connection = Depends(get_db),
):
    origin, token = _bridge_credentials(conn, request, authorization)
    try:
        return record_autofill_undo(
            conn,
            bearer_token=token,
            extension_origin=origin,
            session_id=preview_id,
            approval_id=body.approval_id,
            idempotency_key=idempotency_key,
            restored_count=body.restored_count,
            failed_count=body.failed_count,
        )
    except ValueError as exc:
        raise _http_error(exc) from exc
