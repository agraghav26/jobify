"""Transactional SQLite-to-YAML registry outbox."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from core.db import get_connection, transaction
from core.logger import get_logger
from tools.company_registry import registry_data_from_db, validate_registry_data


logger = get_logger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _later(seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def registry_bytes(data: dict) -> bytes:
    validate_registry_data(data)
    return yaml.safe_dump(
        data, sort_keys=False, allow_unicode=True
    ).encode("utf-8")


def registry_sha256(data: dict) -> str:
    return hashlib.sha256(registry_bytes(data)).hexdigest()


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def enqueue_registry_change(
    conn: sqlite3.Connection,
    *,
    company_id: int | None,
    change_kind: str,
) -> int:
    """Increment the global revision and append a full-snapshot outbox row.

    Callers normally invoke this inside the same transaction as the company or
    accepted-discovery configuration mutation.
    """
    state = conn.execute(
        "SELECT * FROM registry_sync_state WHERE singleton_id=1"
    ).fetchone()
    if state is None:
        raise RuntimeError("Registry sync state is not initialized")
    revision = int(state["desired_revision"] if isinstance(state, sqlite3.Row) else state[1]) + 1
    snapshot = registry_data_from_db(conn)
    now = _now()
    conn.execute(
        """INSERT INTO registry_sync_outbox (
               company_id, registry_revision, change_kind, snapshot_json,
               status, attempts, available_at, created_at
           ) VALUES (?, ?, ?, ?, 'pending', 0, ?, ?)""",
        (
            company_id, revision, change_kind,
            # Preserve the validated registry field order. The YAML digest is
            # computed from that canonical order, so reordering JSON keys here
            # would make desired_registry_sha256 differ from the acknowledged
            # file hash even though the values are identical.
            json.dumps(snapshot, ensure_ascii=False, sort_keys=False, separators=(",", ":")),
            now, now,
        ),
    )
    current_status = state["status"] if isinstance(state, sqlite3.Row) else state[5]
    next_status = "conflict" if current_status == "conflict" else "pending"
    conn.execute(
        """UPDATE registry_sync_state
           SET desired_revision=?, desired_registry_sha256=?, status=?,
               last_error=NULL, updated_at=? WHERE singleton_id=1""",
        (revision, registry_sha256(snapshot), next_status, now),
    )
    return revision


def _atomic_replace(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.sync-", suffix=".tmp", dir=path.parent
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def _retain_registry_backup(path: Path, backup_dir: Path) -> tuple[str, str]:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup = backup_dir / f"{path.stem}-pre-phase-5-3-{stamp}{path.suffix}"
    shutil.copy2(path, backup)
    digest = file_sha256(path)
    if file_sha256(backup) != digest:
        backup.unlink(missing_ok=True)
        raise RuntimeError("Registry backup checksum verification failed")
    backup.with_suffix(backup.suffix + ".sha256").write_text(
        f"{digest}  {backup.name}\n", encoding="utf-8"
    )
    return str(backup), digest


def ensure_registry_baseline(
    conn: sqlite3.Connection,
    registry_path: str | Path,
) -> dict:
    """Compare the YAML mirror with SQLite without overwriting divergence."""
    path = Path(registry_path)
    desired = registry_data_from_db(conn)
    desired_hash = registry_sha256(desired)
    now = _now()
    if not path.exists():
        _atomic_replace(path, registry_bytes(desired))
        actual_hash = file_sha256(path)
        validate_registry_data(yaml.safe_load(path.read_text(encoding="utf-8")))
        with transaction(conn):
            conn.execute(
                """UPDATE registry_sync_state
                   SET last_registry_sha256=?, desired_registry_sha256=?,
                       status='healthy', conflict_reason=NULL, last_error=NULL,
                       updated_at=? WHERE singleton_id=1""",
                (actual_hash, desired_hash, now),
            )
        return registry_sync_status(conn)
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        validated = validate_registry_data(loaded)
        normalized = {"version": validated.version, "companies": validated.companies}
        same = normalized == desired
        actual_hash = file_sha256(path)
    except (OSError, yaml.YAMLError, ValueError) as exc:
        same = False
        actual_hash = file_sha256(path) if path.exists() else None
        error = f"Registry could not be validated: {type(exc).__name__}"
    else:
        error = "Registry content differs from the SQLite projection"
    with transaction(conn):
        conn.execute(
            """UPDATE registry_sync_state
               SET last_registry_sha256=?, desired_registry_sha256=?, status=?,
                   conflict_reason=?, last_error=NULL, updated_at=?
               WHERE singleton_id=1""",
            (actual_hash, desired_hash, "healthy" if same else "conflict", None if same else error, now),
        )
    return registry_sync_status(conn)


def process_registry_outbox_once(
    *,
    db_path: str | Path,
    registry_path: str | Path,
    backup_dir: str | Path,
    owner: str,
) -> bool:
    """Process all currently pending revisions as one coalesced snapshot."""
    conn = get_connection(db_path)
    target = None
    try:
        with transaction(conn):
            sync = conn.execute(
                "SELECT * FROM registry_sync_state WHERE singleton_id=1"
            ).fetchone()
            if sync["status"] == "conflict":
                return False
            target = conn.execute(
                """SELECT * FROM registry_sync_outbox
                   WHERE status IN ('pending','retry_wait','running')
                     AND available_at <= ?
                     AND (status <> 'running' OR lease_expires_at < ?)
                   ORDER BY registry_revision DESC LIMIT 1""",
                (_now(), _now()),
            ).fetchone()
            if target is None:
                return False
            target_revision = int(target["registry_revision"])
            lease_until = _later(30)
            conn.execute(
                """UPDATE registry_sync_outbox
                   SET status='running', lease_owner=?, lease_expires_at=?, attempts=attempts+1
                   WHERE registry_revision <= ? AND status IN ('pending','retry_wait','running')""",
                (owner, lease_until, target_revision),
            )
        snapshot = json.loads(target["snapshot_json"])
        content = registry_bytes(snapshot)
        desired_hash = hashlib.sha256(content).hexdigest()
        path = Path(registry_path)

        sync = conn.execute(
            "SELECT * FROM registry_sync_state WHERE singleton_id=1"
        ).fetchone()
        if path.exists():
            actual_hash = file_sha256(path)
            known_hash = sync["last_registry_sha256"]
            if known_hash and actual_hash not in {known_hash, desired_hash}:
                with transaction(conn):
                    conn.execute(
                        """UPDATE registry_sync_state
                           SET status='conflict', conflict_reason=?, updated_at=?
                           WHERE singleton_id=1""",
                        ("Registry changed outside Jobify; explicit resolution is required", _now()),
                    )
                    conn.execute(
                        """UPDATE registry_sync_outbox SET status='pending',
                               lease_owner=NULL, lease_expires_at=NULL
                           WHERE registry_revision <= ? AND status='running'""",
                        (target_revision,),
                    )
                return False
            if not sync["backup_path"]:
                backup_path, backup_hash = _retain_registry_backup(path, Path(backup_dir))
                with transaction(conn):
                    conn.execute(
                        """UPDATE registry_sync_state SET backup_path=?, backup_sha256=?,
                               updated_at=? WHERE singleton_id=1""",
                        (backup_path, backup_hash, _now()),
                    )
        if not path.exists() or file_sha256(path) != desired_hash:
            _atomic_replace(path, content)
        reloaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        validate_registry_data(reloaded)
        if reloaded != snapshot or file_sha256(path) != desired_hash:
            raise RuntimeError("Atomic registry export did not verify")
        with transaction(conn):
            conn.execute(
                """UPDATE registry_sync_outbox
                   SET status='succeeded', yaml_sha256=?, completed_at=?,
                       lease_owner=NULL, lease_expires_at=NULL, last_error=NULL
                   WHERE registry_revision <= ? AND status='running'""",
                (desired_hash, _now(), target_revision),
            )
            remaining = conn.execute(
                """SELECT COUNT(*) FROM registry_sync_outbox
                   WHERE registry_revision > ? AND status <> 'succeeded'""",
                (target_revision,),
            ).fetchone()[0]
            conn.execute(
                """UPDATE registry_sync_state
                   SET synced_revision=?, last_registry_sha256=?, status=?,
                       conflict_reason=NULL, last_error=NULL, updated_at=?
                   WHERE singleton_id=1""",
                (target_revision, desired_hash, "pending" if remaining else "healthy", _now()),
            )
        return True
    except BaseException as exc:
        logger.warning("Registry sync attempt failed: %s", type(exc).__name__)
        if target is not None:
            attempts = int(target["attempts"]) + 1
            terminal = attempts >= 3
            with transaction(conn):
                conn.execute(
                    """UPDATE registry_sync_outbox SET status=?, available_at=?,
                           lease_owner=NULL, lease_expires_at=NULL, last_error=?
                       WHERE registry_revision <= ? AND status='running'""",
                    (
                        "failed" if terminal else "retry_wait",
                        _later(30 if attempts > 1 else 5),
                        f"{type(exc).__name__}: {str(exc)[:500]}",
                        int(target["registry_revision"]),
                    ),
                )
                conn.execute(
                    """UPDATE registry_sync_state SET status=?, last_error=?, updated_at=?
                       WHERE singleton_id=1""",
                    (
                        "failed" if terminal else "retry_wait",
                        f"{type(exc).__name__}: {str(exc)[:500]}", _now(),
                    ),
                )
        return False
    finally:
        conn.close()


def retry_registry_sync(conn: sqlite3.Connection) -> None:
    with transaction(conn):
        conn.execute(
            """UPDATE registry_sync_outbox SET status='pending', attempts=0,
                   available_at=?, lease_owner=NULL, lease_expires_at=NULL, last_error=NULL
               WHERE status IN ('failed','retry_wait')""",
            (_now(),),
        )
        conn.execute(
            """UPDATE registry_sync_state SET status='pending', last_error=NULL,
                   updated_at=? WHERE singleton_id=1 AND status <> 'conflict'""",
            (_now(),),
        )


def registry_sync_status(conn: sqlite3.Connection) -> dict:
    row = conn.execute(
        "SELECT * FROM registry_sync_state WHERE singleton_id=1"
    ).fetchone()
    counts = {
        item[0]: int(item[1]) for item in conn.execute(
            "SELECT status, COUNT(*) FROM registry_sync_outbox GROUP BY status"
        )
    }
    result = dict(row) if row else {"status": "uninitialized"}
    result.update({
        "pending_count": counts.get("pending", 0) + counts.get("retry_wait", 0),
        "failure_count": counts.get("failed", 0),
        "conflict": result.get("status") == "conflict",
    })
    return result


def force_export_database_registry(
    conn: sqlite3.Connection,
    *,
    db_path: str | Path,
    registry_path: str | Path,
    backup_dir: str | Path,
    confirm: bool = False,
) -> dict:
    """Explicitly resolve a conflict in favor of SQLite."""
    projection = registry_data_from_db(conn)
    report = {
        "source": "database",
        "company_count": len(projection["companies"]),
        "desired_sha256": registry_sha256(projection),
        "dry_run": not confirm,
    }
    if not confirm:
        return report
    with transaction(conn):
        conn.execute(
            """UPDATE registry_sync_state SET status='pending', conflict_reason=NULL,
                   last_registry_sha256=NULL, updated_at=? WHERE singleton_id=1""",
            (_now(),),
        )
        enqueue_registry_change(
            conn, company_id=None, change_kind="operator_force_export"
        )
    process_registry_outbox_once(
        db_path=db_path, registry_path=registry_path, backup_dir=backup_dir,
        owner=f"operator-{os.getpid()}",
    )
    report["dry_run"] = False
    report["registry_sync"] = registry_sync_status(conn)
    return report


def import_registry_candidates(
    conn: sqlite3.Connection,
    registry_path: str | Path,
    *,
    confirm: bool = False,
) -> dict:
    """Explicitly resolve in favor of YAML without fabricating readiness."""
    from core.company_discovery import (
        add_or_reactivate_and_enqueue, enqueue_discovery, pause_company,
    )
    from core.db import get_company_by_id, transaction as db_transaction, update_company
    from tools.company_registry import load_registry

    registry = load_registry(registry_path)
    report = {
        "source": "yaml", "company_count": len(registry.companies),
        "dry_run": not confirm,
    }
    if not confirm:
        return report
    with db_transaction(conn):
        imported_names: set[str] = set()
        for item in registry.companies:
            imported_names.add(item["name"].casefold())
            result = add_or_reactivate_and_enqueue(conn, item["name"])
            company_id = int(result["company_id"])
            current = get_company_by_id(conn, company_id)
            update_company(
                conn, company_id, industry=item["industry"], notes=item["notes"]
            )
            platform = item["ats_platform"]
            board = item["ats_slug"] if platform in {"greenhouse", "lever"} else None
            enqueue_discovery(
                conn, company_id, career_page_url=item["career_page_url"],
                platform_hint=platform if platform in {"greenhouse", "lever", "workday", "ashby", "custom", "other"} else None,
                board_id=board, trigger="registry_import", explicit=True,
            )
            if not item["watchlist"] and current["is_watchlist"]:
                pause_company(conn, company_id)
        for row in conn.execute("SELECT id, name, is_watchlist FROM companies"):
            if row["is_watchlist"] and row["name"].casefold() not in imported_names:
                pause_company(conn, int(row["id"]))
        conn.execute(
            """UPDATE registry_sync_state SET status='pending', conflict_reason=NULL,
                   last_registry_sha256=?, updated_at=? WHERE singleton_id=1""",
            (file_sha256(registry_path), _now()),
        )
        enqueue_registry_change(
            conn, company_id=None, change_kind="operator_yaml_import"
        )
    report["dry_run"] = False
    report["queued_for_verification"] = sum(1 for item in registry.companies if item["watchlist"])
    return report
