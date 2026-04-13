"""Shared FastAPI dependencies for the dashboard."""

from __future__ import annotations

import sqlite3

from core.config import Config
from core.db import get_connection

_config: Config | None = None


def get_db() -> sqlite3.Connection:
    """Yield a DB connection, closed after request."""
    conn = get_connection()
    try:
        yield conn
    finally:
        conn.close()


def get_config() -> Config:
    """Return a cached Config singleton."""
    global _config
    if _config is None:
        _config = Config()
    return _config
