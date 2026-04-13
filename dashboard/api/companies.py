"""Company API routes."""

from __future__ import annotations

import asyncio
import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from core.db import (
    get_companies_with_stats,
    get_company_by_id,
    get_company_by_name,
    update_company,
)
from dashboard.deps import get_db

router = APIRouter(prefix="/api/companies", tags=["companies"])


class CompanyCreate(BaseModel):
    name: str


class CompanyUpdate(BaseModel):
    ats_platform: str | None = None
    ats_slug: str | None = None
    career_page_url: str | None = None
    notes: str | None = None


@router.get("")
def list_companies(
    watchlist_only: bool = False,
    conn: sqlite3.Connection = Depends(get_db),
):
    companies = get_companies_with_stats(conn, watchlist_only=watchlist_only)
    return {"companies": companies, "total": len(companies)}


@router.get("/{company_id}")
def get_single_company(company_id: int, conn: sqlite3.Connection = Depends(get_db)):
    row = get_company_by_id(conn, company_id)
    if not row:
        raise HTTPException(status_code=404, detail="Company not found")
    return dict(row)


@router.post("")
def add_company_route(body: CompanyCreate, conn: sqlite3.Connection = Depends(get_db)):
    from tools.company_sync import add_single_company

    existing = get_company_by_name(conn, body.name)
    if existing:
        raise HTTPException(status_code=409, detail=f"Company '{body.name}' already exists")

    company_id = add_single_company(conn, body.name)
    return {"id": company_id, "name": body.name}


@router.delete("/{company_id}")
def remove_company(company_id: int, conn: sqlite3.Connection = Depends(get_db)):
    row = get_company_by_id(conn, company_id)
    if not row:
        raise HTTPException(status_code=404, detail="Company not found")
    update_company(conn, company_id, is_watchlist=0)
    return {"id": company_id, "removed": True}


@router.patch("/{company_id}")
def update_company_route(
    company_id: int, body: CompanyUpdate,
    conn: sqlite3.Connection = Depends(get_db),
):
    row = get_company_by_id(conn, company_id)
    if not row:
        raise HTTPException(status_code=404, detail="Company not found")
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")
    update_company(conn, company_id, **updates)
    return {"id": company_id, "updated": list(updates.keys())}


@router.post("/{company_id}/classify")
def classify_single(company_id: int, conn: sqlite3.Connection = Depends(get_db)):
    from tools.ats_classifier import classify_company

    import httpx

    row = get_company_by_id(conn, company_id)
    if not row:
        raise HTTPException(status_code=404, detail="Company not found")

    async def _run():
        sem = asyncio.Semaphore(1)
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            return await classify_company(client, row["name"], None, sem)

    result = asyncio.run(_run())
    if result.ats_platform:
        update_company(conn, company_id,
                       ats_platform=result.ats_platform,
                       ats_slug=result.ats_slug,
                       career_page_url=result.career_page_url)

    return {
        "company_name": result.company_name,
        "ats_platform": result.ats_platform,
        "ats_slug": result.ats_slug,
        "career_page_url": result.career_page_url,
        "detection_method": result.detection_method,
    }


@router.post("/classify-all")
def classify_all_route(conn: sqlite3.Connection = Depends(get_db)):
    from tools.ats_classifier import get_classification_report

    report = get_classification_report(conn)
    return report
