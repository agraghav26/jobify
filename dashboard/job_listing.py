"""Shared validation and context building for full-page and HTMX job listings."""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Sequence
from urllib.parse import urlencode

from core.db import get_jobs_paginated


VALID_STATUSES = {"new", "applied", "interview", "offer", "rejected"}
VALID_SORT_FIELDS = {
    "discovered_date", "posted_date", "title", "company_name", "status",
}
VALID_SORT_DIRECTIONS = {"asc", "desc"}
VALID_SOURCE_STATE_FILTERS = {"open", "closed_at_source", "all"}


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def split_filter_terms(
    value: str | int | Sequence[str | int] | None,
) -> list[str]:
    """Split repeated/comma-delimited filter values, preserving stable order."""
    if value is None:
        return []
    raw_values = value if isinstance(value, (list, tuple)) else [value]
    terms: list[str] = []
    seen: set[str] = set()
    for raw_value in raw_values:
        for piece in str(raw_value).split(","):
            term = piece.strip()
            key = term.casefold()
            if term and key not in seen:
                seen.add(key)
                terms.append(term)
    return terms


def _url(path: str, values: dict) -> str:
    cleaned: dict = {}
    for key, value in values.items():
        if isinstance(value, (list, tuple)):
            if value:
                cleaned[key] = value
        elif value not in {None, ""}:
            cleaned[key] = value
    query = urlencode(cleaned, doseq=True)
    return f"{path}?{query}" if query else path


def build_job_listing_context(
    conn: sqlite3.Connection,
    *,
    page: int = 1,
    status: str | None = None,
    source_state: str = "open",
    source: str | None = None,
    company_id: str | int | Sequence[str | int] | None = None,
    company_query: str | Sequence[str] | None = None,
    location: str | Sequence[str] | None = None,
    location_query: str | Sequence[str] | None = None,
    search: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    sort_by: str = "discovered_date",
    sort_dir: str = "desc",
) -> dict:
    """Validate filters and build one canonical listing context."""
    status = _clean(status)
    source_state = _clean(source_state) or "open"
    source = _clean(source)
    search = _clean(search)

    company_id_terms = split_filter_terms(company_id)
    try:
        parsed_company_ids = [int(value) for value in company_id_terms]
    except ValueError as exc:
        raise ValueError("Invalid company filter") from exc
    if any(value <= 0 for value in parsed_company_ids):
        raise ValueError("Invalid company filter")
    company_query_terms = split_filter_terms(company_query)
    selected_locations = split_filter_terms(location)
    location_query_terms = split_filter_terms(location_query)

    try:
        parsed_date_from = date.fromisoformat(date_from) if date_from else None
        parsed_date_to = date.fromisoformat(date_to) if date_to else None
    except ValueError as exc:
        raise ValueError("Dates must use YYYY-MM-DD") from exc
    if parsed_date_from and parsed_date_to and parsed_date_from > parsed_date_to:
        raise ValueError("The start date must be before the end date")
    if status and status not in VALID_STATUSES:
        raise ValueError("Invalid status filter")
    if source_state not in VALID_SOURCE_STATE_FILTERS:
        raise ValueError("Source availability must be Open, Closed, or All")
    if sort_by not in VALID_SORT_FIELDS:
        raise ValueError("Invalid sort field")
    if sort_dir not in VALID_SORT_DIRECTIONS:
        raise ValueError("Invalid sort direction")

    result = get_jobs_paginated(
        conn,
        page=page,
        per_page=50,
        status=status,
        source_state=None if source_state == "all" else source_state,
        source=source,
        company_ids=parsed_company_ids,
        company_names=company_query_terms,
        locations=[*selected_locations, *location_query_terms],
        search=search,
        date_from=parsed_date_from.isoformat() if parsed_date_from else None,
        date_to=parsed_date_to.isoformat() if parsed_date_to else None,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )
    filters = {
        "status": status,
        "source_state": source_state,
        "source": source,
        "company_ids": parsed_company_ids,
        "company_query": ", ".join(company_query_terms),
        "locations": selected_locations,
        "location_query": ", ".join(location_query_terms),
        "search": search,
        "date_from": parsed_date_from.isoformat() if parsed_date_from else None,
        "date_to": parsed_date_to.isoformat() if parsed_date_to else None,
        "sort_by": sort_by,
        "sort_dir": sort_dir,
    }
    base_query = {
        "status": status,
        # Open is the canonical default and is intentionally omitted from URLs.
        "source_state": None if source_state == "open" else source_state,
        "source": source,
        "company_id": parsed_company_ids,
        "company_query": ", ".join(company_query_terms),
        "location": selected_locations,
        "location_query": ", ".join(location_query_terms),
        "search": search,
        "date_from": parsed_date_from.isoformat() if parsed_date_from else None,
        "date_to": parsed_date_to.isoformat() if parsed_date_to else None,
        "sort_by": sort_by,
        "sort_dir": sort_dir,
    }

    def query_for_page(number: int) -> dict:
        values = dict(base_query)
        if number > 1:
            values["page"] = number
        return values

    current_page = result["page"]
    canonical_url = _url("/jobs", query_for_page(current_page))
    return {
        "jobs": [dict(job) for job in result["jobs"]],
        "total": result["total"],
        "page": current_page,
        "pages": result["pages"],
        "filters": filters,
        "canonical_url": canonical_url,
        "current_jobs_url": canonical_url,
        "source_state_label": {
            "open": "open jobs",
            "closed_at_source": "closed jobs",
            "all": "retained jobs",
        }[source_state],
        "previous_url": (
            _url("/jobs", query_for_page(current_page - 1))
            if current_page > 1 else None
        ),
        "next_url": (
            _url("/jobs", query_for_page(current_page + 1))
            if current_page < result["pages"] else None
        ),
        "previous_action_url": (
            _url("/actions/jobs/filter", query_for_page(current_page - 1))
            if current_page > 1 else None
        ),
        "next_action_url": (
            _url("/actions/jobs/filter", query_for_page(current_page + 1))
            if current_page < result["pages"] else None
        ),
    }
