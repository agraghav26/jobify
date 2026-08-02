"""Validated durable manual-scrape APIs."""

from __future__ import annotations

import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from core.db import get_scrape_history
from core.scrape_queue import (
    ScrapeQueueConflict,
    ScrapeRequestNotFound,
    cancel_request,
    enqueue_scrape_request,
    list_requests,
    retry_request,
    serialize_request,
)
from dashboard.deps import get_db


router = APIRouter(prefix="/api/scrape", tags=["scraper"])


class ScrapeRequest(BaseModel):
    platform: Literal["greenhouse", "lever"] | None = None
    company_id: int | None = Field(None, gt=0)


def _wake(request: Request) -> None:
    worker = getattr(request.app.state, "automation_worker", None)
    if worker:
        worker.notify()


@router.post("")
def trigger_scrape(
    body: ScrapeRequest,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        result = enqueue_scrape_request(
            conn,
            trigger="manual_company" if body.company_id is not None else "manual_all",
            platform=body.platform,
            company_id=body.company_id,
            idempotency_key=idempotency_key,
        )
    except ScrapeQueueConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ScrapeRequestNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _wake(request)
    response.status_code = (
        202 if result.created and result.request["status"] != "succeeded" else 200
    )
    return {
        "request": result.request,
        "queued_count": int(result.request["owned_count"]),
        "coalesced_count": int(result.request["coalesced_count"]),
    }


@router.get("/requests")
def request_history(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    conn: sqlite3.Connection = Depends(get_db),
):
    return {"requests": list_requests(conn, limit=limit, offset=offset)}


@router.get("/requests/{request_id}")
def request_detail(request_id: str, conn: sqlite3.Connection = Depends(get_db)):
    try:
        return {"request": serialize_request(conn, request_id)}
    except ScrapeRequestNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/requests/{request_id}/cancel")
def request_cancel(
    request_id: str, request: Request,
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        result = cancel_request(conn, request_id)
    except ScrapeRequestNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    _wake(request)
    return {"request": result}


@router.post("/requests/{request_id}/retry")
def request_retry(
    request_id: str, request: Request, response: Response,
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        result = retry_request(conn, request_id)
    except ScrapeRequestNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ScrapeQueueConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _wake(request)
    response.status_code = 202 if result.request["status"] != "succeeded" else 200
    return {"request": result.request}


@router.get("/status")
def scrape_status(conn: sqlite3.Connection = Depends(get_db)):
    return {"history": get_scrape_history(conn, limit=20)}
