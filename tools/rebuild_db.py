"""Verified legacy-database backup and atomic Phase 5.1 rebuild."""

from __future__ import annotations

import argparse
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path

from core.config import get_settings
from core.database_safety import create_sqlite_backup, sha256_file, verify_sqlite
from core.db import get_connection, init_db
from core.migrations import latest_schema_version
from tools.company_registry import (
    Registry,
    export_registry,
    import_registry,
    load_registry,
    registry_data_from_db,
    validate_registry_data,
)


@dataclass(frozen=True)
class RebuildReport:
    dry_run: bool
    source_companies: int
    source_jobs: int
    registry_companies: int
    backup_path: Path | None = None
    backup_sha256: str | None = None
    new_schema_version: int | None = None


def _sha256(path: Path) -> str:
    return sha256_file(path)


def _integrity(path: Path) -> str:
    try:
        verify_sqlite(path)
    except RuntimeError as exc:
        return str(exc)
    return "ok"


def _legacy_counts(path: Path) -> tuple[int, int]:
    conn = sqlite3.connect(path)
    try:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError(f"Source database failed integrity check: {path}")
        companies = int(conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0])
        jobs = int(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])
        return companies, jobs
    finally:
        conn.close()


def _registry_from_source(path: Path) -> Registry:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return validate_registry_data(registry_data_from_db(conn))
    finally:
        conn.close()


def _verified_backup(source: Path, backup_dir: Path) -> tuple[Path, str]:
    return create_sqlite_backup(
        source, backup_dir, name_prefix="jobify-pre-rebuild"
    )


