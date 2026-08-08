"""Phase 5.2 automatic migration, backup, and preservation acceptance tests."""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from core import database_safety
from core.database_safety import capture_snapshot, secure_sqlite_files
from core.db import add_company, add_job, get_connection, init_db, update_job_status
from core.migrations import latest_schema_version, migrate


def _v1_database(tmp_path: Path) -> tuple[Path, Path, int]:
    migration_dir = tmp_path / "v1-migrations"
    migration_dir.mkdir()
    source_migration = Path(__file__).resolve().parent.parent / "migrations/001_phase_5_1.sql"
    shutil.copy2(source_migration, migration_dir / source_migration.name)
    path = tmp_path / "jobify.db"
    migrate(path, migration_dir)
    conn = get_connection(path)
    company_id = add_company(
        conn, name="Migration Co", ats_platform="greenhouse",
        ats_slug="migration-co", notes="retain company notes",
    )
    job_id = add_job(
        conn, source="greenhouse", source_scope="migration-co",
        source_job_id="req-1", title="Migration Engineer", company_id=company_id,
        description="source description", location="Remote",
        job_url="https://boards.greenhouse.io/migration-co/jobs/req-1",
    )
    update_job_status(conn, job_id, "applied")
    conn.execute(
        """UPDATE jobs SET notes='retain job notes', resume_version_used='resume-v1',
                  response_received=1, relevance_score=0.9 WHERE id=?""",
        (job_id,),
    )
    conn.close()
    return path, tmp_path / "backups", job_id


def test_v1_is_backed_up_verified_and_upgraded_without_row_loss(tmp_path):
    path, backup_dir, job_id = _v1_database(tmp_path)
    before = capture_snapshot(path)

    init_db(path, backup_dir=backup_dir)

    after = capture_snapshot(path)
    assert after.version == latest_schema_version() == 6
    assert after.identity_hash == before.identity_hash
    assert after.source_job_hash == before.source_job_hash
    assert after.user_job_hash == before.user_job_hash
    assert after.application_hash == before.application_hash
    for table, count in before.table_counts.items():
        assert after.table_counts[table] == count
    conn = sqlite3.connect(path)
    row = conn.execute(
        """SELECT source_state, last_seen_at, last_seen_scrape_id,
                  closed_at_source_at FROM jobs WHERE id=?""",
        (job_id,),
    ).fetchone()
    assert row == ("open", None, None, None)
    conn.close()

    backups = list(backup_dir.glob("jobify-pre-migration-v1-to-v6-*.db"))
    assert len(backups) == 1
    backup = backups[0]
    sidecar = backup.with_suffix(".db.sha256")
    expected = sidecar.read_text(encoding="utf-8").split()[0]
    assert hashlib.sha256(backup.read_bytes()).hexdigest() == expected
    assert capture_snapshot(backup) == before
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(backup_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert stat.S_IMODE(sidecar.stat().st_mode) == 0o600

    init_db(path, backup_dir=backup_dir)
    assert list(backup_dir.glob("jobify-pre-migration-v1-to-v6-*.db")) == backups


def test_fresh_database_initializes_directly_at_v6_without_backup(tmp_path):
    path = tmp_path / "fresh.db"
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(mode=0o755)
    retained = backup_dir / "retained-pre-v6.db"
    retained.write_bytes(b"private historical fixture")
    retained.chmod(0o644)
    init_db(path, backup_dir=backup_dir)
    assert capture_snapshot(path).version == latest_schema_version()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(backup_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(retained.stat().st_mode) == 0o600
    assert list(backup_dir.glob("*.db")) == [retained]


def test_sqlite_sidecar_disappearance_during_hardening_is_benign(
    tmp_path, monkeypatch,
):
    path = tmp_path / "sidecar-race.db"
    path.write_bytes(b"database fixture")
    sidecar = Path(str(path.resolve()) + "-shm")
    sidecar.write_bytes(b"transient shared memory")
    original_open = database_safety.os.open

    def disappearing_open(target, flags, mode=0o777):
        if Path(target) == sidecar:
            sidecar.unlink()
            raise FileNotFoundError(2, os.strerror(2), str(sidecar))
        return original_open(target, flags, mode)

    monkeypatch.setattr(database_safety.os, "open", disappearing_open)

    assert secure_sqlite_files(path) == path.resolve()
    assert not sidecar.exists()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_sqlite_sidecar_hardening_uses_private_mode_and_rejects_unsafe_paths(
    tmp_path,
):
    path = tmp_path / "sidecar-safety.db"
    path.write_bytes(b"database fixture")
    wal = Path(str(path) + "-wal")
    wal.write_bytes(b"transient write log")
    wal.chmod(0o200)

    secure_sqlite_files(path)

    assert stat.S_IMODE(wal.stat().st_mode) == 0o600
    wal.unlink()
    Path(str(path) + "-shm").mkdir()
    with pytest.raises(RuntimeError, match="sidecar is not a regular file"):
        secure_sqlite_files(path)


def test_sqlite_sidecar_hardening_rejects_symlinks_without_changing_the_target(
    tmp_path,
):
    path = tmp_path / "sidecar-symlink.db"
    path.write_bytes(b"database fixture")
    unrelated = tmp_path / "unrelated-private-file"
    unrelated.write_bytes(b"must not be chmodded through a sidecar symlink")
    unrelated.chmod(0o644)
    Path(str(path.resolve()) + "-journal").symlink_to(unrelated)

    with pytest.raises(RuntimeError, match="sidecar is not a regular file"):
        secure_sqlite_files(path)

    assert stat.S_IMODE(unrelated.stat().st_mode) == 0o644


def test_concurrent_initializers_create_exactly_one_migration_backup(tmp_path):
    path, backup_dir, _job_id = _v1_database(tmp_path)
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda _index: init_db(path, backup_dir=backup_dir), range(6)))
    assert capture_snapshot(path).version == 6
    assert len(list(backup_dir.glob("jobify-pre-migration-v1-to-v6-*.db"))) == 1


