"""Scraper API routes."""

from __future__ import annotations

import asyncio
import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from core.db import get_scrape_history, log_scrape
from dashboard.deps import get_db

router = APIRouter(prefix="/api/scrape", tags=["scraper"])


class ScrapeRequest(BaseModel):
    platform: str | None = None
    company_id: int | None = None


@router.post("")
def trigger_scrape(body: ScrapeRequest, conn: sqlite3.Connection = Depends(get_db)):
    from core.db import get_company_by_id
    from scrapers.run_scraper import _get_scrapeable_companies, _run_scrape

    if body.company_id:
        company = get_company_by_id(conn, body.company_id)
        if not company:
            raise HTTPException(status_code=404, detail="Company not found")
        company_name = company["name"]
    else:
        company_name = None

    targets = _get_scrapeable_companies(conn, body.platform, company_name)
    if not targets:
        return {"message": "No scrapeable companies found", "results": []}

    results = asyncio.run(_run_scrape(targets, conn))

    summaries = []
    for r in results:
        log_scrape(
            conn,
            company_id=_find_company_id(conn, r.company_name),
            platform=r.platform,
            jobs_found=r.jobs_found,
            jobs_new=r.jobs_new,
            errors="; ".join(r.errors) if r.errors else None,
            status="error" if r.errors else "completed",
        )
        summaries.append({
            "company": r.company_name,
            "platform": r.platform,
            "jobs_found": r.jobs_found,
            "jobs_new": r.jobs_new,
            "errors": r.errors,
        })

    total_new = sum(r.jobs_new for r in results)
    return {"message": f"Scrape complete. {total_new} new jobs found.", "results": summaries}


@router.get("/status")
def scrape_status(conn: sqlite3.Connection = Depends(get_db)):
    history = get_scrape_history(conn, limit=20)
    return {"history": history}


def _find_company_id(conn: sqlite3.Connection, company_name: str) -> int | None:
    """Look up company id by name."""
    row = conn.execute(
        "SELECT id FROM companies WHERE LOWER(name) = LOWER(?)", (company_name,)
    ).fetchone()
    return row["id"] if row else None
