"""Raw SQLite persistence for Jobify.

Connections are request-scoped, configured for WAL/foreign keys/busy timeout,
and write helpers use explicit transactions.  Schema changes live in numbered
SQL migrations; this module contains behavior, not schema DDL.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Sequence, TypeVar

from core.config import get_settings
from core.logger import get_logger
from core.database_safety import migrate_with_verified_backup, secure_sqlite_files


logger = get_logger(__name__)
VALID_JOB_STATUSES = {"new", "applied", "interview", "offer", "rejected"}
_VALID_JOB_SORT_COLS = {
    "discovered_date", "title", "status", "posted_date", "created_at", "company_name"
}
_COMPANY_UPDATE_FIELDS = {
    "name", "ats_platform", "ats_slug", "career_page_url", "last_verified",
    "is_watchlist", "industry", "notes",
}
T = TypeVar("T")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolved_db_path(db_path: str | Path | None = None) -> str:
    return str(db_path) if db_path is not None else get_settings().db_path


def init_db(
    db_path: str | Path | None = None,
    *,
    backup_dir: str | Path | None = None,
) -> None:
    """Create or migrate a database to the latest version."""
    path = Path(_resolved_db_path(db_path)).resolve()
    resolved_backup_dir = Path(backup_dir).resolve() if backup_dir else (
        get_settings().backup_dir if db_path is None else path.parent / "backups"
    )
    version = migrate_with_verified_backup(path, backup_dir=resolved_backup_dir)
    logger.info("Database ready at %s (schema %d)", path, version)


def get_connection(db_path: str | Path | None = None) -> sqlite3.Connection:
    """Return one FastAPI-safe SQLite connection.

    Connections are never shared globally. ``isolation_level=None`` makes
    transaction boundaries explicit and ``check_same_thread=False`` permits a
    request dependency to be executed across FastAPI's worker-thread boundary.
    """
    path = secure_sqlite_files(_resolved_db_path(db_path), create=True)
    conn = sqlite3.connect(
        str(path),
        timeout=5.0,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    secure_sqlite_files(path)
    return conn


@contextmanager
def transaction(
    conn: sqlite3.Connection,
    *,
    immediate: bool = True,
    attempts: int = 4,
) -> Iterator[sqlite3.Connection]:
    """Open an explicit transaction with bounded lock-acquisition retries."""
    if conn.in_transaction:
        yield conn
        return

    statement = "BEGIN IMMEDIATE" if immediate else "BEGIN"
    for attempt in range(attempts):
        try:
            conn.execute(statement)
            break
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() or attempt == attempts - 1:
                raise
            time.sleep(0.025 * (2 ** attempt))
    try:
        yield conn
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()


def _write(conn: sqlite3.Connection, operation: Callable[[], T]) -> T:
    if conn.in_transaction:
        return operation()
    with transaction(conn):
        return operation()


# ---------------------------------------------------------------------------
# Companies
# ---------------------------------------------------------------------------

def _clean_company_name(name: str) -> str:
    clean = " ".join((name or "").split())
    if not clean:
        raise ValueError("Company name cannot be empty")
    if len(clean) > 200:
        raise ValueError("Company name must be 200 characters or fewer")
    return clean


def add_company(
    conn: sqlite3.Connection,
    *,
    name: str,
    ats_platform: str | None = None,
    ats_slug: str | None = None,
    career_page_url: str | None = None,
    last_verified: str | None = None,
    is_watchlist: bool = False,
    industry: str | None = None,
    notes: str | None = None,
) -> int:
    name = _clean_company_name(name)
    now = _now()

    def operation() -> int:
        cursor = conn.execute(
            """INSERT INTO companies (
                   name, ats_platform, ats_slug, career_page_url, last_verified,
                   is_watchlist, industry, notes, created_at, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                name, ats_platform, ats_slug, career_page_url, last_verified,
                int(is_watchlist), industry, notes, now, now,
            ),
        )
        company_id = int(cursor.lastrowid)
        # Low-level/test/import callers still receive a fail-closed discovery
        # projection. Product mutations use the higher-level atomic enqueue
        # service, which immediately advances this row to discovering.
        has_discovery = conn.execute(
            """SELECT EXISTS(SELECT 1 FROM sqlite_master
               WHERE type='table' AND name='company_discovery_state')"""
        ).fetchone()[0]
        if has_discovery:
            conn.execute(
                """INSERT INTO company_discovery_state (
                       company_id, state, reason_code, message,
                       accepted_career_page_url, config_revision, updated_at
                   ) VALUES (?, 'needs_input', 'configuration_requires_discovery',
                             'Source verification is required before scraping.', ?, 0, ?)""",
                (company_id, career_page_url, now),
            )
        return company_id

    return _write(conn, operation)


