"""Validated JSON job APIs."""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field, field_validator

from core.ai_client import AICallError, AINotConfiguredError
from core.db import get_job, get_job_stats, get_jobs_paginated
from core.lifecycle import get_source_state_history
from dashboard.deps import get_config, get_db
from dashboard.job_listing import split_filter_terms
from dashboard.services import (
    ApplicationConfirmationRequired,
    change_job_status,
    tailor_for_job,
)
from autofill.profile import get_job_application_selection
from autofill.submissions import confirm_application


router = APIRouter(prefix="/api/jobs", tags=["jobs"])


class StatusUpdate(BaseModel):
    status: Literal["new", "applied", "interview", "offer", "rejected"]


class TailorRequest(BaseModel):
    resume_path: str = Field(min_length=1, max_length=4096)

    @field_validator("resume_path")
    @classmethod
    def trim_path(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("Resume path cannot be empty")
        return clean


class ConfirmAppliedRequest(BaseModel):
    confirmed: bool
    idempotency_key: str = Field(min_length=8, max_length=200)


@router.get("")
def list_jobs(
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
    status: Literal["new", "applied", "interview", "offer", "rejected"] | None = None,
    source_state: Literal["open", "closed_at_source", "all"] = "open",
    source: str | None = Query(None, min_length=1, max_length=50),
    company_id: list[int] | None = Query(None, gt=0),
    company: list[str] | None = Query(None, max_length=200),
    location: list[str] | None = Query(None, max_length=200),
    search: str | None = Query(None, max_length=200),
    date_from: date | None = None,
    date_to: date | None = None,
    sort_by: Literal[
        "discovered_date", "title", "status", "posted_date", "created_at", "company_name"
    ] = "discovered_date",
    sort_dir: Literal["asc", "desc"] = "desc",
    conn: sqlite3.Connection = Depends(get_db),
):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from cannot be after date_to")
    result = get_jobs_paginated(
        conn, page=page, per_page=per_page, status=status,
        source_state=None if source_state == "all" else source_state,
        source=source,
        company_ids=company_id,
        company_names=split_filter_terms(company),
        locations=split_filter_terms(location),
        search=search,
        date_from=date_from.isoformat() if date_from else None,
        date_to=date_to.isoformat() if date_to else None,
        sort_by=sort_by, sort_dir=sort_dir,
    )
    return {**result, "jobs": [dict(row) for row in result["jobs"]]}


@router.get("/stats")
def job_stats(conn: sqlite3.Connection = Depends(get_db)):
    return get_job_stats(conn)


@router.get("/{job_id}")
def get_single_job(
    job_id: int = Path(gt=0), conn: sqlite3.Connection = Depends(get_db)
):
    row = get_job(conn, job_id)
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    job = dict(row)
    company = conn.execute(
        "SELECT name FROM companies WHERE id = ?", (job["company_id"],)
    ).fetchone() if job.get("company_id") else None
    job["company_name"] = company["name"] if company else None
    job["source_state_history"] = get_source_state_history(conn, job_id)
    return job


@router.patch("/{job_id}/status")
def update_status(
    body: StatusUpdate,
    job_id: int = Path(gt=0),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        job = change_job_status(conn, job_id, body.status)
    except ApplicationConfirmationRequired as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"id": job_id, "status": job["status"], "applied_date": job["applied_date"]}


@router.post("/{job_id}/tailor")
def tailor_resume_for_job(
    body: TailorRequest,
    job_id: int = Path(gt=0),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        result = tailor_for_job(conn, job_id, body.resume_path, get_config())
    except AINotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AICallError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except (FileNotFoundError, ValueError, OSError) as exc:
        status = 404 if str(exc) == "Job not found" else 400
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    return {
        "tailored_resume": result.tailored_resume,
        "job_title": result.job_title,
        "company_name": result.company_name,
        "model_used": result.model_used,
        "tier": result.tier,
    }


@router.post("/{job_id}/confirm-applied")
def confirm_job_applied(
    body: ConfirmAppliedRequest,
    job_id: int = Path(gt=0),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        selection = get_job_application_selection(conn, job_id)
        profile_revision_id = selection.get("profile_revision_id")
        return confirm_application(
            conn,
            job_id=job_id,
            confirmed=body.confirmed,
            idempotency_key=body.idempotency_key,
            profile_revision_id=profile_revision_id,
            resume_document_version_id=selection.get("resume_document_version_id"),
            cover_letter_document_version_id=selection.get(
                "cover_letter_document_version_id"
            ),
            applied_via="dashboard_manual",
        )
    except ValueError as exc:
        name = type(exc).__name__.lower()
        if "notfound" in name or str(exc) == "Job not found":
            status = 404
        elif "conflict" in name:
            status = 409
        else:
            status = 422
        raise HTTPException(status_code=status, detail=str(exc)) from exc
