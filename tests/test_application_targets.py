"""Strict direct Greenhouse/Lever application-target contracts."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from autofill.contracts import (
    AutofillConflictError,
    AutofillValidationError,
    parse_application_target,
    resolve_job_application_target,
)
from core.migrations import migrate


TARGET_CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "ats_application_url_cases.json").read_text(
        encoding="utf-8"
    )
)


@pytest.mark.parametrize("case", TARGET_CASES["valid"], ids=lambda case: case["url"])
def test_direct_official_application_targets(case):
    target = parse_application_target(case["url"])
    canonical = urlsplit(case["canonical_url"])
    assert target.as_dict() == {
        "source": case["platform"],
        "source_scope": case["source_scope"],
        "source_job_id": case["source_job_id"],
        "origin": f"{canonical.scheme}://{canonical.netloc}",
        "path": canonical.path,
        "canonical_url": case["canonical_url"],
    }


@pytest.mark.parametrize("url", TARGET_CASES["invalid"])
def test_noncanonical_embedded_or_unsafe_targets_are_rejected(url):
    with pytest.raises(AutofillValidationError):
        parse_application_target(url)


def test_target_must_match_exact_retained_source_occurrence(tmp_path):
    path = tmp_path / "targets.db"
    migrate(path)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    now = "2026-08-06T10:00:00+00:00"
    company_id = conn.execute(
        """INSERT INTO companies(name,ats_platform,ats_slug,created_at,updated_at)
           VALUES ('Acme','greenhouse','acme',?,?)""",
        (now, now),
    ).lastrowid
    job_id = conn.execute(
        """INSERT INTO jobs(
               source,source_scope,source_job_id,identity_method,title,company_id,
               job_url,discovered_date,created_at,updated_at
           ) VALUES ('greenhouse','acme','123','native_id','Engineer',?,?,?,?,?)""",
        (
            company_id, "https://boards.greenhouse.io/acme/jobs/123", now, now, now,
        ),
    ).lastrowid
    target = resolve_job_application_target(
        conn, job_id, "https://boards.greenhouse.io/acme/jobs/123"
    )
    assert target.source_job_id == "123"
    with pytest.raises(AutofillConflictError, match="does not match"):
        resolve_job_application_target(
            conn, job_id, "https://boards.greenhouse.io/acme/jobs/999"
        )