def test_migration_failure_leaves_v1_unchanged(tmp_path):
    path, backup_dir, _job_id = _v1_database(tmp_path)
    before = capture_snapshot(path)
    with patch("core.database_safety.migrate", side_effect=RuntimeError("injected SQL failure")):
        with pytest.raises(RuntimeError, match="injected SQL failure"):
            init_db(path, backup_dir=backup_dir)
    assert capture_snapshot(path) == before


def test_post_verification_failure_restores_verified_v1(tmp_path):
    path, backup_dir, _job_id = _v1_database(tmp_path)
    before = capture_snapshot(path)
    with patch(
        "core.database_safety._verify_post_migration",
        side_effect=RuntimeError("injected verification failure"),
    ):
        with pytest.raises(RuntimeError, match="was restored"):
            init_db(path, backup_dir=backup_dir)
    assert capture_snapshot(path) == before
    assert len(list(backup_dir.glob("jobify-diagnostic-v1-to-v6-*.db"))) == 1


def test_diagnostic_capture_failure_still_restores_v1(tmp_path):
    path, backup_dir, _job_id = _v1_database(tmp_path)
    before = capture_snapshot(path)
    with (
        patch(
            "core.database_safety._verify_post_migration",
            side_effect=RuntimeError("injected verification failure"),
        ),
        patch(
            "core.database_safety._diagnostic_snapshot",
            side_effect=RuntimeError("injected diagnostic failure"),
        ),
    ):
        with pytest.raises(RuntimeError, match="was restored"):
            init_db(path, backup_dir=backup_dir)
    assert capture_snapshot(path) == before


