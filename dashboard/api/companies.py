"""Validated JSON company and asynchronous discovery APIs."""

from __future__ import annotations

import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response, status
from pydantic import BaseModel, Field, field_validator

from core.company_discovery import (
    DiscoveryConflictError,
    bulk_enqueue_discovery,
    cancel_discovery,
    companies_with_discovery,
    discovery_summary,
    get_discovery,
    resolve_proposed_target,
)
from core.db import get_company_by_id
from core.http_safety import UnsafeURLError, validate_url_syntax
from core.registry_sync import retry_registry_sync, registry_sync_status
from dashboard.deps import get_db
from dashboard.services import (
    add_company_and_discover,
    classify_one,
    classify_watchlist,
    edit_company,
    soft_remove_company,
    submit_discovery,
)


router = APIRouter(prefix="/api/companies", tags=["companies"])


def _notify(request: Request) -> None:
    discovery_worker = getattr(request.app.state, "discovery_worker", None)
    if discovery_worker:
        discovery_worker.notify()
    automation_worker = getattr(request.app.state, "automation_worker", None)
    if automation_worker:
        automation_worker.notify()


class CompanyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)

    @field_validator("name")
    @classmethod
    def trim_name(cls, value: str) -> str:
        clean = " ".join(value.split())
        if not clean:
            raise ValueError("Company name cannot be empty")
        return clean


class CompanyUpdate(BaseModel):
    ats_platform: str | None = None
    ats_slug: str | None = Field(None, max_length=100)
    career_page_url: str | None = Field(None, max_length=2048)
    notes: str | None = Field(None, max_length=4000)

    @field_validator("career_page_url")
    @classmethod
    def safe_url(cls, value: str | None) -> str | None:
        return validate_url_syntax(value) if value else None


class DiscoveryRequest(BaseModel):
    career_page_url: str | None = Field(None, max_length=2048)
    platform_hint: str | None = Field(None, max_length=40)
    board_id: str | None = Field(None, max_length=100)
    mode: Literal["discover", "retry", "reverify"] = "discover"
    retry: bool = False
    reverify: bool = False

    @field_validator("career_page_url")
    @classmethod
    def safe_discovery_url(cls, value: str | None) -> str | None:
        return validate_url_syntax(value) if value else None


class BulkDiscoveryRequest(BaseModel):
    include_unsupported: bool = False


class ResolutionRequest(BaseModel):
    action: Literal["use_candidate", "keep_current"]


class ClassifyAllRequest(BaseModel):
    force: bool = False


@router.get("")
def list_companies(
    watchlist_only: bool = False, conn: sqlite3.Connection = Depends(get_db)
):
    companies = companies_with_discovery(conn, watchlist_only=watchlist_only)
    return {"companies": companies, "total": len(companies)}


@router.get("/discovery/summary")
def discovery_summary_route(conn: sqlite3.Connection = Depends(get_db)):
    return discovery_summary(conn)


@router.post("/discovery/bulk", status_code=status.HTTP_202_ACCEPTED)
def bulk_discovery_route(
    body: BulkDiscoveryRequest,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
):
    result = bulk_enqueue_discovery(
        conn, include_unsupported=body.include_unsupported
    )
    _notify(request)
    return result


@router.get("/classification-report")
def classification_report(conn: sqlite3.Connection = Depends(get_db)):
    return {"deprecated": True, **discovery_summary(conn)}


@router.post("/registry-sync/retry", status_code=status.HTTP_202_ACCEPTED)
def retry_registry_sync_route(
    request: Request, conn: sqlite3.Connection = Depends(get_db)
):
    retry_registry_sync(conn)
    _notify(request)
    return registry_sync_status(conn)


@router.post("/classify-all", status_code=status.HTTP_202_ACCEPTED)
def classify_all_route(
    body: ClassifyAllRequest,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
):
    result = classify_watchlist(conn, force=body.force)
    _notify(request)
    return {"deprecated": True, "classified": result["queued"], **result}


@router.post("")
def add_company_route(
    body: CompanyCreate,
    request: Request,
    response: Response,
    conn: sqlite3.Connection = Depends(get_db),
):
    result = add_company_and_discover(conn, body.name)
    response.status_code = (
        status.HTTP_202_ACCEPTED
        if result["action"] in {"added", "reactivated"} and result["queued"]
        else status.HTTP_200_OK
    )
    _notify(request)
    return {**result, "discovery": get_discovery(conn, result["company_id"])}


@router.get("/{company_id}")
def get_single_company(
    company_id: int = Path(gt=0), conn: sqlite3.Connection = Depends(get_db)
):
    row = get_company_by_id(conn, company_id)
    if not row:
        raise HTTPException(status_code=404, detail="Company not found")
    company = next(
        item for item in companies_with_discovery(conn)
        if int(item["id"]) == company_id
    )
    return company


@router.delete("/{company_id}")
def remove_company(
    company_id: int = Path(gt=0), conn: sqlite3.Connection = Depends(get_db)
):
    try:
        soft_remove_company(conn, company_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"id": company_id, "paused": True}


@router.patch("/{company_id}", status_code=status.HTTP_202_ACCEPTED)
def update_company_route(
    body: CompanyUpdate,
    company_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
):
    current = get_company_by_id(conn, company_id)
    if not current:
        raise HTTPException(status_code=404, detail="Company not found")
    values = body.model_dump()
    supplied = body.model_fields_set
    try:
        updated = edit_company(
            conn, company_id,
            ats_platform=values["ats_platform"] if "ats_platform" in supplied else None,
            ats_slug=values["ats_slug"] if "ats_slug" in supplied else None,
            career_page_url=values["career_page_url"] if "career_page_url" in supplied else None,
            notes=values["notes"] if "notes" in supplied else current["notes"],
        )
    except (ValueError, UnsafeURLError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _notify(request)
    return {"id": company_id, "updated": updated, "discovery": get_discovery(conn, company_id)}


@router.post("/{company_id}/discovery", status_code=status.HTTP_202_ACCEPTED)
def submit_discovery_route(
    body: DiscoveryRequest,
    company_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
):
    trigger = "retry" if body.retry or body.mode == "retry" else (
        "reverify" if body.reverify or body.mode == "reverify" else "user_input"
    )
    try:
        result = submit_discovery(
            conn, company_id, career_page_url=body.career_page_url,
            platform_hint=body.platform_hint, board_id=body.board_id,
            trigger=trigger, explicit=trigger in {"retry", "reverify"},
        )
    except ValueError as exc:
        code = 404 if str(exc) == "Company not found" else 422
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    _notify(request)
    return {**result, "discovery": get_discovery(conn, company_id)}


@router.get("/{company_id}/discovery")
def get_discovery_route(
    company_id: int,
    page: int = 1,
    per_page: int = 20,
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        return get_discovery(
            conn, company_id, history_page=max(page, 1),
            per_page=min(max(per_page, 1), 100),
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{company_id}/discovery/cancel")
def cancel_discovery_route(
    company_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        result = cancel_discovery(conn, company_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    _notify(request)
    return result


@router.post("/{company_id}/discovery/resolve", status_code=status.HTTP_202_ACCEPTED)
def resolve_discovery_route(
    body: ResolutionRequest,
    company_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        result = resolve_proposed_target(conn, company_id, body.action)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except DiscoveryConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _notify(request)
    return result


@router.post("/{company_id}/classify", status_code=status.HTTP_202_ACCEPTED)
def classify_single(
    company_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        result = classify_one(conn, company_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    _notify(request)
    return result