def rebuild_database(
    *,
    db_path: str | Path,
    registry_path: str | Path,
    backup_dir: str | Path,
    confirm: bool = False,
    dry_run: bool = True,
    expected_companies: int | None = None,
    resolution_source: str | None = None,
    confirm_automation_history_loss: bool = False,
    confirm_application_history_loss: bool = False,
) -> RebuildReport:
    database = Path(db_path).resolve()
    registry_file = Path(registry_path).resolve()
    backups = Path(backup_dir).resolve()
    source_exists = database.exists()
    source_companies, source_jobs = _legacy_counts(database) if source_exists else (0, 0)

    if source_exists:
        safety_conn = sqlite3.connect(database)
        try:
            has_sync = safety_conn.execute(
                """SELECT COUNT(*) FROM sqlite_master
                   WHERE type='table' AND name='registry_sync_state'"""
            ).fetchone()[0]
            if has_sync:
                sync = safety_conn.execute(
                    "SELECT status FROM registry_sync_state WHERE singleton_id=1"
                ).fetchone()
                pending = safety_conn.execute(
                    """SELECT COUNT(*) FROM registry_sync_outbox
                       WHERE status <> 'succeeded'"""
                ).fetchone()[0]
                unsafe = pending or (sync and sync[0] in {"failed", "retry_wait", "conflict"})
                if unsafe and resolution_source not in {"database", "yaml"}:
                    raise RuntimeError(
                        "Rebuild refused: registry outbox or divergence is unresolved; "
                        "explicitly choose database or yaml as the source"
                    )
            has_v4 = safety_conn.execute(
                """SELECT COUNT(*) FROM sqlite_master
                   WHERE type='table' AND name='scrape_schedule_state'"""
            ).fetchone()[0]
            if has_v4:
                enabled = safety_conn.execute(
                    "SELECT enabled FROM scrape_schedule_state WHERE singleton_id=1"
                ).fetchone()
                active_leases = safety_conn.execute(
                    """SELECT COUNT(*) FROM background_worker_leases
                       WHERE name='automation_dispatcher'
                         AND julianday(expires_at) >= julianday('now')"""
                ).fetchone()[0]
                active_requests = safety_conn.execute(
                    """SELECT COUNT(*) FROM scrape_requests
                       WHERE status IN ('queued','running','cancel_requested')"""
                ).fetchone()[0]
                active_work = safety_conn.execute(
                    """SELECT COUNT(*) FROM scrape_work_items
                       WHERE status IN ('queued','running','retry_wait')"""
                ).fetchone()[0]
                active_delivery = safety_conn.execute(
                    """SELECT COUNT(*) FROM notification_digests
                       WHERE status IN ('queued','running','retry_wait')"""
                ).fetchone()[0]
                history = sum(int(safety_conn.execute(
                    f'SELECT COUNT(*) FROM "{table}"'
                ).fetchone()[0]) for table in (
                    "scrape_requests", "scrape_execution_events",
                    "job_notification_events", "notification_inbox",
                    "notification_digests", "notification_delivery_attempts",
                ))
                unsafe_automation = bool(
                    (enabled and enabled[0]) or active_leases or active_requests
                    or active_work or active_delivery or history
                )
                if unsafe_automation and confirm and not confirm_automation_history_loss:
                    raise RuntimeError(
                        "Rebuild refused: scheduling, automation work, delivery, or "
                        "database-only history would be discarded; pass the explicit "
                        "automation-history-loss confirmation"
                    )
            has_v5 = safety_conn.execute(
                """SELECT COUNT(*) FROM sqlite_master
                   WHERE type='table' AND name='application_profile_revisions'"""
            ).fetchone()[0]
            if has_v5:
                private_history = sum(int(safety_conn.execute(
                    f'SELECT COUNT(*) FROM "{table}"'
                ).fetchone()[0]) for table in (
                    "application_profile_revisions", "application_documents",
                    "application_document_versions", "job_application_selections",
                    "extension_pairing_attempts", "extension_pairings",
                    "autofill_sessions", "autofill_events", "job_workflow_events",
                    "application_submissions",
                ))
                if private_history and confirm and not confirm_application_history_loss:
                    raise RuntimeError(
                        "Rebuild refused: application-profile, document, pairing, "
                        "autofill, or confirmed-submission history would be discarded; "
                        "pass the explicit application-history-loss confirmation"
                    )
        finally:
            safety_conn.close()

    if resolution_source == "database" and source_exists:
        registry = _registry_from_source(database)
    elif registry_file.exists():
        registry = load_registry(registry_file)
    elif not source_exists:
        raise FileNotFoundError(
            f"Neither database nor company registry exists: {database}, {registry_file}"
        )
    else:
        registry = _registry_from_source(database)
    if expected_companies is not None and len(registry.companies) != expected_companies:
        raise RuntimeError(
            f"Expected {expected_companies} registry companies, found {len(registry.companies)}"
        )
    if dry_run or not confirm:
        return RebuildReport(
            True, source_companies, source_jobs, len(registry.companies)
        )

    # First materialize/validate the canonical private registry.
    if resolution_source == "database" or not registry_file.exists():
        legacy_conn = sqlite3.connect(database)
        legacy_conn.row_factory = sqlite3.Row
        try:
            export_registry(legacy_conn, registry_file)
        finally:
            legacy_conn.close()
        registry = load_registry(registry_file)

    if source_exists:
        backup_path, backup_hash = _verified_backup(database, backups)
    else:
        backup_path, backup_hash = None, None

    database.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{database.name}.rebuild-", suffix=".db", dir=database.parent
    )
    os.close(descriptor)
    temp_path = Path(temp_name)
    try:
        # mkstemp creates an empty file, which the migration runner can initialize.
        init_db(temp_path, backup_dir=backups)
        new_conn = get_connection(temp_path)
        try:
            imported = import_registry(new_conn, registry)
            new_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            new_conn.close()

        verify_conn = sqlite3.connect(temp_path)
        try:
            integrity = verify_conn.execute("PRAGMA integrity_check").fetchone()[0]
            company_count = int(verify_conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0])
            job_count = int(verify_conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])
            version = int(verify_conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            verify_conn.close()
        if integrity != "ok":
            raise RuntimeError("Replacement database failed integrity verification")
        if imported != len(registry.companies) or company_count != len(registry.companies):
            raise RuntimeError("Replacement company count does not match registry")
        if job_count != 0:
            raise RuntimeError("Replacement database unexpectedly contains jobs")
        if version != latest_schema_version():
            raise RuntimeError("Replacement database is not on the latest schema")
        if backup_path is not None:
            if _sha256(backup_path) != backup_hash or _integrity(backup_path) != "ok":
                raise RuntimeError("Backup changed during rebuild")

        # Remove closed legacy WAL sidecars before replacing the main file.
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(database) + suffix)
            if sidecar.exists():
                sidecar.unlink()
        os.replace(temp_path, database)
        # fsync the containing directory so the rename is durable.
        directory_fd = os.open(database.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

        return RebuildReport(
            False, source_companies, source_jobs, len(registry.companies),
            backup_path, backup_hash, version,
        )
    finally:
        if temp_path.exists():
            temp_path.unlink()


def main() -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(
        description="Back up and rebuild Jobify from the private company registry"
    )
    parser.add_argument("--db-path", default=settings.db_path)
    parser.add_argument("--registry", default=str(settings.registry_path))
    parser.add_argument("--backup-dir", default=str(settings.backup_dir))
    parser.add_argument(
        "--confirm-rebuild", action="store_true",
        help="Perform the atomic rebuild (without this flag the command is a dry-run)",
    )
    parser.add_argument(
        "--expected-companies", type=int,
        help="Optional guard for a known private registry size",
    )
    parser.add_argument(
        "--resolution-source", choices=("database", "yaml"),
        help="Required when registry sync is pending, failed, or divergent",
    )
    parser.add_argument(
        "--confirm-automation-history-loss", action="store_true",
        help="Explicitly allow discarding v4 schedule, execution, and notification history",
    )
    parser.add_argument(
        "--confirm-application-history-loss", action="store_true",
        help=(
            "Explicitly allow discarding v5 application profiles, managed-document "
            "metadata, pairings, autofill history, and submission confirmations"
        ),
    )
    args = parser.parse_args()
    report = rebuild_database(
        db_path=args.db_path,
        registry_path=args.registry,
        backup_dir=args.backup_dir,
        confirm=args.confirm_rebuild,
        dry_run=not args.confirm_rebuild,
        expected_companies=args.expected_companies,
        resolution_source=args.resolution_source,
        confirm_automation_history_loss=args.confirm_automation_history_loss,
        confirm_application_history_loss=args.confirm_application_history_loss,
    )
    if report.dry_run:
        print(
            "DRY RUN: source has "
            f"{report.source_companies} companies/{report.source_jobs} jobs; "
            f"validated {report.registry_companies} registry companies."
        )
        print("Re-run with --confirm-rebuild to create a verified backup and replace the database.")
    else:
        print(
            f"Rebuilt {args.db_path}: {report.registry_companies} companies, 0 jobs, "
            f"schema {report.new_schema_version}."
        )
        if report.backup_path:
            print(f"Verified backup retained at {report.backup_path}")
            print(f"Backup SHA-256: {report.backup_sha256}")
        else:
            print("Created a fresh database; no previous database required backup.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
