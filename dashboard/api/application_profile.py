"""Versioned application-profile and managed-document JSON APIs."""

from __future__ import annotations

import sqlite3
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Path, Query, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from autofill.contracts import AutofillValidationError, validate_uuid
from autofill.documents import (
    archive_document,
    create_document,
    import_document_version,
    list_document_versions,
    list_documents,
    read_document_version,
)
from autofill.profile import (
    activate_profile_revision,
    create_profile_revision,
    get_profile_revision,
    get_profile_state,
    list_profile_revisions,
    get_job_application_selection,
    set_job_application_selection,
    validate_profile_payload,
)
from autofill.resume_extraction import extract_resume_suggestions
from dashboard.deps import get_config, get_db


router = APIRouter(tags=["application-profile"])

_PUBLIC_DOCUMENT_VERSION_FIELDS = frozenset({
    "id", "document_id", "version_number", "original_filename", "media_type",
    "byte_size", "sha256", "import_state", "available_at", "created_at",
    "kind", "label", "archived_at",
})


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ProfilePayload(StrictRequest):
    facts: dict[str, Any]
    sensitive_facts: dict[str, Any] = Field(default_factory=dict)


class CreateProfileRevision(ProfilePayload):
    expected_state_revision: int = Field(ge=0)
    document_defaults: dict[Literal["resume", "cover_letter"], str] = Field(
        default_factory=dict
    )


class ActivateRevision(StrictRequest):
    expected_state_revision: int = Field(ge=0)


class CreateDocument(StrictRequest):
    kind: Literal["resume", "cover_letter"]
    label: str = Field(min_length=1, max_length=120)


class JobApplicationSelection(StrictRequest):
    profile_revision_id: str = Field(min_length=1, max_length=100)
    application_country: str | None = Field(default=None, min_length=2, max_length=2)
    resume_document_version_id: str | None = Field(default=None, max_length=100)
    cover_letter_document_version_id: str | None = Field(default=None, max_length=100)
    expected_revision: int = Field(ge=0)


def _public_document_version(version: dict[str, Any]) -> dict[str, Any]:
    """Exclude the managed-storage key and internal import diagnostics."""
    return {
        key: value for key, value in version.items()
        if key in _PUBLIC_DOCUMENT_VERSION_FIELDS
    }


