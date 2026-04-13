"""Jinja2 page routes for the dashboard."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request

from core.db import (
    get_company_by_id,
    get_companies_with_stats,
    get_job,
    get_job_stats,
    get_jobs_paginated,
    get_scrape_history,
)
from dashboard.deps import get_config, get_db

page_router = APIRouter(tags=["pages"])


def _templates():
    from dashboard.app import templates
    return templates


@page_router.get("/")
def index(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    stats = get_job_stats(conn)
    recent = get_jobs_paginated(conn, page=1, per_page=10)
    scrape_history = get_scrape_history(conn, limit=5)
    config = get_config()

    # Kanban columns — small subset per column
    kanban = {}
    for status in ("new", "applied", "interview", "offer", "rejected"):
        result = get_jobs_paginated(conn, status=status, per_page=10)
        kanban[status] = [dict(j) for j in result["jobs"]]

    return _templates().TemplateResponse(request, "index.html", {
        "stats": stats,
        "recent_jobs": [dict(j) for j in recent["jobs"]],
        "kanban": kanban,
        "scrape_history": scrape_history,
        "ai_configured": config.is_ai_configured(),
    })


@page_router.get("/jobs")
def jobs_page(
    request: Request,
    page: int = 1,
    status: str | None = None,
    source: str | None = None,
    company_id: int | None = None,
    search: str | None = None,
    conn: sqlite3.Connection = Depends(get_db),
):
    result = get_jobs_paginated(
        conn, page=page, per_page=50, status=status, source=source,
        company_id=company_id, search=search,
    )
    stats = get_job_stats(conn)
    companies = get_companies_with_stats(conn, watchlist_only=True)

    return _templates().TemplateResponse(request, "jobs.html", {
        "jobs": [dict(j) for j in result["jobs"]],
        "total": result["total"],
        "page": result["page"],
        "pages": result["pages"],
        "stats": stats,
        "companies": companies,
        "filters": {
            "status": status,
            "source": source,
            "company_id": company_id,
            "search": search,
        },
    })


@page_router.get("/jobs/{job_id}")
def job_detail(
    request: Request, job_id: int,
    conn: sqlite3.Connection = Depends(get_db),
):
    row = get_job(conn, job_id)
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    job = dict(row)
    if job.get("company_id"):
        company = get_company_by_id(conn, job["company_id"])
        job["company_name"] = company["name"] if company else None
    else:
        job["company_name"] = None

    config = get_config()
    return _templates().TemplateResponse(request, "job_detail.html", {
        "job": job,
        "ai_configured": config.is_ai_configured(),
    })


@page_router.get("/companies")
def companies_page(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    companies = get_companies_with_stats(conn, watchlist_only=False)
    return _templates().TemplateResponse(request, "companies.html", {
        "companies": companies,
        "total": len(companies),
    })


@page_router.get("/companies/{company_id}")
def company_detail(
    request: Request, company_id: int,
    conn: sqlite3.Connection = Depends(get_db),
):
    row = get_company_by_id(conn, company_id)
    if not row:
        raise HTTPException(status_code=404, detail="Company not found")
    company = dict(row)
    jobs = get_jobs_paginated(conn, company_id=company_id, per_page=50)
    return _templates().TemplateResponse(request, "company_detail.html", {
        "company": company,
        "jobs": [dict(j) for j in jobs["jobs"]],
        "total_jobs": jobs["total"],
    })