def test_lifecycle_checks_and_indexes_are_present(tmp_path):
    path = tmp_path / "checks.db"
    init_db(path)
    conn = sqlite3.connect(path)
    company_id = conn.execute(
        """INSERT INTO companies (name, is_watchlist, created_at, updated_at)
           VALUES ('Checks', 1, 'now', 'now')"""
    ).lastrowid
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """INSERT INTO jobs (
                   source, source_scope, source_job_id, identity_method, title,
                   company_id, discovered_date, created_at, updated_at,
                   source_state, closed_at_source_at
               ) VALUES ('x','x','1','native_id','X',?,'now','now','now',
                         'closed_at_source',NULL)""",
            (company_id,),
        )
    indexes = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'"
        )
    }
    assert {
        "uq_jobs_source_identity", "idx_jobs_source_state_discovered",
        "idx_jobs_scope_lifecycle_seen", "idx_scrape_scope_history",
        "idx_job_source_events_history",
    } <= indexes
    conn.close()


def test_v2_backfill_uses_only_exact_complete_scope_proof(tmp_path):
    migration_dir = tmp_path / "v2-migrations"
    migration_dir.mkdir()
    source_dir = Path(__file__).resolve().parent.parent / "migrations"
    shutil.copy2(source_dir / "001_phase_5_1.sql", migration_dir / "001_phase_5_1.sql")
    shutil.copy2(source_dir / "002_source_lifecycle.sql", migration_dir / "002_source_lifecycle.sql")
    path = tmp_path / "v2.db"
    migrate(path, migration_dir)
    conn = get_connection(path)
    ready = add_company(
        conn, name="Ready", ats_platform="greenhouse", ats_slug="ready",
        last_verified="legacy-weak-time",
    )
    unsupported = add_company(
        conn, name="Unsupported", ats_platform="workday", ats_slug="tenant",
    )
    unverified = add_company(
        conn, name="Unverified", ats_platform="lever", ats_slug="unverified",
    )
    scrape_id = conn.execute(
        """INSERT INTO scrape_log (
               company_id, platform, source_scope, started_at, finished_at,
               status, snapshot_at, reconciliation_status
           ) VALUES (?, 'greenhouse', 'ready', '2026-08-01', '2026-08-01',
                     'succeeded', '2026-08-01', 'reconciled')""",
        (ready,),
    ).lastrowid
    conn.execute(
        """INSERT INTO source_scope_sync (
               source, source_scope, company_id, latest_applied_snapshot_at,
               latest_applied_scrape_id, latest_complete_snapshot_at,
               latest_complete_scrape_id, updated_at
           ) VALUES ('greenhouse','ready',?,'2026-08-01',?,'2026-08-01',?,'2026-08-01')""",
        (ready, scrape_id, scrape_id),
    )
    conn.close()

    init_db(path, backup_dir=tmp_path / "backups")
    conn = get_connection(path)
    states = {
        row["company_id"]: row for row in conn.execute(
            "SELECT * FROM company_discovery_state"
        )
    }
    assert states[ready]["state"] == "ready_to_scrape"
    assert states[ready]["verification_kind"] == "phase_5_2_snapshot"
    assert states[ready]["authoritative_scrape_id"] == scrape_id
    assert states[unsupported]["state"] == "unsupported"
    assert states[unverified]["state"] == "needs_input"
    for table in (
        "company_discovery_runs", "company_discovery_evidence",
        "company_discovery_events", "registry_sync_outbox",
    ):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    conn.close()


def test_v1_to_v3_pending_chain_rolls_back_if_003_fails(tmp_path):
    path, _backup_dir, _job_id = _v1_database(tmp_path)
    before = capture_snapshot(path)
    directory = tmp_path / "bad-chain"
    directory.mkdir()
    source_dir = Path(__file__).resolve().parent.parent / "migrations"
    shutil.copy2(source_dir / "002_source_lifecycle.sql", directory / "002_source_lifecycle.sql")
    (directory / "003_bad.sql").write_text("CREATE TABLE broken (;", encoding="utf-8")
    with pytest.raises(Exception):
        migrate(path, directory)
    assert capture_snapshot(path) == before
    conn = sqlite3.connect(path)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    assert "source_state" not in columns
    conn.close()


