"""Server-rendered dashboard pages."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from core.db import (
    get_company_by_id,
    get_companies_with_stats,
    get_job,
    get_job_location_facets,
    get_job_stats,
    get_jobs_paginated,
    get_scrape_history,
)
from core.lifecycle import get_source_state_history
from core.company_discovery import companies_with_discovery, discovery_summary, get_discovery
from dashboard.deps import get_config, get_db
from dashboard.job_listing import build_job_listing_context
from core.scheduling import automation_summary
from core.scrape_queue import list_requests
from notifications.service import list_notifications, notification_summary
from autofill.documents import list_documents
from autofill.countries import COUNTRY_CHOICES
from autofill.pairing import list_pairings
from autofill.profile import (
    get_job_application_selection,
    get_profile_state,
    list_profile_revisions,
)
from autofill.submissions import get_application_submission


page_router = APIRouter(tags=["pages"])


def _templates():
    from dashboard.app import templates
    return templates


@page_router.get("/")
def index(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    stats = get_job_stats(conn)
    recent = get_jobs_paginated(conn, page=1, per_page=10, source_state="open")
    history = get_scrape_history(conn, limit=5)
    kanban = {
        status: [dict(job) for job in get_jobs_paginated(
            conn, status=status, per_page=10,
            source_state="open" if status == "new" else None,
        )["jobs"]]
        for status in ("new", "applied", "interview", "offer", "rejected")
    }
    return _templates().TemplateResponse(request, "index.html", {
        "stats": stats,
        "pipeline_counts": {
            "new": stats["open_new"],
            **{status: stats[status] for status in ("applied", "interview", "offer", "rejected")},
        },
        "recent_jobs": [dict(job) for job in recent["jobs"]],
        "kanban": kanban,
        "scrape_history": history,
        "ai_configured": get_config().is_ai_configured("quality"),
    })


@page_router.get("/jobs")
def jobs_page(
    request: Request,
    page: int = Query(1, ge=1),
    status: str | None = None,
    source_state: str = "open",
    source: str | None = Query(None, max_length=50),
    company_id: list[str] = Query(default=[]),
    company_query: str | None = Query(None, max_length=300),
    location: list[str] = Query(default=[]),
    location_query: str | None = Query(None, max_length=300),
    search: str | None = Query(None, max_length=200),
    date_from: str | None = None,
    date_to: str | None = None,
    sort_by: str = "discovered_date",
    sort_dir: str = "desc",
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        context = build_job_listing_context(
            conn,
            page=page,
            status=status,
            source_state=source_state,
            source=source,
            company_id=company_id,
            company_query=company_query,
            location=location,
            location_query=location_query,
            search=search,
            date_from=date_from,
            date_to=date_to,
            sort_by=sort_by,
            sort_dir=sort_dir,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    companies = get_companies_with_stats(conn, watchlist_only=True)
    context.update({
        "stats": get_job_stats(conn),
        "companies": [company for company in companies if company["job_count"] > 0],
        "location_facets": get_job_location_facets(conn),
    })
    return _templates().TemplateResponse(request, "jobs.html", context)


@page_router.get("/jobs/{job_id}")
def job_detail(
    request: Request,
    job_id: int,
    return_to: str | None = None,
    conn: sqlite3.Connection = Depends(get_db),
):
    row = get_job(conn, job_id)
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    job = dict(row)
    company = get_company_by_id(conn, job["company_id"]) if job.get("company_id") else None
    job["company_name"] = company["name"] if company else None
    back_url = return_to if return_to and return_to.startswith("/jobs") else "/jobs"
    return _templates().TemplateResponse(request, "job_detail.html", {
        "job": job,
        "source_state_history": get_source_state_history(conn, job_id),
        "back_url": back_url,
        "ai_configured": get_config().is_ai_configured("quality"),
        "ai_error": get_config().ai_configuration_error("quality"),
        "profile_state": get_profile_state(conn),
        "application_selection": get_job_application_selection(conn, job_id),
        "application_submission": get_application_submission(conn, job_id),
        "application_profile_revisions": list_profile_revisions(conn),
        # Include archived containers so an already-pinned immutable version
        # remains visible.  The template disables archived versions for new
        # selections while preserving the current selection.
        "application_documents": list_documents(conn, include_archived=True),
        "country_choices": COUNTRY_CHOICES,
    })


@page_router.get("/application-profile")
def application_profile_page(
    request: Request, conn: sqlite3.Connection = Depends(get_db)
):
    settings = get_config()
    state = get_profile_state(conn, include_sensitive=True)
    return _templates().TemplateResponse(request, "application_profile.html", {
        "profile_state": state,
        "profile_revisions": list_profile_revisions(conn),
        "documents": list_documents(conn, include_archived=True),
        "pairings": list_pairings(conn),
        "bridge_enabled": settings.autofill_bridge_enabled,
        "document_max_mb": settings.application_document_max_bytes // (1024 * 1024),
        "country_choices": COUNTRY_CHOICES,
    })


@page_router.get("/companies")
def companies_page(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    companies = companies_with_discovery(conn)
    return _templates().TemplateResponse(request, "companies.html", {
        "companies": companies, "total": len(companies),
        "discovery_summary": discovery_summary(conn),
    })


@page_router.get("/companies/{company_id}")
def company_detail(
    request: Request, company_id: int,
    conn: sqlite3.Connection = Depends(get_db),
):
    row = get_company_by_id(conn, company_id)
    if not row:
        raise HTTPException(status_code=404, detail="Company not found")
    jobs = get_jobs_paginated(
        conn, company_id=company_id, per_page=50, source_state="open"
    )
    company_stats = next(
        company for company in companies_with_discovery(conn)
        if int(company["id"]) == company_id
    )
    return _templates().TemplateResponse(request, "company_detail.html", {
        "company": company_stats, "jobs": [dict(job) for job in jobs["jobs"]],
        "total_jobs": jobs["total"], "discovery": get_discovery(conn, company_id),
    })


@page_router.get("/automation")
def automation_page(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    return _templates().TemplateResponse(request, "automation.html", {
        "automation": automation_summary(conn),
        "requests": list_requests(conn, limit=30),
        "notification_summary": notification_summary(conn),
    })


@page_router.get("/notifications")
def notifications_page(request: Request, conn: sqlite3.Connection = Depends(get_db)):
    return _templates().TemplateResponse(request, "notifications.html", {
        "notifications": list_notifications(conn, limit=100),
        "notification_summary": notification_summary(conn),
        "failed_deliveries": [dict(row) for row in conn.execute(
            """SELECT * FROM notification_digests
               WHERE status IN ('failed','delivery_unknown')
               ORDER BY created_at DESC LIMIT 50"""
        )],
    })
