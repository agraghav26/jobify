"""Shared FastAPI dependencies for the dashboard."""

from __future__ import annotations

import sqlite3

from core.config import Settings, get_settings
from core.db import get_connection

def get_db() -> sqlite3.Connection:
    """Yield a DB connection, closed after request."""
    conn = get_connection()
    try:
        yield conn
    finally:
        conn.close()


def get_config() -> Settings:
    """Return the single cached settings source."""
    return get_settings()