def test_v3_with_legitimate_history_upgrades_without_empty_history_failure(tmp_path):
    path = tmp_path / "history-v3.db"
    directory = tmp_path / "v3-migrations"
    directory.mkdir()
    source_dir = Path(__file__).resolve().parent.parent / "migrations"
    for name in (
        "001_phase_5_1.sql", "002_source_lifecycle.sql",
        "003_company_discovery.sql",
    ):
        shutil.copy2(source_dir / name, directory / name)
    migrate(path, directory)
    conn = sqlite3.connect(path)
    now = "2026-08-02T00:00:00+00:00"
    company_id = conn.execute(
        """INSERT INTO companies(name,is_watchlist,created_at,updated_at)
           VALUES ('History Co',1,?,?)""",
        (now, now),
    ).lastrowid
    conn.execute(
        """INSERT INTO company_discovery_state(
               company_id,state,reason_code,config_revision
           ) VALUES (?,'needs_input','history',0)""",
        (company_id,),
    )
    run_id = conn.execute(
        """INSERT INTO company_discovery_runs(
               company_id,trigger,input_snapshot,request_fingerprint,input_revision,
               config_revision,status,terminal_outcome,available_at,created_at,finished_at
           ) VALUES (?,'bulk','{}',?,0,0,'failed','failed',?,?,?)""",
        (company_id, "a" * 64, now, now, now),
    ).lastrowid
    conn.execute(
        """INSERT INTO company_discovery_evidence(
               run_id,company_id,confidence,evidence_kind,origin,result,observed_at
           ) VALUES (?,?,'guessed','test','test','not_found',?)""",
        (run_id, company_id, now),
    )
    conn.execute(
        """INSERT INTO company_discovery_events(
               company_id,event_kind,run_id,reason_code,occurred_at
           ) VALUES (?,'test',?,'test',?)""",
        (company_id, run_id, now),
    )
    conn.commit()
    conn.close()
    before = capture_snapshot(path)
    backups = tmp_path / "backups"
    init_db(path, backup_dir=backups)
    after = capture_snapshot(path)
    assert after.version == 6
    for table in before.table_counts:
        assert after.table_counts[table] == before.table_counts[table]
        retained_columns = before.table_columns[table]
        conn = sqlite3.connect(path)
        try:
            quoted = ",".join(f'"{name}"' for name in retained_columns)
            rows = conn.execute(f'SELECT {quoted} FROM "{table}"').fetchall()
        finally:
            conn.close()
        assert len(rows) == before.table_counts[table]
    assert len(list(backups.glob("jobify-pre-migration-v3-to-v6-*.db"))) == 1


def test_v4_active_schedule_and_application_upgrade_to_v6_without_backfill(tmp_path):
    path = tmp_path / "active-v4.db"
    directory = tmp_path / "v4-migrations"
    directory.mkdir()
    source_dir = Path(__file__).resolve().parent.parent / "migrations"
    for name in (
        "001_phase_5_1.sql", "002_source_lifecycle.sql",
        "003_company_discovery.sql", "004_scheduling_notifications.sql",
    ):
        shutil.copy2(source_dir / name, directory / name)
    migrate(path, directory)
    conn = get_connection(path)
    company_id = add_company(
        conn, name="Retained v4", ats_platform="greenhouse",
        ats_slug="retained-v4", is_watchlist=True,
    )
    job_id = add_job(
        conn, source="greenhouse", source_scope="retained-v4",
        source_job_id="job-1", title="Retained Application",
        company_id=company_id,
    )
    update_job_status(conn, job_id, "applied")
    now = "2026-08-06T04:00:00+00:00"
    conn.execute(
        """UPDATE scrape_schedule_state
           SET enabled=1, interval_minutes=240, display_timezone='Asia/Kolkata',
               next_due_at='2026-08-06T08:00:00+00:00', revision=7,
               updated_at=? WHERE singleton_id=1""",
        (now,),
    )
    conn.execute(
        """INSERT INTO scrape_schedule_events(
               event_kind, old_revision, new_revision, reason, occurred_at
           ) VALUES ('enabled', 6, 7, 'retained v4 event', ?)""",
        (now,),
    )
    conn.close()
    before = capture_snapshot(path)

    backups = tmp_path / "backups"
    init_db(path, backup_dir=backups)

    after = capture_snapshot(path)
    assert after.version == 6
    for table in before.table_counts:
        assert after.table_counts[table] == before.table_counts[table]
        assert after.table_hashes[table] == before.table_hashes[table]
    conn = sqlite3.connect(path)
    assert conn.execute(
        """SELECT enabled, interval_minutes, display_timezone, next_due_at, revision
           FROM scrape_schedule_state WHERE singleton_id=1"""
    ).fetchone() == (
        1, 240, "Asia/Kolkata", "2026-08-06T08:00:00+00:00", 7
    )
    assert conn.execute(
        "SELECT active_revision_id, revision FROM application_profile_state"
    ).fetchone() == (None, 0)
    for table in (
        "application_profile_revisions", "application_documents",
        "application_document_versions", "extension_pairings", "autofill_sessions",
        "autofill_events", "job_workflow_events", "application_submissions",
    ):
        assert conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] == 0
    conn.close()
    assert len(list(backups.glob("jobify-pre-migration-v4-to-v6-*.db"))) == 1


