"""Explicit post-submit confirmation and immutable history tests."""

from __future__ import annotations

import sqlite3

import pytest

from autofill.contracts import AutofillConflictError, AutofillValidationError
from autofill.profile import create_profile_revision
from autofill.submissions import confirm_application, get_application_submission
from core.migrations import migrate


NOW = "2026-08-06T10:00:00+00:00"


def _setup(tmp_path):
    path = tmp_path / "submission.db"
    migrate(path)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    company_id = conn.execute(
        "INSERT INTO companies(name,created_at,updated_at) VALUES ('Acme',?,?)", (NOW, NOW)
    ).lastrowid
    job_ids = []
    for source_job_id in ("1", "2"):
        job_ids.append(int(conn.execute(
            """INSERT INTO jobs(
                   source,source_scope,source_job_id,identity_method,title,company_id,
                   discovered_date,created_at,updated_at
               ) VALUES ('greenhouse','acme',?,'native_id','Engineer',?,?,?,?)""",
            (source_job_id, company_id, NOW, NOW, NOW),
        ).lastrowid))
    profile = create_profile_revision(
        conn, facts={"identity": {"first_name": "Asha", "last_name": "Rao"}},
        expected_state_revision=0, now=NOW,
    )
    return conn, job_ids, profile


def test_confirmation_is_explicit_idempotent_and_creates_one_summary(tmp_path):
    conn, jobs, profile = _setup(tmp_path)
    with pytest.raises(AutofillValidationError, match="explicit"):
        confirm_application(
            conn, job_id=jobs[0], confirmed=False, idempotency_key="confirm-key-1",
            profile_revision_id=profile["id"], now=NOW,
        )
    assert get_application_submission(conn, jobs[0]) is None
    first = confirm_application(
        conn, job_id=jobs[0], confirmed=True, idempotency_key="confirm-key-1",
        profile_revision_id=profile["id"], applied_via="dashboard_manual", now=NOW,
    )
    assert first["idempotent"] is False
    assert conn.execute("SELECT status FROM jobs WHERE id=?", (jobs[0],)).fetchone()[0] == "applied"
    replay = confirm_application(
        conn, job_id=jobs[0], confirmed=True, idempotency_key="confirm-key-1",
        profile_revision_id=profile["id"], applied_via="dashboard_manual", now=NOW,
    )
    assert replay["id"] == first["id"] and replay["idempotent"] is True
    deliberate_repeat = confirm_application(
        conn, job_id=jobs[0], confirmed=True, idempotency_key="different-key-1",
        profile_revision_id=profile["id"], applied_via="dashboard_manual", now=NOW,
    )
    assert deliberate_repeat["id"] == first["id"]
    assert conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM application_submissions").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM job_workflow_events").fetchone()[0] == 1
    with pytest.raises(AutofillConflictError, match="another application"):
        confirm_application(
            conn, job_id=jobs[1], confirmed=True, idempotency_key="confirm-key-1",
            profile_revision_id=profile["id"], now=NOW,
        )


def test_confirmation_preserves_advanced_status_and_history_is_append_only(tmp_path):
    conn, jobs, profile = _setup(tmp_path)
    conn.execute(
        "UPDATE jobs SET status='interview', applied_date=?, updated_at=? WHERE id=?",
        ("2026-08-01T00:00:00+00:00", NOW, jobs[0]),
    )
    conn.execute(
        """INSERT INTO applications(
               job_id,status,applied_date,created_at,updated_at
           ) VALUES (?,'interview','2026-08-01T00:00:00+00:00',?,?)""",
        (jobs[0], NOW, NOW),
    )
    result = confirm_application(
        conn, job_id=jobs[0], confirmed=True, idempotency_key="confirm-key-2",
        profile_revision_id=profile["id"], now=NOW,
    )
    assert result["job_status"] == "interview"
    assert result["application_status"] == "interview"
    assert result["applied_date"] == "2026-08-01T00:00:00+00:00"
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM application_submissions WHERE id=?", (result["id"],))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE job_workflow_events SET to_status='offer'")


def test_existing_application_rows_are_not_implicitly_backfilled(tmp_path):
    conn, jobs, _profile = _setup(tmp_path)
    conn.execute(
        """INSERT INTO applications(job_id,status,applied_date,created_at,updated_at)
           VALUES (?,'applied',?,?,?)""",
        (jobs[0], NOW, NOW, NOW),
    )
    assert get_application_submission(conn, jobs[0]) is None
    assert conn.execute("SELECT COUNT(*) FROM job_workflow_events").fetchone()[0] == 0


def test_manual_confirmation_without_profile_records_truthful_null_provenance(tmp_path):
    path = tmp_path / "manual-submission.db"
    migrate(path)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    job_id = int(conn.execute(
        """INSERT INTO jobs(
               source,source_scope,source_job_id,identity_method,title,
               discovered_date,created_at,updated_at
           ) VALUES ('greenhouse','manual','3','native_id','Manual Engineer',?,?,?)""",
        (NOW, NOW, NOW),
    ).lastrowid)

    submission = confirm_application(
        conn,
        job_id=job_id,
        confirmed=True,
        idempotency_key="manual-no-profile-1",
        applied_via="dashboard_manual",
        now=NOW,
    )

    assert submission["profile_revision_id"] is None
    assert submission["autofill_session_id"] is None
    assert conn.execute(
        "SELECT profile_revision_id FROM job_workflow_events WHERE job_id=?",
        (job_id,),
    ).fetchone()[0] is None
    assert conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()[0] == "applied"
    with pytest.raises(AutofillConflictError, match="requires an exact reviewed profile"):
        confirm_application(
            conn,
            job_id=job_id,
            confirmed=True,
            idempotency_key="extension-no-profile-1",
            applied_via="extension",
            now=NOW,
        )
