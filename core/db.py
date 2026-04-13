"""
Database layer for Jobify.

Uses sqlite3 directly (no ORM). All tables created idempotently via init_db().
"""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from core.logger import get_logger

logger = get_logger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_DB = str(_PROJECT_ROOT / "jobify.db")


def _now() -> str:
    """ISO 8601 UTC timestamp."""
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Connection
# ---------------------------------------------------------------------------

def get_connection(db_path: str | None = None) -> sqlite3.Connection:
    """Return a connection with Row factory enabled."""
    path = db_path or _DEFAULT_DB
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS companies (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL UNIQUE,
    ats_platform    TEXT,
    ats_slug        TEXT,
    career_page_url TEXT,
    last_verified   TEXT,
    is_watchlist    INTEGER DEFAULT 0,
    industry        TEXT,
    notes           TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    source              TEXT,
    source_job_id       TEXT,
    title               TEXT,
    company_id          INTEGER REFERENCES companies(id),
    description         TEXT,
    location            TEXT,
    salary_range        TEXT,
    job_url             TEXT,
    status              TEXT DEFAULT 'new',
    posted_date         TEXT,
    discovered_date     TEXT,
    applied_date        TEXT,
    resume_version_used TEXT,
    response_received   INTEGER DEFAULT 0,
    response_date       TEXT,
    relevance_score     REAL,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS referral_candidates (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id              INTEGER REFERENCES jobs(id),
    name                TEXT,
    linkedin_url        TEXT,
    connection_degree   INTEGER,
    company             TEXT,
    role                TEXT,
    message_draft       TEXT,
    message_sent        INTEGER DEFAULT 0,
    sent_date           TEXT,
    response_received   INTEGER DEFAULT 0,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS applications (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id               INTEGER UNIQUE REFERENCES jobs(id),
    status               TEXT,
    applied_via          TEXT,
    resume_version       TEXT,
    cover_letter_version TEXT,
    applied_date         TEXT,
    response_date        TEXT,
    response_type        TEXT,
    notes                TEXT,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id       INTEGER REFERENCES jobs(id),
    channel      TEXT,
    sent_at      TEXT,
    content_hash TEXT,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_call_log (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    function_name         TEXT,
    tier                  TEXT,
    model                 TEXT,
    input_tokens_approx   INTEGER,
    output_tokens_approx  INTEGER,
    duration_ms           INTEGER,
    created_at            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scrape_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id      INTEGER REFERENCES companies(id),
    platform        TEXT,
    jobs_found      INTEGER DEFAULT 0,
    jobs_new        INTEGER DEFAULT 0,
    errors          TEXT,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    status          TEXT DEFAULT 'running'
);
"""


def init_db(db_path: str | None = None) -> None:
    """Create all tables if they don't exist. Safe to call repeatedly."""
    conn = get_connection(db_path)
    try:
        conn.executescript(_SCHEMA_SQL)
        conn.commit()
        logger.info("Database initialized at %s", db_path or _DEFAULT_DB)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Companies
# ---------------------------------------------------------------------------

def add_company(conn: sqlite3.Connection, *, name: str, ats_platform: str | None = None,
                ats_slug: str | None = None, career_page_url: str | None = None,
                is_watchlist: bool = False, industry: str | None = None,
                notes: str | None = None) -> int:
    """Insert a company. Returns the new row id."""
    now = _now()
    cur = conn.execute(
        """INSERT INTO companies (name, ats_platform, ats_slug, career_page_url,
           is_watchlist, industry, notes, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (name, ats_platform, ats_slug, career_page_url,
         int(is_watchlist), industry, notes, now, now),
    )
    conn.commit()
    return cur.lastrowid


def get_companies(conn: sqlite3.Connection, watchlist_only: bool = False) -> list[sqlite3.Row]:
    """Return all companies, optionally filtered to watchlist."""
    if watchlist_only:
        return conn.execute("SELECT * FROM companies WHERE is_watchlist = 1 ORDER BY name").fetchall()
    return conn.execute("SELECT * FROM companies ORDER BY name").fetchall()


def get_company_by_name(conn: sqlite3.Connection, name: str) -> sqlite3.Row | None:
    """Find a company by exact name (case-insensitive)."""
    return conn.execute(
        "SELECT * FROM companies WHERE LOWER(name) = LOWER(?)", (name,)
    ).fetchone()


def update_company(conn: sqlite3.Connection, company_id: int, **kwargs) -> None:
    """Update arbitrary fields on a company row."""
    if not kwargs:
        return
    kwargs["updated_at"] = _now()
    set_clause = ", ".join(f"{k} = ?" for k in kwargs)
    values = list(kwargs.values()) + [company_id]
    conn.execute(f"UPDATE companies SET {set_clause} WHERE id = ?", values)
    conn.commit()


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------

def add_job(conn: sqlite3.Connection, *, source: str, title: str,
            company_id: int | None = None, source_job_id: str | None = None,
            description: str | None = None, location: str | None = None,
            salary_range: str | None = None, job_url: str | None = None,
            posted_date: str | None = None, relevance_score: float | None = None) -> int:
    """Insert a job. Returns the new row id."""
    now = _now()
    cur = conn.execute(
        """INSERT INTO jobs (source, source_job_id, title, company_id, description,
           location, salary_range, job_url, status, posted_date, discovered_date,
           relevance_score, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?, ?, ?, ?)""",
        (source, source_job_id, title, company_id, description,
         location, salary_range, job_url, posted_date, now,
         relevance_score, now, now),
    )
    conn.commit()
    return cur.lastrowid


def get_jobs(conn: sqlite3.Connection, filters: dict | None = None) -> list[sqlite3.Row]:
    """Return jobs, optionally filtered by column values."""
    query = "SELECT * FROM jobs"
    params: list = []
    if filters:
        clauses = [f"{k} = ?" for k in filters]
        query += " WHERE " + " AND ".join(clauses)
        params = list(filters.values())
    query += " ORDER BY discovered_date DESC"
    return conn.execute(query, params).fetchall()


def get_job(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row | None:
    """Return a single job by id."""
    return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def update_job_status(conn: sqlite3.Connection, job_id: int, status: str) -> None:
    """Update the status of a job."""
    now = _now()
    conn.execute(
        "UPDATE jobs SET status = ?, updated_at = ? WHERE id = ?",
        (status, now, job_id),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# Deduplication
# ---------------------------------------------------------------------------

def find_duplicate_job(conn: sqlite3.Connection, *, source_job_id: str | None = None,
                       company_name: str | None = None, title: str | None = None,
                       location: str | None = None) -> sqlite3.Row | None:
    """Find a potential duplicate job.

    First tries exact match on source_job_id (if provided).
    Falls back to fuzzy match on company + title + location.
    """
    if source_job_id:
        row = conn.execute(
            "SELECT * FROM jobs WHERE source_job_id = ?", (source_job_id,)
        ).fetchone()
        if row:
            return row

    if company_name and title:
        # Fuzzy: match company name via companies table + normalized title + location
        query = """
            SELECT j.* FROM jobs j
            JOIN companies c ON j.company_id = c.id
            WHERE LOWER(c.name) = LOWER(?)
              AND LOWER(j.title) = LOWER(?)
        """
        params: list = [company_name, title]
        if location:
            query += " AND LOWER(j.location) = LOWER(?)"
            params.append(location)
        return conn.execute(query, params).fetchone()

    return None


# ---------------------------------------------------------------------------
# AI call logging
# ---------------------------------------------------------------------------

def log_ai_call(conn: sqlite3.Connection, *, function_name: str, tier: str,
                model: str, input_tokens: int = 0, output_tokens: int = 0,
                duration_ms: int = 0) -> None:
    """Log an AI API call for cost/usage tracking."""
    conn.execute(
        """INSERT INTO ai_call_log (function_name, tier, model,
           input_tokens_approx, output_tokens_approx, duration_ms, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (function_name, tier, model, input_tokens, output_tokens, duration_ms, _now()),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# Paginated / dashboard queries
# ---------------------------------------------------------------------------

_VALID_JOB_SORT_COLS = {"discovered_date", "title", "status", "posted_date", "created_at"}


def get_jobs_paginated(
    conn: sqlite3.Connection,
    *,
    page: int = 1,
    per_page: int = 50,
    status: str | None = None,
    source: str | None = None,
    company_id: int | None = None,
    search: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    sort_by: str = "discovered_date",
    sort_dir: str = "desc",
) -> dict:
    """Return paginated jobs with optional filters.

    Returns dict with keys: jobs, total, page, pages, per_page.
    """
    if sort_by not in _VALID_JOB_SORT_COLS:
        sort_by = "discovered_date"
    if sort_dir not in ("asc", "desc"):
        sort_dir = "desc"

    clauses: list[str] = []
    params: list = []

    if status:
        clauses.append("j.status = ?")
        params.append(status)
    if source:
        clauses.append("j.source = ?")
        params.append(source)
    if company_id:
        clauses.append("j.company_id = ?")
        params.append(company_id)
    if search:
        clauses.append("(j.title LIKE ? OR c.name LIKE ?)")
        params.extend([f"%{search}%", f"%{search}%"])
    if date_from:
        clauses.append("j.discovered_date >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("j.discovered_date <= ?")
        params.append(date_to)

    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""

    # Count total
    count_sql = f"SELECT COUNT(*) FROM jobs j LEFT JOIN companies c ON j.company_id = c.id{where}"
    total = conn.execute(count_sql, params).fetchone()[0]

    pages = max(1, (total + per_page - 1) // per_page)
    page = max(1, min(page, pages))
    offset = (page - 1) * per_page

    data_sql = (
        f"SELECT j.*, c.name AS company_name FROM jobs j"
        f" LEFT JOIN companies c ON j.company_id = c.id"
        f"{where} ORDER BY j.{sort_by} {sort_dir} LIMIT ? OFFSET ?"
    )
    jobs = conn.execute(data_sql, params + [per_page, offset]).fetchall()

    return {"jobs": jobs, "total": total, "page": page, "pages": pages, "per_page": per_page}


def get_job_stats(conn: sqlite3.Connection) -> dict:
    """Return job counts grouped by status."""
    rows = conn.execute(
        "SELECT status, COUNT(*) AS cnt FROM jobs GROUP BY status"
    ).fetchall()
    stats = {row["status"]: row["cnt"] for row in rows}
    stats["total"] = sum(stats.values())
    return stats


def get_company_by_id(conn: sqlite3.Connection, company_id: int) -> sqlite3.Row | None:
    """Return a single company by id."""
    return conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()


def get_companies_with_stats(
    conn: sqlite3.Connection, watchlist_only: bool = False
) -> list[dict]:
    """Return companies with job_count and last_scraped timestamp."""
    where = "WHERE c.is_watchlist = 1" if watchlist_only else ""
    rows = conn.execute(
        f"""SELECT c.*,
                   COALESCE(jc.cnt, 0) AS job_count,
                   sl.last_scraped
            FROM companies c
            LEFT JOIN (SELECT company_id, COUNT(*) AS cnt FROM jobs GROUP BY company_id) jc
                ON c.id = jc.company_id
            LEFT JOIN (SELECT company_id, MAX(started_at) AS last_scraped
                       FROM scrape_log GROUP BY company_id) sl
                ON c.id = sl.company_id
            {where}
            ORDER BY c.name"""
    ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Scrape logging
# ---------------------------------------------------------------------------

def log_scrape(
    conn: sqlite3.Connection,
    *,
    company_id: int | None = None,
    platform: str | None = None,
    jobs_found: int = 0,
    jobs_new: int = 0,
    errors: str | None = None,
    status: str = "completed",
) -> int:
    """Insert a scrape_log entry. Returns the new row id."""
    now = _now()
    cur = conn.execute(
        """INSERT INTO scrape_log (company_id, platform, jobs_found, jobs_new,
           errors, started_at, finished_at, status)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (company_id, platform, jobs_found, jobs_new, errors, now, now, status),
    )
    conn.commit()
    return cur.lastrowid


def get_scrape_history(conn: sqlite3.Connection, limit: int = 20) -> list[dict]:
    """Return recent scrape log entries with company name."""
    rows = conn.execute(
        """SELECT sl.*, c.name AS company_name
           FROM scrape_log sl
           LEFT JOIN companies c ON sl.company_id = c.id
           ORDER BY sl.started_at DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    return [dict(row) for row in rows]