def test_v5_country_provenance_upgrade_preserves_profile_selection_and_preview(tmp_path):
    path = tmp_path / "active-v5.db"
    directory = tmp_path / "v5-migrations"
    directory.mkdir()
    source_dir = Path(__file__).resolve().parent.parent / "migrations"
    for name in (
        "001_phase_5_1.sql", "002_source_lifecycle.sql",
        "003_company_discovery.sql", "004_scheduling_notifications.sql",
        "005_application_profile_autofill.sql",
    ):
        shutil.copy2(source_dir / name, directory / name)
    migrate(path, directory)
    conn = get_connection(path)
    company_id = add_company(conn, name="Retained v5")
    job_id = add_job(
        conn, source="greenhouse", source_scope="retained-v5",
        source_job_id="job-5", title="Retained Preview", company_id=company_id,
    )
    now = "2026-08-08T05:30:00+00:00"
    profile_id = "11111111-1111-4111-8111-111111111111"
    pairing_id = "22222222-2222-4222-8222-222222222222"
    session_id = "33333333-3333-4333-8333-333333333333"
    empty_hash = hashlib.sha256(b"{}").hexdigest()
    conn.execute(
        """INSERT INTO application_profile_revisions(
               id,revision_number,parent_revision_id,contract_version,facts_json,
               sensitive_facts_json,facts_hash,sensitive_facts_hash,created_at,approved_at
           ) VALUES (?,1,NULL,1,'{}','{}',?,?,?,?)""",
        (profile_id, empty_hash, empty_hash, now, now),
    )
    conn.execute(
        """UPDATE application_profile_state
           SET active_revision_id=?, revision=1, updated_at=? WHERE singleton_id=1""",
        (profile_id, now),
    )
    conn.execute(
        """INSERT INTO job_application_selections(
               job_id,profile_revision_id,revision,created_at,updated_at
           ) VALUES (?,?,1,?,?)""",
        (job_id, profile_id, now, now),
    )
    conn.execute(
        """INSERT INTO extension_pairings(
               id,installation_id,extension_origin,extension_version,credential_hash,
               created_at,last_used_at
           ) VALUES (?,?,?,?,?,?,?)""",
        (
            pairing_id, "44444444-4444-4444-8444-444444444444",
            "chrome-extension://" + "a" * 32, "0.5.5", "c" * 64, now, now,
        ),
    )
    conn.execute(
        """INSERT INTO autofill_sessions(
               id,pairing_id,job_id,source,source_scope,source_job_id,
               application_origin,application_path,adapter_version,profile_revision_id,
               form_fingerprint,plan_fingerprint,preview_idempotency_hash,
               preview_payload_hash,status,expires_at,created_at,updated_at
           ) VALUES (?,?,?,'greenhouse','retained-v5','job-5',
                     'https://boards.greenhouse.io','/retained-v5/jobs/job-5',
                     'greenhouse_v1',?,?,?,?,?,'preview_ready',?,?,?)""",
        (
            session_id, pairing_id, job_id, profile_id,
            "f" * 64, "e" * 64, "d" * 64, "b" * 64,
            "2026-08-08T06:00:00+00:00", now, now,
        ),
    )
    conn.close()
    before = capture_snapshot(path)

    backups = tmp_path / "backups"
    init_db(path, backup_dir=backups)

    after = capture_snapshot(path)
    assert after.version == 6
    for table, columns in before.table_columns.items():
        assert after.table_counts[table] == before.table_counts[table]
        conn = sqlite3.connect(path)
        quoted = ",".join(f'"{name}"' for name in columns)
        order = columns[0]
        retained = database_safety._hash_rows(
            conn, f'SELECT {quoted} FROM "{table}" ORDER BY "{order}"'
        )
        conn.close()
        assert retained == before.table_hashes[table]
    conn = sqlite3.connect(path)
    assert conn.execute(
        "SELECT application_country FROM job_application_selections WHERE job_id=?",
        (job_id,),
    ).fetchone() == (None,)
    assert tuple(
        conn.execute(
            """SELECT application_country, mapping_contract_version
               FROM autofill_sessions WHERE id=?""",
            (session_id,),
        ).fetchone()
    ) == (None, None)
    conn.close()
    retained_backups = list(backups.glob("jobify-pre-migration-v5-to-v6-*.db"))
    assert len(retained_backups) == 1
    assert capture_snapshot(retained_backups[0]) == before


