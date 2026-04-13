"""Job API routes."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from core.db import (
    get_job,
    get_job_stats,
    get_jobs_paginated,
    update_job_status,
)
from dashboard.deps import get_db

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

VALID_STATUSES = {"new", "applied", "interview", "offer", "rejected", "referral_requested"}


class StatusUpdate(BaseModel):
    status: str


class TailorRequest(BaseModel):
    resume_path: str


@router.get("")
def list_jobs(
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
    status: str | None = None,
    source: str | None = None,
    company_id: int | None = None,
    search: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    sort_by: str = "discovered_date",
    sort_dir: str = "desc",
    conn: sqlite3.Connection = Depends(get_db),
):
    result = get_jobs_paginated(
        conn, page=page, per_page=per_page, status=status, source=source,
        company_id=company_id, search=search, date_from=date_from,
        date_to=date_to, sort_by=sort_by, sort_dir=sort_dir,
    )
    return {
        "jobs": [dict(row) for row in result["jobs"]],
        "total": result["total"],
        "page": result["page"],
        "pages": result["pages"],
        "per_page": result["per_page"],
    }


@router.get("/stats")
def job_stats(conn: sqlite3.Connection = Depends(get_db)):
    return get_job_stats(conn)


@router.get("/{job_id}")
def get_single_job(job_id: int, conn: sqlite3.Connection = Depends(get_db)):
    row = get_job(conn, job_id)
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    job = dict(row)
    # Add company name
    if job.get("company_id"):
        company = conn.execute(
            "SELECT name FROM companies WHERE id = ?", (job["company_id"],)
        ).fetchone()
        job["company_name"] = company["name"] if company else None
    return job


@router.patch("/{job_id}/status")
def update_status(
    job_id: int, body: StatusUpdate,
    conn: sqlite3.Connection = Depends(get_db),
):
    if body.status not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail=f"Invalid status. Must be one of: {VALID_STATUSES}")
    row = get_job(conn, job_id)
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    update_job_status(conn, job_id, body.status)
    return {"id": job_id, "status": body.status}


@router.post("/{job_id}/tailor")
def tailor_resume_for_job(
    job_id: int, body: TailorRequest,
    conn: sqlite3.Connection = Depends(get_db),
):
    from core.config import Config
    from features.resume_tailor import tailor_resume as do_tailor
    from core.ai_client import AINotConfiguredError, AICallError

    row = get_job(conn, job_id)
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")

    try:
        config = Config()
        result = do_tailor(body.resume_path, str(job_id), config=config)
        return {
            "tailored_resume": result.tailored_resume,
            "job_title": result.job_title,
            "company_name": result.company_name,
            "model_used": result.model_used,
            "tier": result.tier,
        }
    except AINotConfiguredError:
        raise HTTPException(
            status_code=503,
            detail="AI not configured. Set AI_PROVIDER and AI_API_KEY in .env",
        )
    except AICallError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))