def _public_documents(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for document in documents:
        public = {key: value for key, value in document.items() if key != "versions"}
        public.pop("storage_key", None)
        public.pop("error_message", None)
        public["versions"] = [
            _public_document_version(version)
            for version in document.get("versions", [])
        ]
        result.append(public)
    return result


def _http_error(exc: Exception) -> HTTPException:
    name = type(exc).__name__.lower()
    message = str(exc) or "Application profile request failed"
    if "notfound" in name or "not_found" in name:
        return HTTPException(status_code=404, detail=message)
    if "conflict" in name:
        return HTTPException(status_code=409, detail=message)
    if "auth" in name:
        return HTTPException(status_code=401, detail=message)
    if "stale" in name:
        return HTTPException(status_code=412, detail=message)
    return HTTPException(status_code=422, detail=message)


@router.get("/api/application-profile")
def application_profile(
    include_sensitive: bool = Query(False),
    conn: sqlite3.Connection = Depends(get_db),
):
    # Sensitive values are excluded from the normal projection.  The dashboard
    # editor opts in explicitly; the extension bridge never calls this route.
    return get_profile_state(conn, include_sensitive=include_sensitive)


@router.get("/api/application-profile/revisions")
def profile_revisions(conn: sqlite3.Connection = Depends(get_db)):
    return {"revisions": list_profile_revisions(conn)}


@router.get("/api/application-profile/revisions/{revision_id}")
def profile_revision(
    revision_id: str,
    include_sensitive: bool = Query(False),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        return get_profile_revision(
            conn, revision_id, include_sensitive=include_sensitive
        )
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/api/application-profile/revisions/validate")
def validate_revision(body: ProfilePayload):
    try:
        normalized = validate_profile_payload(body.facts, body.sensitive_facts)
    except ValueError as exc:
        raise _http_error(exc) from exc
    if isinstance(normalized, tuple):
        facts, sensitive = normalized
        return {"normalized_facts": facts, "normalized_sensitive_facts": sensitive}
    if isinstance(normalized, dict) and (
        "facts" in normalized or "normalized_facts" in normalized
    ):
        return normalized
    return {
        "normalized_facts": normalized,
        "normalized_sensitive_facts": body.sensitive_facts,
    }


@router.post("/api/application-profile/revisions", status_code=201)
def create_revision(
    body: CreateProfileRevision, conn: sqlite3.Connection = Depends(get_db)
):
    try:
        return create_profile_revision(
            conn,
            facts=body.facts,
            sensitive_facts=body.sensitive_facts,
            expected_state_revision=body.expected_state_revision,
            document_defaults=body.document_defaults,
        )
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/api/application-profile/revisions/{revision_id}/activate")
def activate_revision(
    body: ActivateRevision,
    revision_id: str,
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        return activate_profile_revision(
            conn,
            revision_id,
            expected_state_revision=body.expected_state_revision,
        )
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.get("/api/application-documents")
def application_documents(
    include_archived: bool = Query(True),
    conn: sqlite3.Connection = Depends(get_db),
):
    documents = list_documents(conn, include_archived=include_archived)
    return {"documents": _public_documents(documents)}


@router.post("/api/application-documents", status_code=201)
def add_application_document(
    body: CreateDocument, conn: sqlite3.Connection = Depends(get_db)
):
    try:
        return create_document(conn, kind=body.kind, label=body.label.strip())
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/api/application-documents/{document_id}/versions", status_code=201)
def add_document_version(
    document_id: str = Path(min_length=1, max_length=100),
    file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    # This handler is deliberately synchronous.  FastAPI executes it in its
    # worker threadpool, keeping MIME inspection, hashing, fsync, and SQLite
    # finalization away from the Uvicorn event loop.
    settings = get_config()
    try:
        content = file.file.read(settings.application_document_max_bytes + 1)
        if len(content) > settings.application_document_max_bytes:
            raise HTTPException(
                status_code=413,
                detail="Document exceeds the configured size limit",
            )
        try:
            version = import_document_version(
                conn,
                storage_dir=settings.application_documents_dir,
                document_id=document_id,
                filename=file.filename or "",
                content=content,
                declared_mime=file.content_type,
            )
            return _public_document_version(version)
        except ValueError as exc:
            raise _http_error(exc) from exc
        except OSError as exc:
            raise HTTPException(
                status_code=500, detail="Document import failed safely"
            ) from exc
    finally:
        file.file.close()


@router.get("/api/application-documents/{document_id}/versions")
def application_document_versions(
    document_id: str = Path(min_length=1, max_length=100),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        versions = list_document_versions(conn, document_id)
        return {
            "versions": [_public_document_version(version) for version in versions]
        }
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post(
    "/api/application-documents/{document_id}/versions/{version_id}/profile-suggestions"
)
def application_document_profile_suggestions(
    document_id: str = Path(min_length=1, max_length=100),
    version_id: str = Path(min_length=1, max_length=100),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Return transient, unapproved local profile suggestions for one resume."""
    settings = get_config()
    try:
        normalized_document_id = validate_uuid(document_id, field="Document ID")
        metadata, content = read_document_version(
            conn,
            storage_dir=settings.application_documents_dir,
            version_id=version_id,
            expected_document_id=normalized_document_id,
        )
        if metadata["kind"] != "resume":
            raise AutofillValidationError(
                "Profile suggestions require a resume document",
                reason_code="resume_document_required",
            )
        result = extract_resume_suggestions(content, metadata["media_type"])
        return {
            "document_id": normalized_document_id,
            "document_version_id": metadata["id"],
            **result,
        }
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/api/application-documents/{document_id}/archive")
def archive_application_document(
    document_id: str = Path(min_length=1, max_length=100),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        return archive_document(conn, document_id)
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.get("/api/jobs/{job_id}/application-selection")
def job_application_selection(
    job_id: int = Path(gt=0), conn: sqlite3.Connection = Depends(get_db)
):
    try:
        return get_job_application_selection(conn, job_id)
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.put("/api/jobs/{job_id}/application-selection")
def update_job_application_selection(
    body: JobApplicationSelection,
    job_id: int = Path(gt=0),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        application_country = body.application_country
        if "application_country" not in body.model_fields_set:
            application_country = get_job_application_selection(
                conn, job_id
            ).get("application_country")
        return set_job_application_selection(
            conn,
            job_id,
            profile_revision_id=body.profile_revision_id,
            application_country=application_country,
            resume_document_version_id=body.resume_document_version_id,
            cover_letter_document_version_id=body.cover_letter_document_version_id,
            expected_revision=body.expected_revision,
        )
    except ValueError as exc:
        raise _http_error(exc) from exc
