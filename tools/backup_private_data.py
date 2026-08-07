"""Create a verified local backup of SQLite plus managed application documents."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from core.config import get_settings
from core.database_safety import (
    capture_snapshot,
    create_verified_backup,
    secure_private_directory,
    sha256_file,
)


@dataclass(frozen=True)
class PrivateDataBackup:
    path: Path
    database_sha256: str
    manifest_sha256: str
    document_count: int


def _safe_storage_path(root: Path, storage_key: str) -> Path:
    if not storage_key or Path(storage_key).name != storage_key:
        raise RuntimeError("Managed document metadata contains an unsafe storage key")
    candidate = (root / storage_key).resolve()
    if candidate.parent != root:
        raise RuntimeError("Managed document metadata escaped the document directory")
    return candidate


def create_private_data_backup(
    *,
    db_path: str | Path,
    documents_dir: str | Path,
    backup_dir: str | Path,
) -> PrivateDataBackup:
    """Back up one consistent DB snapshot and every available immutable document."""
    database = Path(db_path).resolve()
    document_root = Path(documents_dir).resolve()
    destination_root = secure_private_directory(backup_dir)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    final_path = destination_root / f"jobify-private-data-{timestamp}"
    staging = Path(tempfile.mkdtemp(prefix=".jobify-private-data-", dir=destination_root))
    try:
        report = create_verified_backup(
            database, staging, name_prefix="jobify"
        )
        database_copy = staging / "jobify.db"
        os.replace(report.path, database_copy)
        sidecar = report.path.with_suffix(".db.sha256")
        if sidecar.exists():
            sidecar.unlink()
        if capture_snapshot(database_copy) != report.snapshot:
            raise RuntimeError("Private backup database snapshot verification failed")

        conn = sqlite3.connect(str(database_copy))
        conn.row_factory = sqlite3.Row
        try:
            has_documents = conn.execute(
                """SELECT EXISTS(
                       SELECT 1 FROM sqlite_master
                       WHERE type='table' AND name='application_document_versions'
                   )"""
            ).fetchone()[0]
            rows = conn.execute(
                """SELECT id, document_id, version_number, original_filename,
                          media_type, byte_size, sha256, storage_key
                   FROM application_document_versions
                   WHERE import_state='available'
                   ORDER BY document_id, version_number, id"""
            ).fetchall() if has_documents else []
            schema_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            conn.close()

        copied_root = staging / "documents"
        copied_root.mkdir(mode=0o700)
        documents: list[dict] = []
        for row in rows:
            source = _safe_storage_path(document_root, str(row["storage_key"]))
            if not source.is_file():
                raise RuntimeError(f"Managed document is missing for version {row['id']}")
            if source.stat().st_size != int(row["byte_size"]):
                raise RuntimeError(f"Managed document size changed for version {row['id']}")
            if sha256_file(source) != str(row["sha256"]):
                raise RuntimeError(f"Managed document hash changed for version {row['id']}")
            target = copied_root / str(row["storage_key"])
            shutil.copyfile(source, target)
            target.chmod(0o600)
            if sha256_file(target) != str(row["sha256"]):
                raise RuntimeError(f"Copied document failed verification for version {row['id']}")
            documents.append({key: row[key] for key in row.keys()})

        manifest = {
            "format_version": 1,
            "schema_version": schema_version,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "database": {
                "filename": database_copy.name,
                "sha256": sha256_file(database_copy),
            },
            "documents": documents,
        }
        manifest_path = staging / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        manifest_path.chmod(0o600)
        manifest_sha = sha256_file(manifest_path)
        manifest_sidecar = staging / "manifest.json.sha256"
        manifest_sidecar.write_text(
            f"{manifest_sha}  manifest.json\n", encoding="utf-8"
        )
        manifest_sidecar.chmod(0o600)
        os.replace(staging, final_path)
        final_path.chmod(0o700)
        directory_fd = os.open(destination_root, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return PrivateDataBackup(
            final_path, manifest["database"]["sha256"], manifest_sha, len(documents)
        )
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def main() -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(
        description="Back up Jobify SQLite data and managed application documents"
    )
    parser.add_argument("--db-path", default=settings.db_path)
    parser.add_argument(
        "--documents-dir", default=str(settings.application_documents_dir)
    )
    parser.add_argument("--backup-dir", default=str(settings.backup_dir))
    args = parser.parse_args()
    report = create_private_data_backup(
        db_path=args.db_path,
        documents_dir=args.documents_dir,
        backup_dir=args.backup_dir,
    )
    print(
        f"Verified private-data backup: {report.path} "
        f"({report.document_count} documents)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
