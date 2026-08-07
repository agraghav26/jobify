"""Safety tests for private registry validation and atomic rebuilds."""

from __future__ import annotations

import hashlib
import sqlite3
import uuid

import pytest

from core.db import add_company, add_job, get_connection, init_db
from core.migrations import latest_schema_version
from tools.company_registry import (
    RegistryValidationError,
    export_registry,
    load_registry,
    validate_registry_data,
)
from tools.rebuild_db import rebuild_database


def test_registry_rejects_empty_and_duplicate_names():
    with pytest.raises(RegistryValidationError, match="cannot be empty"):
        validate_registry_data({"version": 1, "companies": [{"name": "  "}]})
    with pytest.raises(RegistryValidationError, match="Duplicate"):
        validate_registry_data({
            "version": 1,
            "companies": [{"name": "Acme"}, {"name": "acme"}],
        })


def test_verified_rebuild_preserves_backup_and_discards_only_active_jobs(tmp_path):
    db_path = tmp_path / "jobify.db"
    registry_path = tmp_path / "company_registry.yaml"
    backup_dir = tmp_path / "backups"
    init_db(db_path)
    conn = get_connection(db_path)
    for index in range(3):
        company_id = add_company(
            conn, name=f"Company {index}", ats_platform="greenhouse",
            ats_slug=f"company-{index}", is_watchlist=index != 2,
            career_page_url=f"https://boards.greenhouse.io/company-{index}",
            last_verified="2026-08-01T00:00:00+00:00",
            notes=f"note-{index}",
        )
        add_job(
            conn, source="greenhouse", source_scope=f"company-{index}",
            source_job_id=f"job-{index}", title="Engineer", company_id=company_id,
        )
    export_registry(conn, registry_path)
    conn.close()

    dry_run = rebuild_database(
        db_path=db_path, registry_path=registry_path, backup_dir=backup_dir,
        expected_companies=3,
    )
    assert dry_run.dry_run is True
    assert list(backup_dir.glob("*.db")) == []

    report = rebuild_database(
        db_path=db_path, registry_path=registry_path, backup_dir=backup_dir,
        expected_companies=3, confirm=True, dry_run=False,
    )
    assert report.backup_path is not None
    before = hashlib.sha256(report.backup_path.read_bytes()).hexdigest()
    assert before == report.backup_sha256

    active = sqlite3.connect(db_path)
    assert active.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert active.execute("PRAGMA user_version").fetchone()[0] == latest_schema_version()
    assert active.execute("SELECT COUNT(*) FROM companies").fetchone()[0] == 3
    assert active.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    assert active.execute("SELECT COUNT(*) FROM companies WHERE is_watchlist=1").fetchone()[0] == 2
    active.close()

    backup = sqlite3.connect(report.backup_path)
    assert backup.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert backup.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 3
    backup.close()
    assert hashlib.sha256(report.backup_path.read_bytes()).hexdigest() == before

    registry = load_registry(registry_path)
    assert len(registry.companies) == 3
    assert registry.companies[0]["last_verified"] == "2026-08-01T00:00:00+00:00"


def test_fresh_registry_build_needs_no_backup(tmp_path):
    db_path = tmp_path / "fresh.db"
    registry_path = tmp_path / "registry.yaml"
    registry_path.write_text(
        """version: 1
companies:
  - name: Fresh Co
    watchlist: true
    ats_platform: lever
    ats_slug: fresh-co
    career_page_url: https://jobs.lever.co/fresh-co
""",
        encoding="utf-8",
    )
    report = rebuild_database(
        db_path=db_path,
        registry_path=registry_path,
        backup_dir=tmp_path / "backups",
        confirm=True,
        dry_run=False,
    )
    assert report.backup_path is None
    conn = sqlite3.connect(db_path)
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    conn.close()


def test_rebuild_requires_explicit_application_history_loss_confirmation(tmp_path):
    db_path = tmp_path / "jobify.db"
    registry_path = tmp_path / "registry.yaml"
    backup_dir = tmp_path / "backups"
    init_db(db_path, backup_dir=backup_dir)
    conn = get_connection(db_path)
    add_company(conn, name="Private Profile Co", is_watchlist=True)
    export_registry(conn, registry_path)
    revision_id = str(uuid.uuid4())
    empty_hash = hashlib.sha256(b"{}").hexdigest()
    now = "2026-08-06T00:00:00+00:00"
    conn.execute(
        """INSERT INTO application_profile_revisions(
               id, revision_number, contract_version, facts_json,
               sensitive_facts_json, facts_hash, sensitive_facts_hash,
               created_at, approved_at
           ) VALUES (?, 1, 1, '{}', '{}', ?, ?, ?, ?)""",
        (revision_id, empty_hash, empty_hash, now, now),
    )
    conn.execute(
        """UPDATE application_profile_state
           SET active_revision_id=?, revision=1, updated_at=? WHERE singleton_id=1""",
        (revision_id, now),
    )
    conn.close()

    with pytest.raises(RuntimeError, match="application-profile"):
        rebuild_database(
            db_path=db_path, registry_path=registry_path, backup_dir=backup_dir,
            confirm=True, dry_run=False,
        )

    report = rebuild_database(
        db_path=db_path, registry_path=registry_path, backup_dir=backup_dir,
        confirm=True, dry_run=False, confirm_application_history_loss=True,
    )
    assert report.new_schema_version == latest_schema_version()