def get_companies(conn: sqlite3.Connection, watchlist_only: bool = False) -> list[sqlite3.Row]:
    where = " WHERE is_watchlist = 1" if watchlist_only else ""
    return conn.execute(f"SELECT * FROM companies{where} ORDER BY name COLLATE NOCASE").fetchall()


def get_company_by_name(conn: sqlite3.Connection, name: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM companies WHERE name = ? COLLATE NOCASE", (name.strip(),)
    ).fetchone()


def get_company_by_id(conn: sqlite3.Connection, company_id: int) -> sqlite3.Row | None:
    if company_id <= 0:
        return None
    return conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()


def update_company(conn: sqlite3.Connection, company_id: int, **kwargs) -> None:
    if company_id <= 0:
        raise ValueError("Company ID must be positive")
    unknown = set(kwargs) - _COMPANY_UPDATE_FIELDS
    if unknown:
        raise ValueError(f"Unsupported company fields: {', '.join(sorted(unknown))}")
    if not kwargs:
        return
    if "name" in kwargs:
        kwargs["name"] = _clean_company_name(kwargs["name"])
    kwargs["updated_at"] = _now()
    clause = ", ".join(f"{column} = ?" for column in kwargs)

    def operation() -> None:
        cursor = conn.execute(
            f"UPDATE companies SET {clause} WHERE id = ?",
            [*kwargs.values(), company_id],
        )
        if cursor.rowcount == 0:
            raise ValueError(f"Company {company_id} not found")

    _write(conn, operation)


