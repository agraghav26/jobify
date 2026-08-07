"""HTML-only HTMX actions. JSON APIs never get swapped into page containers."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Form, Path, Query, Request

from core.ai_client import AICallError, AINotConfiguredError
from core.company_discovery import (
    DiscoveryConflictError,
    cancel_discovery,
    companies_with_discovery,
    discovery_summary,
    get_discovery,
    resolve_proposed_target,
)
from dashboard.deps import get_config, get_db
from dashboard.job_listing import build_job_listing_context
from dashboard.services import (
    add_company_and_discover,
    change_job_status,
    classify_one,
    classify_watchlist,
    edit_company,
    scrape_targets,
    soft_remove_company,
    submit_discovery,
    tailor_for_job,
)
from core.registry_sync import retry_registry_sync
from core.scheduling import ScheduleConflictError, automation_summary, update_schedule
from core.scrape_queue import (
    ScrapeQueueConflict,
    ScrapeRequestNotFound,
    cancel_request,
    enqueue_scrape_request,
    retry_request,
    serialize_request,
)
from notifications.service import (
    NotificationConflict,
    NotificationNotFound,
    list_notifications,
    mark_all_read,
    mark_read,
    notification_summary,
    retry_delivery,
)
from autofill.submissions import get_application_submission


action_router = APIRouter(prefix="/actions", tags=["html-actions"])


def _templates():
    from dashboard.app import templates
    return templates


def _feedback(
    request: Request,
    message: str,
    *,
    kind: str = "success",
    status_code: int = 200,
):
    return _templates().TemplateResponse(
        request,
        "partials/feedback.html",
        {"message": message, "kind": kind},
        status_code=status_code,
    )


def _company_result(request: Request, conn, message: str, *, kind: str = "success", company_id: int | None = None):
    referer = request.headers.get("referer", "")
    include_panel = bool(company_id and "/companies/" in referer)
    return _templates().TemplateResponse(
        request, "partials/company_onboarding_result.html", {
            "message": message, "kind": kind,
            "companies": companies_with_discovery(conn),
            "discovery_summary": discovery_summary(conn),
            "discovery": get_discovery(conn, company_id) if company_id else None,
            "include_discovery_panel": include_panel,
            "include_company_list": not include_panel,
        },
    )


def _notify(request: Request) -> None:
    worker = getattr(request.app.state, "discovery_worker", None)
    if worker:
        worker.notify()
    automation_worker = getattr(request.app.state, "automation_worker", None)
    if automation_worker:
        automation_worker.notify()


@action_router.post("/jobs/{job_id}/status")
def status_action(
    request: Request,
    status: str = Form(...),
    job_id: int = Path(gt=0),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        job = change_job_status(conn, job_id, status)
    except ValueError as exc:
        return _feedback(request, str(exc), kind="error")
    return _templates().TemplateResponse(
        request,
        "partials/status_controls.html",
        {
            "job": job,
            "application_submission": get_application_submission(conn, job_id),
        },
    )


@action_router.get("/jobs/filter")
def filter_jobs_action(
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
    """Return only live job results; the filter form stays mounted and focused."""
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
        return _templates().TemplateResponse(
            request,
            "partials/filter_message.html",
            {"message": str(exc), "kind": "error"},
            headers={"HX-Retarget": "#filter-feedback", "HX-Reswap": "innerHTML"},
        )
    return _templates().TemplateResponse(
        request,
        "partials/jobs_results_response.html",
        context,
        headers={"HX-Push-Url": context["canonical_url"]},
    )


@action_router.post("/jobs/{job_id}/tailor")
def tailor_action(
    request: Request,
    resume_path: str = Form(...),
    job_id: int = Path(gt=0),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        result = tailor_for_job(conn, job_id, resume_path.strip(), get_config())
    except AINotConfiguredError as exc:
        return _feedback(request, str(exc), kind="error")
    except AICallError as exc:
        return _feedback(request, str(exc), kind="error")
    except (FileNotFoundError, ValueError, OSError) as exc:
        return _feedback(request, str(exc), kind="error")
    return _templates().TemplateResponse(
        request, "partials/tailor_result.html", {"result": result}
    )


@action_router.post("/companies")
def add_company_action(
    request: Request,
    name: str = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        result = add_company_and_discover(conn, name)
    except ValueError as exc:
        return _feedback(request, str(exc), kind="error")
    action = result["action"]
    wording = "reactivated and queued" if action == "reactivated" else (
        "already active; existing discovery retained" if action == "existing"
        else "added and queued for discovery"
    )
    _notify(request)
    return _company_result(
        request, conn, f"{name.strip()} {wording}.", company_id=result["company_id"]
    )


@action_router.post("/companies/{company_id}/remove")
def remove_company_action(
    request: Request,
    company_id: int = Path(gt=0),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        soft_remove_company(conn, company_id)
    except ValueError as exc:
        return _feedback(request, str(exc), kind="error")
    return _company_result(request, conn, "Company paused; its jobs and discovery history were preserved.")


@action_router.post("/companies/{company_id}/edit")
def edit_company_action(
    request: Request,
    ats_platform: str = Form(""),
    ats_slug: str = Form(""),
    career_page_url: str = Form(""),
    notes: str = Form(""),
    company_id: int = Path(gt=0),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        updated = edit_company(
            conn, company_id, ats_platform=ats_platform, ats_slug=ats_slug,
            career_page_url=career_page_url, notes=notes,
        )
    except ValueError as exc:
        return _feedback(request, str(exc), kind="error")
    queued = "platform_hint" in updated
    if queued:
        _notify(request)
    return _company_result(
        request, conn,
        "Discovery input saved and verification queued." if queued else "Company notes saved.",
        company_id=company_id,
    )


@action_router.post("/companies/{company_id}/classify")
def classify_company_action(
    request: Request,
    company_id: int = Path(gt=0),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        classify_one(conn, company_id)
    except (ValueError, OSError) as exc:
        return _feedback(request, str(exc), kind="error")
    _notify(request)
    return _company_result(
        request, conn, "Discovery queued. Existing verified evidence remains protected.",
        company_id=company_id,
    )


@action_router.post("/companies/classify-all")
def classify_all_action(
    request: Request,
    force: bool = Form(False),
    conn: sqlite3.Connection = Depends(get_db),
):
    results = classify_watchlist(conn, force=force)
    _notify(request)
    message = (
        "All active companies are already resolved; 0 discovery runs queued."
        if results["queued"] == 0
        else f"Queued {results['queued']} discovery runs."
    )
    return _company_result(request, conn, message)


@action_router.post("/companies/{company_id}/discovery")
def discovery_input_action(
    request: Request,
    company_id: int = Path(gt=0),
    career_page_url: str = Form(""),
    platform_hint: str = Form(""),
    board_id: str = Form(""),
    mode: str = Form("discover"),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        submit_discovery(
            conn, company_id,
            career_page_url=career_page_url.strip() or None,
            platform_hint=platform_hint.strip() or None,
            board_id=board_id.strip() or None,
            trigger="reverify" if mode == "reverify" else (
                "retry" if mode == "retry" else "user_input"
            ),
            explicit=mode in {"retry", "reverify"},
        )
    except ValueError as exc:
        return _feedback(request, str(exc), kind="error")
    _notify(request)
    return _company_result(request, conn, "Discovery queued.", company_id=company_id)


@action_router.get("/companies/{company_id}/discovery")
def discovery_panel_action(
    request: Request,
    company_id: int = Path(gt=0),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        detail = get_discovery(conn, company_id)
    except ValueError as exc:
        return _feedback(request, str(exc), kind="error")
    return _templates().TemplateResponse(
        request, "partials/company_discovery_panel.html", {"discovery": detail}
    )


@action_router.post("/companies/{company_id}/discovery/cancel")
def cancel_discovery_action(
    request: Request,
    company_id: int = Path(gt=0),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        cancel_discovery(conn, company_id)
    except ValueError as exc:
        return _feedback(request, str(exc), kind="error")
    _notify(request)
    return _company_result(request, conn, "Discovery cancellation requested.", company_id=company_id)


@action_router.post("/companies/{company_id}/discovery/resolve")
def resolve_discovery_action(
    request: Request,
    company_id: int = Path(gt=0),
    action: str = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        resolve_proposed_target(conn, company_id, action)
    except (ValueError, DiscoveryConflictError) as exc:
        return _feedback(request, str(exc), kind="error")
    _notify(request)
    message = "Final verification queued." if action == "use_candidate" else "Current Board ID retained."
    return _company_result(request, conn, message, company_id=company_id)


@action_router.post("/companies/registry-sync/retry")
def retry_registry_sync_action(
    request: Request, conn: sqlite3.Connection = Depends(get_db)
):
    retry_registry_sync(conn)
    _notify(request)
    return _company_result(request, conn, "Registry synchronization retry queued.")


@action_router.post("/scrape")
async def scrape_action(
    request: Request,
    platform: str = Form(""),
    company_id: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        parsed_company_id = int(company_id) if company_id.strip() else None
        result = await scrape_targets(
            conn, platform=platform.strip() or None, company_id=parsed_company_id
        )
    except (ValueError, OSError, RuntimeError) as exc:
        return _feedback(request, str(exc), kind="error")
    _notify(request)
    result["request_data"] = result["request"]
    result["automation"] = automation_summary(conn)
    result["notification_summary"] = notification_summary(conn)
    return _templates().TemplateResponse(
        request, "partials/scrape_request_panel.html", result
    )


@action_router.get("/scrape/requests/{request_id}")
def scrape_request_panel_action(
    request: Request,
    request_id: str,
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        value = serialize_request(conn, request_id)
    except ScrapeRequestNotFound as exc:
        return _feedback(request, str(exc), kind="error")
    return _templates().TemplateResponse(request, "partials/scrape_request_panel.html", {
        "request_data": value,
        "request": value,
        "automation": automation_summary(conn),
        "notification_summary": notification_summary(conn),
    })


@action_router.post("/scrape/requests/{request_id}/cancel")
def scrape_request_cancel_action(
    request: Request,
    request_id: str,
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        value = cancel_request(conn, request_id)
    except ScrapeRequestNotFound as exc:
        return _feedback(request, str(exc), kind="error")
    _notify(request)
    return _templates().TemplateResponse(request, "partials/scrape_request_panel.html", {
        "request_data": value, "request": value,
        "automation": automation_summary(conn),
        "notification_summary": notification_summary(conn),
    })


@action_router.post("/scrape/requests/{request_id}/retry")
def scrape_request_retry_action(
    request: Request,
    request_id: str,
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        result = retry_request(conn, request_id)
    except (ScrapeRequestNotFound, ScrapeQueueConflict) as exc:
        return _feedback(request, str(exc), kind="error")
    _notify(request)
    return _templates().TemplateResponse(request, "partials/scrape_request_panel.html", {
        "request_data": result.request, "request": result.request,
        "automation": automation_summary(conn),
        "notification_summary": notification_summary(conn),
    })


@action_router.post("/automation/schedule")
def schedule_action(
    request: Request,
    revision: int = Form(...),
    enabled: str = Form(...),
    interval_minutes: int = Form(...),
    timezone: str = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        update_schedule(
            conn, revision=revision, enabled=enabled == "true",
            interval_minutes=interval_minutes, timezone_name=timezone,
        )
    except (ValueError, ScheduleConflictError) as exc:
        return _feedback(request, str(exc), kind="error")
    _notify(request)
    return _templates().TemplateResponse(request, "partials/schedule_controls.html", {
        "automation": automation_summary(conn),
    })


@action_router.post("/automation/run-now")
def automation_run_now_action(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
):
    result = enqueue_scrape_request(conn, trigger="run_now")
    _notify(request)
    return _templates().TemplateResponse(request, "partials/scrape_request_panel.html", {
        "request_data": result.request, "request": result.request,
        "automation": automation_summary(conn),
        "notification_summary": notification_summary(conn),
    })


@action_router.get("/automation/summary")
def automation_summary_action(
    request: Request, conn: sqlite3.Connection = Depends(get_db)
):
    return _templates().TemplateResponse(request, "partials/automation_summary.html", {
        "automation": automation_summary(conn),
    })


@action_router.post("/notifications/{notification_id}/read")
def notification_read_action(
    request: Request,
    notification_id: int,
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        mark_read(conn, notification_id)
    except NotificationNotFound as exc:
        return _feedback(request, str(exc), kind="error")
    return _templates().TemplateResponse(request, "partials/notification_list.html", {
        "notifications": list_notifications(conn, limit=100),
        "notification_summary": notification_summary(conn),
    })


@action_router.post("/notifications/read-all")
def notifications_read_all_action(
    request: Request, conn: sqlite3.Connection = Depends(get_db)
):
    mark_all_read(conn)
    return _templates().TemplateResponse(request, "partials/notification_list.html", {
        "notifications": list_notifications(conn, limit=100),
        "notification_summary": notification_summary(conn),
    })


@action_router.get("/notifications/badge")
def notification_badge_action(
    request: Request, conn: sqlite3.Connection = Depends(get_db)
):
    return _templates().TemplateResponse(request, "partials/notification_badge.html", {
        "notification_summary": notification_summary(conn),
        "badge_static": True,
    })


@action_router.post("/notifications/deliveries/{delivery_id}/retry")
def notification_delivery_retry_action(
    request: Request,
    delivery_id: str,
    confirm_possible_duplicate: bool = Form(False),
    conn: sqlite3.Connection = Depends(get_db),
):
    try:
        retry_delivery(
            conn, delivery_id,
            confirm_possible_duplicate=confirm_possible_duplicate,
        )
    except (NotificationNotFound, NotificationConflict) as exc:
        return _feedback(request, str(exc), kind="error")
    _notify(request)
    return _feedback(request, "Telegram delivery retry queued.")
