"""
Dashboard — FastAPI web server.

Serves JSON API routes and Jinja2 HTML pages for the Jobify dashboard.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from core.db import init_db

_DASHBOARD_DIR = Path(__file__).resolve().parent


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Jobify", version="0.5.0", lifespan=lifespan)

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
from dashboard.pages import page_router  # noqa: E402

app.include_router(api_router)
app.include_router(page_router)
