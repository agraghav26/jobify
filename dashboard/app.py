"""
Dashboard — FastAPI web server.

Phase 1: minimal stub that returns a placeholder page.
Real dashboard with Jinja2 templates + Tailwind built in Phase 5.
"""

from fastapi import FastAPI

app = FastAPI(title="Jobify", version="0.1.0")


@app.get("/")
def index():
    return {
        "status": "ok",
        "message": "Jobify dashboard not yet implemented. Will be built in Phase 5.",
        "phase": 1,
    }