def get_companies_with_stats(
    conn: sqlite3.Connection, watchlist_only: bool = False
) -> list[dict]:
    where = "WHERE c.is_watchlist = 1" if watchlist_only else ""
    rows = conn.execute(
        f"""SELECT c.*,
                   COALESCE(jc.cnt, 0) AS job_count,
                   COALESCE(jc.open_count, 0) AS open_job_count,
                   COALESCE(jc.closed_count, 0) AS closed_job_count,
                   sl.last_scraped
            FROM companies c
            LEFT JOIN (
                SELECT company_id, COUNT(*) AS cnt,
                       SUM(CASE WHEN source_state = 'open' THEN 1 ELSE 0 END) AS open_count,
                       SUM(CASE WHEN source_state = 'closed_at_source' THEN 1 ELSE 0 END) AS closed_count
                FROM jobs GROUP BY company_id
            ) jc ON jc.company_id = c.id
            LEFT JOIN (
                SELECT company_id, MAX(started_at) AS last_scraped
                FROM scrape_log GROUP BY company_id
            ) sl ON sl.company_id = c.id
            {where}
            ORDER BY c.name COLLATE NOCASE"""
    ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Jobs and application synchronization
# ---------------------------------------------------------------------------

def _default_scope(conn: sqlite3.Connection, source: str, company_id: int | None) -> str:
    if company_id and source in {"greenhouse", "lever"}:
        company = get_company_by_id(conn, company_id)
        if company and company["ats_slug"]:
            return str(company["ats_slug"]).strip().lower()
    return "manual"


def add_job(
    conn: sqlite3.Connection,
    *,
    source: str,
    title: str,
    company_id: int | None = None,
    source_scope: str | None = None,
    source_job_id: str | None = None,
    identity_method: str | None = None,
    description: str | None = None,
    location: str | None = None,
    salary_range: str | None = None,
    job_url: str | None = None,
    posted_date: str | None = None,
    relevance_score: float | None = None,
) -> int:
    """Low-level insert used for manual data and tests.

    ATS ingestion must use :func:`core.ingestion.ingest_job`, which quarantines
    missing or conflicting identities.  For a deliberately manual insert, this
    helper generates a unique local occurrence ID when none is supplied.
    """
    source = (source or "manual").strip().lower()
    title = " ".join((title or "").split())
    if not title:
        raise ValueError("Job title cannot be empty")
    scope = (source_scope or _default_scope(conn, source, company_id)).strip().lower()

    if source_job_id:
        external_id = str(source_job_id).strip()
        method = identity_method or (
            "canonical_url" if external_id.startswith("url:") else "native_id"
        )
    elif job_url:
        from core.identity import derive_url_identity
        external_id = derive_url_identity(job_url)
        method = "canonical_url"
    else:
        external_id = f"manual:{uuid.uuid4()}"
        method = "native_id"
    now = _now()

    def operation() -> int:
        cursor = conn.execute(
            """INSERT INTO jobs (
                   source, source_scope, source_job_id, identity_method, title,
                   company_id, description, location, salary_range, job_url,
                   status, posted_date, discovered_date, relevance_score,
                   created_at, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?, ?, ?, ?)""",
            (
                source, scope, external_id, method, title, company_id,
                description, location, salary_range, job_url, posted_date,
                now, relevance_score, now, now,
            ),
        )
        return int(cursor.lastrowid)

    return _write(conn, operation)


def get_jobs(conn: sqlite3.Connection, filters: dict | None = None) -> list[sqlite3.Row]:
    allowed = {
        "id", "source", "source_scope", "source_job_id", "company_id", "status",
        "source_state",
    }
    clauses: list[str] = []
    params: list = []
    for key, value in (filters or {}).items():
        if key not in allowed:
            raise ValueError(f"Unsupported job filter: {key}")
        clauses.append(f"{key} = ?")
        params.append(value)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    return conn.execute(
        f"SELECT * FROM jobs{where} ORDER BY discovered_date DESC", params
    ).fetchall()


def get_job(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row | None:
    if job_id <= 0:
        return None
    return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def find_duplicate_job(
    conn: sqlite3.Connection,
    *,
    source: str | None = None,
    source_scope: str | None = None,
    source_job_id: str | None = None,
    company_name: str | None = None,
    title: str | None = None,
    location: str | None = None,
) -> sqlite3.Row | None:
    """Find only an exact source occurrence identity.

    Company/title/location parameters remain accepted for API compatibility but
    are intentionally ignored; similarity must never suppress insertion.
    """
    del company_name, title, location
    if not source_job_id:
        return None
    if source is not None and source_scope is not None:
        return conn.execute(
            """SELECT * FROM jobs
               WHERE source = ? AND source_scope = ? AND source_job_id = ?""",
            (source.lower(), source_scope.lower(), str(source_job_id)),
        ).fetchone()
    # Diagnostic/backward-compatible lookup only. Ingestion never uses this path.
    return conn.execute(
        "SELECT * FROM jobs WHERE source_job_id = ? ORDER BY id LIMIT 1",
        (str(source_job_id),),
    ).fetchone()


def update_job_status(conn: sqlite3.Connection, job_id: int, status: str) -> None:
    if status not in VALID_JOB_STATUSES:
        raise ValueError(f"Invalid status: {status}")
    now = _now()

    def operation() -> None:
        job = get_job(conn, job_id)
        if not job:
            raise ValueError(f"Job {job_id} not found")
        applied_date = job["applied_date"]
        if status == "applied" and not applied_date:
            applied_date = now
        conn.execute(
            """UPDATE jobs SET status = ?, applied_date = ?, updated_at = ?
               WHERE id = ?""",
            (status, applied_date, now, job_id),
        )

        if applied_date:
            application_status = status if status != "new" else None
            if application_status:
                conn.execute(
                    """INSERT INTO applications (
                           job_id, status, applied_date, resume_version,
                           created_at, updated_at
                       ) VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(job_id) DO UPDATE SET
                           status = excluded.status,
                           resume_version = COALESCE(
                               applications.resume_version, excluded.resume_version
                           ),
                           updated_at = excluded.updated_at""",
                    (
                        job_id, application_status, applied_date,
                        job["resume_version_used"], now, now,
                    ),
                )

    _write(conn, operation)


def get_jobs_paginated(
    conn: sqlite3.Connection,
    *,
    page: int = 1,
    per_page: int = 50,
    status: str | None = None,
    source_state: str | None = None,
    source: str | None = None,
    company_id: int | None = None,
    company_ids: Sequence[int] | None = None,
    company_names: Sequence[str] | None = None,
    location: str | None = None,
    locations: Sequence[str] | None = None,
    search: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    sort_by: str = "discovered_date",
    sort_dir: str = "desc",
) -> dict:
    sort_by = sort_by if sort_by in _VALID_JOB_SORT_COLS else "discovered_date"
    sort_dir = sort_dir.lower() if sort_dir.lower() in {"asc", "desc"} else "desc"
    page = max(1, page)
    per_page = min(100, max(1, per_page))

    clauses: list[str] = []
    params: list = []
    if source_state not in {None, "open", "closed_at_source"}:
        raise ValueError("Invalid source-state filter")
    if source_state:
        clauses.append("j.source_state = ?")
        params.append(source_state)
    if status:
        clauses.append("j.status = ?")
        params.append(status)
    if source:
        clauses.append("j.source = ?")
        params.append(source)
    resolved_company_ids = list(company_ids or [])
    if company_id and company_id not in resolved_company_ids:
        resolved_company_ids.append(company_id)
    resolved_company_names = [name for name in (company_names or []) if name]
    if resolved_company_ids or resolved_company_names:
        company_clauses: list[str] = []
        if resolved_company_ids:
            placeholders = ",".join("?" for _ in resolved_company_ids)
            company_clauses.append(f"j.company_id IN ({placeholders})")
            params.extend(resolved_company_ids)
        for company_name in resolved_company_names:
            company_clauses.append("c.name LIKE ? ESCAPE '\\'")
            escaped_company = (
                company_name.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            params.append(f"%{escaped_company}%")
        clauses.append("(" + " OR ".join(company_clauses) + ")")

    resolved_locations = [value for value in (locations or []) if value]
    if location and location not in resolved_locations:
        resolved_locations.append(location)
    if resolved_locations:
        location_clauses: list[str] = []
        for location_value in resolved_locations:
            location_clauses.append("j.location LIKE ? ESCAPE '\\'")
            escaped_location = (
                location_value.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            params.append(f"%{escaped_location}%")
        clauses.append("(" + " OR ".join(location_clauses) + ")")
    if search:
        clauses.append("(j.title LIKE ? ESCAPE '\\' OR c.name LIKE ? ESCAPE '\\')")
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params.extend([f"%{escaped}%", f"%{escaped}%"])
    if date_from:
        clauses.append("substr(j.discovered_date, 1, 10) >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("substr(j.discovered_date, 1, 10) <= ?")
        params.append(date_to)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""

    from_sql = " FROM jobs j LEFT JOIN companies c ON c.id = j.company_id"
    total = int(conn.execute("SELECT COUNT(*)" + from_sql + where, params).fetchone()[0])
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)
    offset = (page - 1) * per_page
    order_column = "c.name" if sort_by == "company_name" else f"j.{sort_by}"
    rows = conn.execute(
        "SELECT j.*, c.name AS company_name"
        + from_sql
        + where
        + f" ORDER BY {order_column} {sort_dir}, j.id {sort_dir} LIMIT ? OFFSET ?",
        [*params, per_page, offset],
    ).fetchall()
    return {"jobs": rows, "total": total, "page": page, "pages": pages, "per_page": per_page}


def get_job_locations(conn: sqlite3.Connection, limit: int = 200) -> list[str]:
    """Return distinct non-empty locations for dashboard filter suggestions."""
    bounded_limit = min(500, max(1, limit))
    rows = conn.execute(
        """SELECT DISTINCT trim(location) AS location
           FROM jobs
           WHERE trim(COALESCE(location, '')) <> ''
           ORDER BY location COLLATE NOCASE
           LIMIT ?""",
        (bounded_limit,),
    ).fetchall()
    return [row["location"] for row in rows]


def get_job_location_facets(conn: sqlite3.Connection, limit: int = 250) -> list[dict]:
    """Build useful location facets from unstructured ATS location strings.

    ATS values such as ``London, United Kingdom`` or ``Remote - India`` are
    decomposed so users can select London or India independently. Matching remains
    substring-based and does not alter stored source data.
    """
    bounded_limit = min(500, max(1, limit))
    rows = conn.execute(
        """SELECT trim(location) AS location, COUNT(*) AS retained_count,
                  SUM(CASE WHEN source_state = 'open' THEN 1 ELSE 0 END) AS open_count,
                  SUM(CASE WHEN source_state = 'closed_at_source' THEN 1 ELSE 0 END) AS closed_count
           FROM jobs
           WHERE trim(COALESCE(location, '')) <> ''
           GROUP BY trim(location)"""
    ).fetchall()
    retained_counts: Counter[str] = Counter()
    open_counts: Counter[str] = Counter()
    closed_counts: Counter[str] = Counter()
    labels: dict[str, str] = {}
    for row in rows:
        full_location = row["location"]
        pieces = re.split(
            r"\s*(?:,|;|\||/|\s+-\s+|\s+OR\s+)\s*",
            full_location,
            flags=re.IGNORECASE,
        )
        unique_pieces = {
            piece.strip(" ()") for piece in pieces if len(piece.strip(" ()")) >= 2
        }
        for piece in unique_pieces:
            key = piece.casefold()
            labels.setdefault(key, piece)
            retained_counts[key] += int(row["retained_count"])
            open_counts[key] += int(row["open_count"])
            closed_counts[key] += int(row["closed_count"])
    ordered = sorted(
        retained_counts,
        key=lambda key: (-retained_counts[key], labels[key].casefold()),
    )
    return [
        {
            "value": labels[key],
            "count": retained_counts[key],
            "retained_count": retained_counts[key],
            "open_count": open_counts[key],
            "closed_count": closed_counts[key],
        }
        for key in ordered[:bounded_limit]
    ]


def get_job_stats(conn: sqlite3.Connection) -> dict:
    stats = {status: 0 for status in VALID_JOB_STATUSES}
    for row in conn.execute("SELECT status, COUNT(*) AS count FROM jobs GROUP BY status"):
        stats[row["status"]] = row["count"]
    stats["total"] = sum(stats.values())
    lifecycle = conn.execute(
        """SELECT
               SUM(CASE WHEN source_state = 'open' THEN 1 ELSE 0 END),
               SUM(CASE WHEN source_state = 'closed_at_source' THEN 1 ELSE 0 END),
               SUM(CASE WHEN source_state = 'open' AND status = 'new' THEN 1 ELSE 0 END)
           FROM jobs"""
    ).fetchone()
    stats["open_at_source"] = int(lifecycle[0] or 0)
    stats["closed_at_source"] = int(lifecycle[1] or 0)
    stats["open_new"] = int(lifecycle[2] or 0)
    stats["tracked_applications"] = int(
        conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
    )
    return stats


# ---------------------------------------------------------------------------
# Scrape logs and quarantine
# ---------------------------------------------------------------------------

def start_scrape(
    conn: sqlite3.Connection,
    *,
    company_id: int,
    platform: str,
    source_scope: str,
    scrape_work_item_id: str | None = None,
    attempt_number: int | None = None,
) -> int:
    started = _now()
    clean_platform = (platform or "").strip().lower()
    clean_scope = (source_scope or "").strip().lower()
    if not clean_platform or not clean_scope:
        raise ValueError("Every scrape requires a source and source scope")

    def operation() -> int:
        cursor = conn.execute(
            """INSERT INTO scrape_log (
                   company_id, platform, source_scope, started_at, status,
                   scrape_work_item_id, attempt_number
               ) VALUES (?, ?, ?, ?, 'running', ?, ?)""",
            (
                company_id, clean_platform, clean_scope, started,
                scrape_work_item_id, attempt_number,
            ),
        )
        return int(cursor.lastrowid)

    return _write(conn, operation)


def finalize_scrape(
    conn: sqlite3.Connection,
    scrape_id: int,
    *,
    total_found: int,
    new_added: int,
    existing_updated: int,
    duplicates_skipped: int,
    quarantined: int,
    error_count: int,
    error_messages: list[str],
    status: str,
    snapshot_at: str | None = None,
    seen_count: int = 0,
    newly_closed: int = 0,
    reopened: int = 0,
    currently_open: int | None = None,
    reconciliation_status: str = "not_attempted",
) -> None:
    if status not in {"succeeded", "partial", "failed"}:
        raise ValueError("Scrape final status must be succeeded, partial, or failed")
    finished = datetime.now(timezone.utc)

    def operation() -> None:
        row = conn.execute(
            "SELECT started_at FROM scrape_log WHERE id = ?", (scrape_id,)
        ).fetchone()
        if not row:
            raise ValueError(f"Scrape log {scrape_id} not found")
        started = datetime.fromisoformat(row["started_at"])
        duration_ms = max(0, int((finished - started).total_seconds() * 1000))
        conn.execute(
            """UPDATE scrape_log SET
                   total_found = ?, new_added = ?, existing_updated = ?,
                   duplicates_skipped = ?, quarantine_count = ?, error_count = ?,
                   error_messages = ?, finished_at = ?, duration_ms = ?, status = ?,
                   snapshot_at = ?, seen_count = ?, newly_closed = ?, reopened = ?,
                   currently_open = ?, reconciliation_status = ?
               WHERE id = ?""",
            (
                total_found, new_added, existing_updated, duplicates_skipped,
                quarantined, error_count, json.dumps(error_messages),
                finished.isoformat(), duration_ms, status, snapshot_at,
                seen_count, newly_closed, reopened, currently_open,
                reconciliation_status, scrape_id,
            ),
        )

    _write(conn, operation)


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
    """Backward-compatible one-shot scrape logger."""
    if company_id is None:
        raise ValueError("company_id is required")
    scrape_id = start_scrape(
        conn, company_id=company_id, platform=platform or "unknown",
        source_scope="legacy",
    )
    messages = [errors] if errors else []
    final_status = "failed" if status in {"error", "failed"} else (
        "partial" if errors else "succeeded"
    )
    finalize_scrape(
        conn, scrape_id, total_found=jobs_found, new_added=jobs_new,
        existing_updated=0, duplicates_skipped=0, quarantined=0,
        error_count=len(messages), error_messages=messages, status=final_status,
    )
    return scrape_id


def get_scrape_history(conn: sqlite3.Connection, limit: int = 20) -> list[dict]:
    limit = min(200, max(1, limit))
    rows = conn.execute(
        """SELECT sl.*, c.name AS company_name, sr.trigger AS request_trigger,
                  sl.total_found AS jobs_found, sl.new_added AS jobs_new,
                  sl.error_messages AS errors
           FROM scrape_log sl
           LEFT JOIN companies c ON c.id = sl.company_id
           LEFT JOIN scrape_work_items sw ON sw.id=sl.scrape_work_item_id
           LEFT JOIN scrape_requests sr ON sr.id=sw.notification_request_id
           ORDER BY sl.started_at DESC, sl.id DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    result: list[dict] = []
    for row in rows:
        entry = dict(row)
        entry["origin"] = entry.get("request_trigger") or "legacy_unknown"
        try:
            entry["error_messages"] = json.loads(entry["error_messages"])
        except (TypeError, json.JSONDecodeError):
            entry["error_messages"] = [str(entry["error_messages"])]
        result.append(entry)
    return result


def quarantine_record(
    conn: sqlite3.Connection,
    *,
    scrape_run_id: int | None,
    company_id: int | None,
    source: str | None,
    source_scope: str | None,
    reason: str,
    raw_hash: str,
    raw_payload: str,
) -> int:
    now = _now()
    bounded = raw_payload[:32768]

    def operation() -> int:
        cursor = conn.execute(
            """INSERT INTO ingest_quarantine (
                   scrape_run_id, company_id, source, source_scope, reason,
                   raw_hash, raw_payload, resolution_state, created_at, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
            (
                scrape_run_id, company_id, source, source_scope, reason,
                raw_hash, bounded, now, now,
            ),
        )
        return int(cursor.lastrowid)

    return _write(conn, operation)


# ---------------------------------------------------------------------------
# AI usage logging
# ---------------------------------------------------------------------------

def log_ai_call(
    conn: sqlite3.Connection,
    *,
    function_name: str,
    tier: str,
    model: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    duration_ms: int = 0,
) -> None:
    def operation() -> None:
        conn.execute(
            """INSERT INTO ai_call_log (
                   function_name, tier, model, input_tokens_approx,
                   output_tokens_approx, duration_ms, created_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                function_name, tier, model, input_tokens, output_tokens,
                duration_ms, _now(),
            ),
        )

    _write(conn, operation)
