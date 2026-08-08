"""Verified SQLite backups and safe automatic versioned migrations."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from core.logger import get_logger
from core.migrations import latest_schema_version, migrate


logger = get_logger(__name__)


def _secure_sqlite_sidecar(sidecar: Path) -> None:
    """Tighten one transient SQLite sidecar without racing its removal."""
    try:
        metadata = sidecar.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(metadata.st_mode):
        raise RuntimeError(f"SQLite sidecar is not a regular file: {sidecar}")

    common_flags = getattr(os, "O_CLOEXEC", 0)
    common_flags |= getattr(os, "O_NOFOLLOW", 0)
    common_flags |= getattr(os, "O_NONBLOCK", 0)
    descriptor = None
    permission_error = None
    for access_mode in (os.O_RDONLY, os.O_WRONLY):
        try:
            descriptor = os.open(sidecar, access_mode | common_flags)
            break
        except FileNotFoundError:
            # WAL and shared-memory files disappear when SQLite closes the final
            # connection. Their removal between lstat() and open() is expected.
            return
        except PermissionError as error:
            # Either owner-read or owner-write access is sufficient to obtain a
            # stable descriptor and repair an overly restrictive sidecar mode.
            permission_error = error
        except OSError as error:
            try:
                current = sidecar.lstat()
            except FileNotFoundError:
                return
            if not stat.S_ISREG(current.st_mode):
                raise RuntimeError(
                    f"SQLite sidecar is not a regular file: {sidecar}"
                ) from error
            raise
    if descriptor is None:
        if permission_error is not None:
            raise permission_error
        raise RuntimeError(f"SQLite sidecar could not be secured: {sidecar}")
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise RuntimeError(f"SQLite sidecar is not a regular file: {sidecar}")
        os.fchmod(descriptor, 0o600)
    finally:
        os.close(descriptor)


def secure_private_directory(path: str | Path) -> Path:
    """Create a single-user backup tree and tighten retained backup material."""
    directory = Path(path).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not directory.is_dir():
        raise RuntimeError(f"Private runtime path is not a directory: {directory}")
    directory.chmod(0o700)
    # BACKUP_DIR is a dedicated private-data boundary. Harden retained migration,
    # registry, and private-data bundles as well as newly-created files so an
    # upgrade does not leave older user data readable under a permissive umask.
    for root, child_directories, child_files in os.walk(directory, followlinks=False):
        root_path = Path(root)
        for name in child_directories:
            child = root_path / name
            if child.is_symlink():
                raise RuntimeError(f"Private backup tree contains a symlink: {child}")
            child.chmod(0o700)
        for name in child_files:
            child = root_path / name
            if child.is_symlink() or not child.is_file():
                raise RuntimeError(f"Private backup tree contains an unsafe file: {child}")
            child.chmod(0o600)
    return directory


def secure_sqlite_files(
    path: str | Path,
    *,
    create: bool = False,
) -> Path:
    """Enforce mode 0600 for a SQLite database and any present WAL sidecars."""
    database = Path(path).expanduser().resolve()
    if create and not database.exists():
        descriptor = os.open(database, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(descriptor)
    if database.exists():
        if not database.is_file():
            raise RuntimeError(f"SQLite path is not a regular file: {database}")
        database.chmod(0o600)
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(database) + suffix)
        _secure_sqlite_sidecar(sidecar)
    return database


@dataclass(frozen=True)
class DatabaseSnapshot:
    version: int
    table_counts: dict[str, int]
    identity_hash: str
    source_job_hash: str
    user_job_hash: str
    application_hash: str
    table_columns: dict[str, tuple[str, ...]]
    table_hashes: dict[str, str]


@dataclass(frozen=True)
class VerifiedBackup:
    path: Path
    sha256: str
    snapshot: DatabaseSnapshot


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_sqlite(path: str | Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"SQLite integrity check failed: {integrity}")
        foreign_keys = conn.execute("PRAGMA foreign_key_check").fetchall()
        if foreign_keys:
            raise RuntimeError(f"SQLite foreign-key check failed: {foreign_keys[:5]}")
    finally:
        conn.close()


def _hash_rows(conn: sqlite3.Connection, sql: str) -> str:
    digest = hashlib.sha256()
    for row in conn.execute(sql):
        encoded = json.dumps(
            list(row), ensure_ascii=False, separators=(",", ":"), default=str
        ).encode("utf-8")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
    return digest.hexdigest()


def capture_snapshot(path: str | Path) -> DatabaseSnapshot:
    """Capture migration invariants without inventing lifecycle evidence."""
    verify_sqlite(path)
    conn = sqlite3.connect(str(path))
    try:
        tables = [
            row[0]
            for row in conn.execute(
                """SELECT name FROM sqlite_master
                   WHERE type='table' AND name NOT LIKE 'sqlite_%'
                   ORDER BY name"""
            )
        ]
        counts = {
            table: int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
            for table in tables
        }
        table_columns: dict[str, tuple[str, ...]] = {}
        table_hashes: dict[str, str] = {}
        for table in tables:
            columns = tuple(
                row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')
            )
            table_columns[table] = columns
            quoted = ", ".join('"' + name.replace('"', '""') + '"' for name in columns)
            pk = [
                row[1] for row in sorted(
                    conn.execute(f'PRAGMA table_info("{table}")'), key=lambda item: item[5]
                ) if row[5]
            ]
            order = pk or list(columns)
            order_sql = ", ".join('"' + name.replace('"', '""') + '"' for name in order)
            table_hashes[table] = _hash_rows(
                conn, f'SELECT {quoted} FROM "{table}" ORDER BY {order_sql}'
            )
        identity_hash = _hash_rows(
            conn,
            """SELECT id, source, source_scope, source_job_id, identity_method,
                      company_id
               FROM jobs ORDER BY id""",
        )
        source_job_hash = _hash_rows(
            conn,
            """SELECT id, title, description, location, salary_range, job_url,
                      posted_date, discovered_date, created_at, updated_at
               FROM jobs ORDER BY id""",
        )
        user_job_hash = _hash_rows(
            conn,
            """SELECT id, status, applied_date, resume_version_used, notes,
                      response_received, response_date, relevance_score
               FROM jobs ORDER BY id""",
        )
        application_hash = _hash_rows(
            conn, "SELECT * FROM applications ORDER BY id"
        )
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        return DatabaseSnapshot(
            version, counts, identity_hash, source_job_hash, user_job_hash,
            application_hash, table_columns, table_hashes
        )
    finally:
        conn.close()


def create_sqlite_backup(
    source: str | Path,
    backup_dir: str | Path,
    *,
    name_prefix: str,
) -> tuple[Path, str]:
    """Create an online integrity-checked SQLite backup with a checksum sidecar."""
    source_path = Path(source).resolve()
    directory = secure_private_directory(backup_dir)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup_path = directory / f"{name_prefix}-{timestamp}.db"
    suffix = 1
    while True:
        try:
            descriptor = os.open(
                backup_path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600
            )
            os.close(descriptor)
            break
        except FileExistsError:
            backup_path = directory / f"{name_prefix}-{timestamp}-{suffix}.db"
            suffix += 1

    source_conn = sqlite3.connect(str(source_path), timeout=30)
    backup_conn = sqlite3.connect(str(backup_path), timeout=30)
    try:
        source_conn.backup(backup_conn)
    finally:
        backup_conn.close()
        source_conn.close()
    secure_sqlite_files(backup_path)
    verify_sqlite(backup_path)
    digest = sha256_file(backup_path)
    sidecar = backup_path.with_suffix(".db.sha256")
    sidecar.write_text(
        f"{digest}  {backup_path.name}\n", encoding="utf-8"
    )
    sidecar.chmod(0o600)
    return backup_path, digest


def create_verified_backup(
    source: str | Path,
    backup_dir: str | Path,
    *,
    name_prefix: str,
) -> VerifiedBackup:
    source_path = Path(source).resolve()
    before = capture_snapshot(source_path)
    backup_path, digest = create_sqlite_backup(
        source_path, backup_dir, name_prefix=name_prefix
    )
    backup_snapshot = capture_snapshot(backup_path)
    if backup_snapshot != before:
        raise RuntimeError("Verified backup does not match the active database snapshot")
    return VerifiedBackup(backup_path, digest, backup_snapshot)


def _verify_post_migration(
    path: Path,
    before: DatabaseSnapshot,
    expected_version: int,
) -> None:
    after = capture_snapshot(path)
    if after.version != expected_version:
        raise RuntimeError(
            f"Expected schema {expected_version} after migration, found {after.version}"
        )
    for table, count in before.table_counts.items():
        if after.table_counts.get(table) != count:
            raise RuntimeError(
                f"Migration changed row count for {table}: "
                f"{count} -> {after.table_counts.get(table)}"
            )
        columns = before.table_columns[table]
        conn = sqlite3.connect(str(path))
        try:
            quoted = ", ".join('"' + name.replace('"', '""') + '"' for name in columns)
            info = list(conn.execute(f'PRAGMA table_info("{table}")'))
            pk = [row[1] for row in sorted(info, key=lambda item: item[5]) if row[5]]
            order = pk or list(columns)
            order_sql = ", ".join(
                '"' + name.replace('"', '""') + '"' for name in order
            )
            retained_hash = _hash_rows(
                conn, f'SELECT {quoted} FROM "{table}" ORDER BY {order_sql}'
            )
        finally:
            conn.close()
        if retained_hash != before.table_hashes[table]:
            raise RuntimeError(f"Migration changed retained content in {table}")
    if after.identity_hash != before.identity_hash:
        raise RuntimeError("Migration changed retained job identities")
    if after.source_job_hash != before.source_job_hash:
        raise RuntimeError("Migration changed source-owned job data")
    if after.user_job_hash != before.user_job_hash:
        raise RuntimeError("Migration changed user-owned job data")
    if after.application_hash != before.application_hash:
        raise RuntimeError("Migration changed application data")
    # Phase 5.3's no-fabricated-history invariant applies only when the source
    # database predates v3. A live v3 database is expected to contain discovery
    # evidence, runs, events, and registry-outbox history.
    if expected_version >= 3:
        conn = sqlite3.connect(str(path))
        try:
            companies = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
            states = conn.execute(
                "SELECT COUNT(*) FROM company_discovery_state"
            ).fetchone()[0]
            if states != companies:
                raise RuntimeError("Migration did not create exactly one discovery state per company")
            if before.version < 3:
                for table in (
                    "company_discovery_runs", "company_discovery_evidence",
                    "company_discovery_events", "registry_sync_outbox",
                ):
                    if conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]:
                        raise RuntimeError(f"Migration fabricated {table} history")
            invalid_ready = conn.execute(
                """SELECT COUNT(*)
                   FROM company_discovery_state d
                   LEFT JOIN source_scope_sync s
                     ON s.company_id=d.company_id
                    AND lower(s.source)=d.accepted_platform
                    AND lower(s.source_scope)=d.accepted_board_id
                   LEFT JOIN scrape_log sl ON sl.id=s.latest_complete_scrape_id
                   WHERE d.state='ready_to_scrape'
                     AND (s.company_id IS NULL OR sl.reconciliation_status <> 'reconciled')"""
            ).fetchone()[0]
            if invalid_ready:
                raise RuntimeError("Migration created readiness without Phase 5.2 proof")
        finally:
            conn.close()
    if expected_version >= 4 and before.version < 4:
        conn = sqlite3.connect(str(path))
        try:
            schedule = conn.execute(
                "SELECT enabled, interval_minutes, next_due_at FROM scrape_schedule_state"
            ).fetchall()
            if len(schedule) != 1 or tuple(schedule[0]) != (0, 240, None):
                raise RuntimeError("Migration did not create one disabled four-hour schedule")
            for table in (
                "scrape_schedule_events", "scrape_requests", "scrape_request_targets",
                "scrape_work_items", "scrape_execution_events",
                "job_notification_events", "notification_inbox", "notification_digests",
                "notification_digest_items", "notification_delivery_attempts",
            ):
                if conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]:
                    raise RuntimeError(f"Migration fabricated {table} history")
            linked_legacy = conn.execute(
                """SELECT COUNT(*) FROM scrape_log
                   WHERE scrape_work_item_id IS NOT NULL OR attempt_number IS NOT NULL"""
            ).fetchone()[0]
            if linked_legacy:
                raise RuntimeError("Migration linked legacy scrape history to fabricated work")
            channel = conn.execute(
                """SELECT configured, enabled, activation_event_id, health
                   FROM notification_channel_state WHERE channel='telegram'"""
            ).fetchone()
            if channel is None or tuple(channel) != (0, 0, None, "disabled"):
                raise RuntimeError("Migration did not create disabled Telegram state")
        finally:
            conn.close()
    if expected_version >= 5 and before.version < 5:
        conn = sqlite3.connect(str(path))
        try:
            state = conn.execute(
                """SELECT active_revision_id, revision
                   FROM application_profile_state WHERE singleton_id=1"""
            ).fetchall()
            if len(state) != 1 or tuple(state[0]) != (None, 0):
                raise RuntimeError(
                    "Migration did not create one inactive application-profile state"
                )
            for table in (
                "application_profile_revisions",
                "application_documents",
                "application_document_versions",
                "application_profile_document_defaults",
                "job_application_selections",
                "extension_pairing_attempts",
                "extension_pairings",
                "autofill_sessions",
                "autofill_events",
                "job_workflow_events",
                "application_submissions",
            ):
                if conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]:
                    raise RuntimeError(f"Migration fabricated {table} history")
        finally:
            conn.close()
    if expected_version >= 6 and before.version < 6:
        conn = sqlite3.connect(str(path))
        try:
            expected_columns = {
                "job_application_selections": ("application_country",),
                "autofill_sessions": (
                    "application_country", "mapping_contract_version",
                ),
            }
            for table, added_columns in expected_columns.items():
                columns = {
                    row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')
                }
                for column in added_columns:
                    if column not in columns:
                        raise RuntimeError(
                            f"Migration did not add {column} provenance to {table}"
                        )
                    if conn.execute(
                        f'''SELECT COUNT(*) FROM "{table}"
                            WHERE "{column}" IS NOT NULL'''
                    ).fetchone()[0]:
                        raise RuntimeError(
                            f"Migration fabricated {column} history in {table}"
                        )
        finally:
            conn.close()


@contextmanager
def migration_lock(db_path: str | Path, backup_dir: str | Path) -> Iterator[None]:
    directory = secure_private_directory(backup_dir)
    resolved = str(Path(db_path).resolve())
    key = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:20]
    lock_path = directory / f".migration-{key}.lock"
    with lock_path.open("a+b") as handle:
        lock_path.chmod(0o600)
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _database_version(path: Path) -> int:
    conn = sqlite3.connect(str(path))
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def _diagnostic_snapshot(path: Path, backup_dir: Path, from_version: int, to_version: int) -> Path:
    report = create_verified_backup(
        path,
        backup_dir,
        name_prefix=f"jobify-diagnostic-v{from_version}-to-v{to_version}",
    )
    return report.path


def _restore_verified_backup(active: Path, backup: VerifiedBackup) -> None:
    if sha256_file(backup.path) != backup.sha256:
        raise RuntimeError("Retained migration backup checksum changed before restore")
    verify_sqlite(backup.path)
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{active.name}.restore-", suffix=".db", dir=active.parent
    )
    os.close(descriptor)
    temp_path = Path(temp_name)
    try:
        shutil.copy2(backup.path, temp_path)
        verify_sqlite(temp_path)
        if capture_snapshot(temp_path) != backup.snapshot:
            raise RuntimeError("Restore copy does not match retained migration backup")
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(active) + suffix)
            if sidecar.exists():
                sidecar.unlink()
        os.replace(temp_path, active)
        directory_fd = os.open(active.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        verify_sqlite(active)
        if capture_snapshot(active) != backup.snapshot:
            raise RuntimeError("Restored active database failed snapshot verification")
    finally:
        if temp_path.exists():
            temp_path.unlink()


def migrate_with_verified_backup(
    db_path: str | Path,
    *,
    backup_dir: str | Path,
) -> int:
    """Migrate a database, backing up any existing versioned schema first."""
    path = Path(db_path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    latest = latest_schema_version()
    with migration_lock(path, backup_dir):
        # Reserve new databases with a private mode before SQLite writes any
        # application data. Existing files are tightened before migration or
        # backup so later profile/sensitive facts never inherit a permissive umask.
        secure_sqlite_files(path, create=True)
        # Another initializer may have completed while this process waited.
        current = _database_version(path) if path.exists() else 0
        if current >= latest:
            version = migrate(path)
            secure_sqlite_files(path)
            return version
        if current == 0:
            # migrate() retains its refusal for unversioned legacy user tables.
            version = migrate(path)
            secure_sqlite_files(path)
            return version

        verify_sqlite(path)
        before = capture_snapshot(path)
        backup = create_verified_backup(
            path,
            backup_dir,
            name_prefix=f"jobify-pre-migration-v{current}-to-v{latest}",
        )
        logger.info("Verified pre-migration backup retained at %s", backup.path)
        try:
            version = migrate(path)
        except BaseException:
            # SQL migrations are transactional; prove that the active v1 image
            # remains exactly as it was before surfacing the failure.
            if capture_snapshot(path) != before:
                raise RuntimeError("Failed migration did not leave the source database unchanged")
            raise
        try:
            _verify_post_migration(path, before, latest)
        except BaseException as verification_error:
            try:
                diagnostic = _diagnostic_snapshot(path, Path(backup_dir), current, latest)
                logger.error("Post-migration verification failed; diagnostic retained at %s", diagnostic)
            except BaseException:
                # Diagnostic capture is valuable but must never prevent restore.
                logger.exception("Could not retain a diagnostic post-migration snapshot")
            try:
                _restore_verified_backup(path, backup)
            except BaseException as restore_error:
                raise RuntimeError(
                    "Post-migration verification failed and automatic restore also failed"
                ) from restore_error
            raise RuntimeError(
                "Post-migration verification failed; the verified pre-migration database was restored"
            ) from verification_error
        secure_sqlite_files(path)
        return version
