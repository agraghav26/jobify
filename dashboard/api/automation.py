"""Automation schedule, health, and Run-now APIs."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from core.scheduling import (
    ScheduleConflictError,
    automation_summary,
    get_schedule,
    update_schedule,
)
from core.scrape_queue import enqueue_scrape_request
from dashboard.deps import get_db


router = APIRouter(prefix="/api/automation", tags=["automation"])


class SchedulePatch(BaseModel):
    revision: int = Field(ge=0)
    enabled: bool | None = None
    interval_minutes: int | None = None
    timezone: str | None = None


@router.get("/summary")
def summary(conn: sqlite3.Connection = Depends(get_db)):
    return automation_summary(conn)


@router.get("/schedule")
def schedule(conn: sqlite3.Connection = Depends(get_db)):
    return {"schedule": get_schedule(conn)}


@router.patch("/schedule")
def patch_schedule(
    body: SchedulePatch, request: Request,
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        value = update_schedule(
            conn, revision=body.revision, enabled=body.enabled,
            interval_minutes=body.interval_minutes, timezone_name=body.timezone,
        )
        worker = getattr(request.app.state, "automation_worker", None)
        if worker:
            worker.notify()
        return {"schedule": value}
    except ScheduleConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/run-now", status_code=202)
def run_now(
    request: Request, response: Response,
    conn: sqlite3.Connection = Depends(get_db),
):
    result = enqueue_scrape_request(conn, trigger="run_now")
    worker = getattr(request.app.state, "automation_worker", None)
    if worker:
        worker.notify()
    if not result.created or result.request["status"] == "succeeded":
        response.status_code = 200
    return {
        "request": result.request,
        "queued_count": int(result.request["owned_count"]),
        "coalesced_count": int(result.request["coalesced_count"]),
    }
