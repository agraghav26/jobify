"""In-app notification inbox and operator delivery controls."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from dashboard.deps import get_db
from notifications.service import (
    NotificationConflict,
    NotificationNotFound,
    list_notifications,
    mark_all_read,
    mark_read,
    notification_summary,
    retry_delivery,
)


router = APIRouter(prefix="/api/notifications", tags=["notifications"])


class DeliveryRetry(BaseModel):
    confirm_possible_duplicate: bool = False


@router.get("")
def notifications(
    unread_only: bool = False,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    conn: sqlite3.Connection = Depends(get_db),
):
    return {
        "notifications": list_notifications(
            conn, unread_only=unread_only, limit=limit, offset=offset
        )
    }


@router.get("/summary")
def summary(conn: sqlite3.Connection = Depends(get_db)):
    return notification_summary(conn)


@router.post("/{notification_id}/read")
def read(notification_id: int, conn: sqlite3.Connection = Depends(get_db)):
    try:
        return {"notification": mark_read(conn, notification_id)}
    except NotificationNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/read-all")
def read_all(conn: sqlite3.Connection = Depends(get_db)):
    return {"updated": mark_all_read(conn)}


@router.post("/deliveries/{delivery_id}/retry")
def retry(
    delivery_id: str,
    body: DeliveryRetry,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        value = retry_delivery(
            conn, delivery_id,
            confirm_possible_duplicate=body.confirm_possible_duplicate,
        )
    except NotificationNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except NotificationConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    worker = getattr(request.app.state, "automation_worker", None)
    if worker:
        worker.notify()
    return {"delivery": value}