def test_004_failure_rolls_back_the_full_v1_pending_chain(tmp_path):
    path, _backup_dir, _job_id = _v1_database(tmp_path)
    before = capture_snapshot(path)
    directory = tmp_path / "bad-v4-chain"
    directory.mkdir()
    source_dir = Path(__file__).resolve().parent.parent / "migrations"
    shutil.copy2(source_dir / "002_source_lifecycle.sql", directory / "002_source_lifecycle.sql")
    shutil.copy2(source_dir / "003_company_discovery.sql", directory / "003_company_discovery.sql")
    (directory / "004_bad.sql").write_text("CREATE TABLE broken (;", encoding="utf-8")
    with pytest.raises(Exception):
        migrate(path, directory)
    assert capture_snapshot(path) == before


def test_006_failure_rolls_back_the_full_v1_pending_chain(tmp_path):
    path, _backup_dir, _job_id = _v1_database(tmp_path)
    before = capture_snapshot(path)
    directory = tmp_path / "bad-v6-chain"
    directory.mkdir()
    source_dir = Path(__file__).resolve().parent.parent / "migrations"
    for name in (
        "002_source_lifecycle.sql",
        "003_company_discovery.sql",
        "004_scheduling_notifications.sql",
        "005_application_profile_autofill.sql",
    ):
        shutil.copy2(source_dir / name, directory / name)
    (directory / "006_bad.sql").write_text(
        "ALTER TABLE job_application_selections ADD COLUMN broken (;",
        encoding="utf-8",
    )

    with pytest.raises(Exception):
        migrate(path, directory)

    assert capture_snapshot(path) == before
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone() == (1,)
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "source_scope_sync" not in tables
        assert "company_discovery_state" not in tables
        assert "scrape_schedule_state" not in tables
        assert "application_profile_state" not in tables
    finally:
        conn.close()


