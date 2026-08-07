"""Shared mutation services used by JSON and HTMX routes."""

from __future__ import annotations

import sqlite3

from core.company_discovery import (
    add_or_reactivate_and_enqueue,
    bulk_enqueue_discovery,
    enqueue_discovery,
    normalize_career_url,
    pause_company,
)
from core.db import (
    get_company_by_id,
    get_job,
    transaction,
    update_company,
    update_job_status,
)
from core.registry_sync import enqueue_registry_change
from core.scrape_queue import enqueue_scrape_request
from features.resume_tailor import tailor_resume


EDITABLE_ATS_PLATFORMS = {
    "greenhouse", "lever", "workday", "ashby", "custom", "other", "unknown"
}


class ApplicationConfirmationRequired(ValueError):
    """An approved profile makes the explicit submission workflow authoritative."""


def connection_path(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("PRAGMA database_list").fetchone()
    return row[2] if row and row[2] else None


def validate_http_url(value: str | None) -> str | None:
    clean = (value or "").strip()
    if not clean:
        return None
    try:
        return normalize_career_url(clean)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc


def add_or_reactivate_company(conn, name: str) -> tuple[int, str]:
    result = add_or_reactivate_and_enqueue(conn, name)
    return int(result["company_id"]), str(result["action"])


def add_company_and_discover(conn, name: str) -> dict:
    return add_or_reactivate_and_enqueue(conn, name)


def soft_remove_company(conn, company_id: int) -> None:
    pause_company(conn, company_id)


def edit_company(
    conn,
    company_id: int,
    *,
    ats_platform: str | None,
    ats_slug: str | None,
    career_page_url: str | None,
    notes: str | None,
) -> list[str]:
    if not get_company_by_id(conn, company_id):
        raise ValueError("Company not found")
    platform = (ats_platform or "").strip().lower() or None
    if platform and platform not in EDITABLE_ATS_PLATFORMS:
        raise ValueError("Unsupported ATS platform")
    board_id = (ats_slug or "").strip() or None
    url = validate_http_url(career_page_url)
    with transaction(conn):
        company = get_company_by_id(conn, company_id)
        clean_notes = (notes or "").strip() or None
        changed: list[str] = []
        if clean_notes != company["notes"]:
            update_company(conn, company_id, notes=clean_notes)
            enqueue_registry_change(
                conn, company_id=company_id, change_kind="company_metadata_changed"
            )
            changed.append("notes")
        if platform or board_id or (url and url != company["career_page_url"]):
            enqueue_discovery(
                conn, company_id, career_page_url=url, platform_hint=platform,
                board_id=board_id, trigger="user_input", explicit=True,
            )
            changed.extend(["career_page_url", "platform_hint", "board_id"])
    return changed


def change_job_status(conn, job_id: int, status: str) -> dict:
    job = get_job(conn, job_id)
    if not job:
        raise ValueError("Job not found")
    if status == "applied" and job["status"] != "applied":
        confirmed = conn.execute(
            "SELECT 1 FROM application_submissions WHERE job_id=?", (job_id,)
        ).fetchone()
        if confirmed is None:
            raise ApplicationConfirmationRequired(
                "Applied status requires explicit confirmation that you personally submitted the employer form in the Reviewed autofill panel"
            )
    update_job_status(conn, job_id, status)
    return dict(get_job(conn, job_id))


def classify_one(conn, company_id: int) -> dict:
    company = get_company_by_id(conn, company_id)
    if not company:
        raise ValueError("Company not found")
    with transaction(conn):
        run_id, queued = enqueue_discovery(
            conn, company_id, trigger="legacy_classify", explicit=True
        )
    return {"company_id": company_id, "run_id": run_id, "queued": queued, "deprecated": True}


def classify_watchlist(conn, *, force: bool = False) -> dict:
    return bulk_enqueue_discovery(conn, include_unsupported=force)


def submit_discovery(conn, company_id: int, **kwargs) -> dict:
    with transaction(conn):
        run_id, queued = enqueue_discovery(conn, company_id, **kwargs)
    return {"company_id": company_id, "run_id": run_id, "queued": queued}


async def scrape_targets(
    conn,
    *,
    platform: str | None = None,
    company_id: int | None = None,
) -> dict:
    queued = enqueue_scrape_request(
        conn,
        trigger="manual_company" if company_id is not None else "manual_all",
        platform=platform,
        company_id=company_id,
    )
    request = queued.request
    return {
        "request": request,
        "queued_count": int(request["owned_count"]),
        "coalesced_count": int(request["coalesced_count"]),
        "created": queued.created,
        "message": request["message"],
    }


def tailor_for_job(conn, job_id: int, resume_path: str, settings):
    if not get_job(conn, job_id):
        raise ValueError("Job not found")
    return tailor_resume(
        resume_path,
        str(job_id),
        config=settings,
        db_path=connection_path(conn) or settings.db_path,
    )
