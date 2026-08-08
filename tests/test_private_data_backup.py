from __future__ import annotations

import hashlib
import json
import sqlite3
import stat
import uuid
from pathlib import Path

import pytest

from core.db import init_db
from tools.backup_private_data import create_private_data_backup


def _seed_document(path: Path, documents: Path) -> tuple[str, bytes]:
    documents.mkdir(mode=0o700)
    payload = b"%PDF-1.4\n% private backup fixture\n%%EOF\n"
    storage_key = f"{uuid.uuid4()}.pdf"
    (documents / storage_key).write_bytes(payload)
    conn = sqlite3.connect(path)
    now = "2026-08-06T00:00:00+00:00"
    document_id = str(uuid.uuid4())
    version_id = str(uuid.uuid4())
    conn.execute(
        """INSERT INTO application_documents(
               id, kind, label, created_at, updated_at
           ) VALUES (?, 'resume', 'Primary', ?, ?)""",
        (document_id, now, now),
    )
    conn.execute(
        """INSERT INTO application_document_versions(
               id, document_id, version_number, original_filename, media_type,
               byte_size, sha256, storage_key, import_state, created_at, available_at
           ) VALUES (?, ?, 1, 'resume.pdf', 'application/pdf', ?, ?, ?,
                     'available', ?, ?)""",
        (
            version_id, document_id, len(payload), hashlib.sha256(payload).hexdigest(),
            storage_key, now, now,
        ),
    )
    conn.commit()
    conn.close()
    return storage_key, payload


def test_private_backup_copies_and_verifies_available_documents(tmp_path):
    database = tmp_path / "jobify.db"
    documents = tmp_path / "documents"
    init_db(database, backup_dir=tmp_path / "migration-backups")
    storage_key, payload = _seed_document(database, documents)

    report = create_private_data_backup(
        db_path=database,
        documents_dir=documents,
        backup_dir=tmp_path / "private-backups",
    )

    assert report.document_count == 1
    assert (report.path / "jobify.db").is_file()
    assert (report.path / "documents" / storage_key).read_bytes() == payload
    manifest = json.loads((report.path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == 6
    assert manifest["documents"][0]["storage_key"] == storage_key
    assert hashlib.sha256((report.path / "manifest.json").read_bytes()).hexdigest() == (
        report.manifest_sha256
    )
    assert stat.S_IMODE((tmp_path / "private-backups").stat().st_mode) == 0o700
    assert stat.S_IMODE(report.path.stat().st_mode) == 0o700
    for private_file in (
        report.path / "jobify.db",
        report.path / "manifest.json",
        report.path / "manifest.json.sha256",
        report.path / "documents" / storage_key,
    ):
        assert stat.S_IMODE(private_file.stat().st_mode) == 0o600


def test_private_backup_rejects_tampered_managed_document(tmp_path):
    database = tmp_path / "jobify.db"
    documents = tmp_path / "documents"
    init_db(database, backup_dir=tmp_path / "migration-backups")
    storage_key, _payload = _seed_document(database, documents)
    (documents / storage_key).write_bytes(b"tampered")

    with pytest.raises(RuntimeError, match="size changed|hash changed"):
        create_private_data_backup(
            db_path=database,
            documents_dir=documents,
            backup_dir=tmp_path / "private-backups",
        )
