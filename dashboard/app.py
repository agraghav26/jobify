"""
Dashboard — FastAPI web server.

Serves JSON API routes and Jinja2 HTML pages for the Jobify dashboard.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from core.config import get_settings
from core.company_discovery_worker import CompanyDiscoveryWorker
from core.scheduling_worker import SchedulingWorkerThread
from core.db import get_connection, init_db
from core.logger import configure_from_settings
from dashboard.security import DashboardSecurityMiddleware
from autofill.documents import recover_document_imports

_DASHBOARD_DIR = Path(__file__).resolve().parent


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_from_settings(
        settings, enable_file="PYTEST_CURRENT_TEST" not in os.environ
    )
    # Test/embedded callers that provide their own database dependency have
    # already initialized that isolated database and must not touch the default.
    from dashboard.deps import get_db
    worker = None
    automation_worker = None
    if get_db not in app.dependency_overrides:
        init_db(settings.db_path, backup_dir=settings.backup_dir)
        recovery_conn = get_connection(settings.db_path)
        try:
            if recovery_conn.execute(
                """SELECT COUNT(*) FROM application_document_versions
                   WHERE import_state='staging'"""
            ).fetchone()[0]:
                recover_document_imports(
                    recovery_conn, storage_dir=settings.application_documents_dir
                )
        finally:
            recovery_conn.close()
        worker = CompanyDiscoveryWorker(
            db_path=settings.db_path,
            registry_path=settings.registry_path,
            backup_dir=settings.backup_dir,
            settings=settings,
        )
        await worker.start()
        if settings.automation_worker_enabled:
            automation_worker = SchedulingWorkerThread(
                db_path=settings.db_path, settings=settings
            )
            automation_worker.start()
    app.state.discovery_worker = worker
    app.state.automation_worker = automation_worker
    try:
        yield
    finally:
        if automation_worker:
            await automation_worker.stop()
        if worker:
            await worker.stop()


_settings_at_import = get_settings()
app = FastAPI(
    title="Jobify",
    version="0.5.5",
    lifespan=lifespan,
    docs_url="/docs" if _settings_at_import.dashboard_developer_docs_enabled else None,
    redoc_url="/redoc" if _settings_at_import.dashboard_developer_docs_enabled else None,
    openapi_url=(
        "/openapi.json" if _settings_at_import.dashboard_developer_docs_enabled else None
    ),
)
app.add_middleware(DashboardSecurityMiddleware)

# Static files
app.mount("/static", StaticFiles(directory=str(_DASHBOARD_DIR / "static")), name="static")

# Jinja2 templates
templates = Jinja2Templates(directory=str(_DASHBOARD_DIR / "templates"))


# ---------------------------------------------------------------------------
# Custom Jinja2 filters
# ---------------------------------------------------------------------------

def _timeago(value: str | None) -> str:
    """Convert an ISO 8601 timestamp to a human-readable relative time."""
    if not value:
        return "never"
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        diff = now - dt
        seconds = int(diff.total_seconds())
        if seconds < 60:
            return "just now"
        minutes = seconds // 60
        if minutes < 60:
            return f"{minutes}m ago"
        hours = minutes // 60
        if hours < 24:
            return f"{hours}h ago"
        days = hours // 24
        if days < 30:
            return f"{days}d ago"
        return dt.strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return str(value)


def _format_number(value: int | float | None) -> str:
    """Format a number with commas."""
    if value is None:
        return "0"
    return f"{int(value):,}"


templates.env.filters["timeago"] = _timeago
templates.env.filters["format_number"] = _format_number


# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------

from dashboard.api import api_router  # noqa: E402
from dashboard.actions import action_router  # noqa: E402
from dashboard.pages import page_router  # noqa: E402

app.include_router(api_router)
app.include_router(action_router)
app.include_router(page_router)