def test_country_autofill_columns_enforce_sqlite_checks(tmp_path):
    path = tmp_path / "country-checks.db"
    init_db(path)
    conn = get_connection(path)
    company_id = add_company(conn, name="Country checks")
    job_id = add_job(
        conn,
        source="greenhouse",
        source_scope="country-checks",
        source_job_id="country-job",
        title="Country Check Engineer",
        company_id=company_id,
    )
    now = "2026-08-08T06:00:00+00:00"
    profile_id = "11111111-1111-4111-8111-111111111111"
    pairing_id = "22222222-2222-4222-8222-222222222222"
    session_id = "33333333-3333-4333-8333-333333333333"
    empty_hash = hashlib.sha256(b"{}").hexdigest()
    conn.execute(
        """INSERT INTO application_profile_revisions(
               id,revision_number,parent_revision_id,contract_version,facts_json,
               sensitive_facts_json,facts_hash,sensitive_facts_hash,created_at,approved_at
           ) VALUES (?,1,NULL,1,'{}','{}',?,?,?,?)""",
        (profile_id, empty_hash, empty_hash, now, now),
    )
    conn.execute(
        """INSERT INTO job_application_selections(
               job_id,profile_revision_id,revision,created_at,updated_at
           ) VALUES (?,?,1,?,?)""",
        (job_id, profile_id, now, now),
    )
    conn.execute(
        """INSERT INTO extension_pairings(
               id,installation_id,extension_origin,extension_version,credential_hash,
               created_at,last_used_at
           ) VALUES (?,?,?,?,?,?,?)""",
        (
            pairing_id,
            "44444444-4444-4444-8444-444444444444",
            "chrome-extension://" + "a" * 32,
            "0.5.6",
            "c" * 64,
            now,
            now,
        ),
    )
    conn.execute(
        """INSERT INTO autofill_sessions(
               id,pairing_id,job_id,source,source_scope,source_job_id,
               application_origin,application_path,adapter_version,profile_revision_id,
               form_fingerprint,plan_fingerprint,preview_idempotency_hash,
               preview_payload_hash,status,expires_at,created_at,updated_at
           ) VALUES (?,?,?,'greenhouse','country-checks','country-job',
                     'https://boards.greenhouse.io','/country-checks/jobs/country-job',
                     'greenhouse_v1',?,?,?,?,?,'preview_ready',?,?,?)""",
        (
            session_id,
            pairing_id,
            job_id,
            profile_id,
            "f" * 64,
            "e" * 64,
            "d" * 64,
            "b" * 64,
            "2026-08-08T07:00:00+00:00",
            now,
            now,
        ),
    )

    assert conn.execute(
        "SELECT application_country FROM job_application_selections WHERE job_id=?",
        (job_id,),
    ).fetchone()[0] is None
    assert tuple(
        conn.execute(
            """SELECT application_country, mapping_contract_version
               FROM autofill_sessions WHERE id=?""",
            (session_id,),
        ).fetchone()
    ) == (None, None)

    conn.execute(
        "UPDATE job_application_selections SET application_country='IN' WHERE job_id=?",
        (job_id,),
    )
    conn.execute(
        """UPDATE autofill_sessions
           SET application_country='US', mapping_contract_version=2 WHERE id=?""",
        (session_id,),
    )
    assert conn.execute(
        "SELECT application_country FROM job_application_selections WHERE job_id=?",
        (job_id,),
    ).fetchone()[0] == "IN"
    assert tuple(
        conn.execute(
            """SELECT application_country, mapping_contract_version
               FROM autofill_sessions WHERE id=?""",
            (session_id,),
        ).fetchone()
    ) == ("US", 2)

    conn.execute(
        "UPDATE job_application_selections SET application_country=NULL WHERE job_id=?",
        (job_id,),
    )
    conn.execute(
        """UPDATE autofill_sessions
           SET application_country=NULL, mapping_contract_version=NULL WHERE id=?""",
        (session_id,),
    )
    assert tuple(
        conn.execute(
            """SELECT application_country, mapping_contract_version
               FROM autofill_sessions WHERE id=?""",
            (session_id,),
        ).fetchone()
    ) == (None, None)

    for invalid_country in ("in", "IND", "I1", ""):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """UPDATE job_application_selections
                   SET application_country=? WHERE job_id=?""",
                (invalid_country, job_id),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE autofill_sessions SET application_country=? WHERE id=?",
                (invalid_country, session_id),
            )

    for invalid_mapping_version in (0, -1, 1001):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """UPDATE autofill_sessions
                   SET mapping_contract_version=? WHERE id=?""",
                (invalid_mapping_version, session_id),
            )
    conn.close()
