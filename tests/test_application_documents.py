"""Managed immutable application-document tests."""

from __future__ import annotations

import io
from pathlib import Path
import sqlite3
import struct
import zipfile

import pytest

from autofill.contracts import (
    AutofillConflictError,
    AutofillNotFoundError,
    AutofillValidationError,
)
from autofill.documents import (
    archive_document,
    create_document,
    import_document_version,
    list_documents,
    list_document_versions,
    read_document_version,
)
from autofill.profile import create_profile_revision
from core.migrations import migrate


NOW = "2026-08-06T10:00:00+00:00"
PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"


def _connection(tmp_path):
    path = tmp_path / "documents.db"
    migrate(path)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _docx() -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<document/>")
    return output.getvalue()


def test_pdf_and_docx_are_copied_with_opaque_private_paths_and_verified(tmp_path):
    conn = _connection(tmp_path)
    storage = tmp_path / "private-documents"
    resume = create_document(conn, kind="resume", label="Primary resume", now=NOW)
    resume_v1 = import_document_version(
        conn, storage_dir=storage, document_id=resume["id"], filename="Asha Resume.pdf",
        content=PDF, declared_mime="application/pdf", now=NOW,
    )
    assert resume_v1["version_number"] == 1
    assert "/" not in resume_v1["storage_key"]
    metadata, content = read_document_version(
        conn, storage_dir=storage, version_id=resume_v1["id"]
    )
    assert metadata["sha256"] == resume_v1["sha256"]
    assert content == PDF
    assert (storage.stat().st_mode & 0o777) == 0o700
    assert ((storage / resume_v1["storage_key"]).stat().st_mode & 0o777) == 0o600

    cover = create_document(conn, kind="cover_letter", label="General cover", now=NOW)
    cover_v1 = import_document_version(
        conn, storage_dir=storage, document_id=cover["id"], filename="cover.docx",
        content=_docx(), declared_mime=(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ), now=NOW,
    )
    assert cover_v1["media_type"].endswith("wordprocessingml.document")

    public_version = list_document_versions(conn, resume["id"])[0]
    assert public_version["id"] == resume_v1["id"]
    assert "storage_key" not in public_version
    assert "reason_code" not in public_version
    assert "storage_key" not in list_documents(conn)[1]["versions"][0]


def test_document_validation_archiving_and_immutability_fail_closed(tmp_path):
    conn = _connection(tmp_path)
    document = create_document(conn, kind="resume", label="Resume", now=NOW)
    with pytest.raises(AutofillValidationError, match="unsafe"):
        import_document_version(
            conn, storage_dir=tmp_path / "docs", document_id=document["id"],
            filename="../resume.pdf", content=PDF, now=NOW,
        )
    with pytest.raises(AutofillValidationError, match="signature"):
        import_document_version(
            conn, storage_dir=tmp_path / "docs", document_id=document["id"],
            filename="resume.pdf", content=b"not a pdf", now=NOW,
        )
    version = import_document_version(
        conn, storage_dir=tmp_path / "docs", document_id=document["id"],
        filename="resume.pdf", content=PDF, now=NOW,
    )
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute(
            "UPDATE application_document_versions SET original_filename='changed.pdf' WHERE id=?",
            (version["id"],),
        )
    archive_document(conn, document["id"], now=NOW)
    with pytest.raises(AutofillConflictError, match="Archived"):
        import_document_version(
            conn, storage_dir=tmp_path / "docs", document_id=document["id"],
            filename="resume.pdf", content=PDF, now=NOW,
        )
    with pytest.raises(AutofillConflictError, match="unavailable"):
        create_profile_revision(
            conn, facts={}, expected_state_revision=0,
            document_defaults={"resume": version["id"]}, now=NOW,
        )


def test_docx_entry_count_is_rejected_before_zip_directory_materialization(monkeypatch):
    import autofill.documents as documents

    central_entry = bytearray(46)
    central_entry[:4] = b"PK\x01\x02"
    central_directory = bytes(central_entry) * 2_001
    fake_eocd = struct.pack(
        "<4s4H2LH",
        b"PK\x05\x06",
        0,
        0,
        1,
        1,
        len(central_directory),
        0,
        0,
    )
    hostile_container = central_directory + fake_eocd

    def unexpected_zip_open(*_args, **_kwargs):
        raise AssertionError("ZipFile must not enumerate an oversized directory")

    monkeypatch.setattr(documents.zipfile, "ZipFile", unexpected_zip_open)
    with pytest.raises(AutofillValidationError, match="too many entries"):
        documents._detect_document("resume.docx", hostile_container, None)


def test_nested_document_relationship_is_checked_before_managed_bytes_are_read(
    tmp_path, monkeypatch
):
    conn = _connection(tmp_path)
    storage = tmp_path / "private-documents"
    first = create_document(conn, kind="resume", label="First", now=NOW)
    second = create_document(conn, kind="resume", label="Second", now=NOW)
    version = import_document_version(
        conn,
        storage_dir=storage,
        document_id=first["id"],
        filename="resume.pdf",
        content=PDF,
        now=NOW,
    )

    def unexpected_read(_path):
        raise AssertionError("A mismatched document must not read managed bytes")

    monkeypatch.setattr(Path, "read_bytes", unexpected_read)
    with pytest.raises(AutofillNotFoundError, match="version not found"):
        read_document_version(
            conn,
            storage_dir=storage,
            version_id=version["id"],
            expected_document_id=second["id"],
        )
