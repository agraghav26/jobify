"""Managed immutable resume and cover-letter versions."""

from __future__ import annotations

import hashlib
import io
import os
import sqlite3
import struct
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Any

from .contracts import (
    AutofillConflictError,
    AutofillNotFoundError,
    AutofillValidationError,
    row_dict,
    utc_iso,
    validate_uuid,
)
from .profile import _transaction


MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
PDF_MEDIA_TYPE = "application/pdf"
DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_KIND_MEDIA = {"resume", "cover_letter"}
_MAX_DOCX_ENTRIES = 2_000
_MAX_DOCX_EXPANDED_BYTES = 50 * 1024 * 1024
_ZIP_EOCD_SIGNATURE = b"PK\x05\x06"
_ZIP_EOCD_SIZE = 22
_ZIP_MAX_COMMENT_BYTES = 65_535
_ZIP_CENTRAL_SIGNATURE = b"PK\x01\x02"
_ZIP_CENTRAL_FIXED_SIZE = 46


def _storage_root(storage_dir: str | Path) -> Path:
    root = Path(storage_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        root.chmod(0o700)
    except OSError as exc:
        raise AutofillValidationError("Could not secure the application document directory") from exc
    return root


def _safe_filename(filename: str) -> str:
    if not isinstance(filename, str):
        raise AutofillValidationError("Document filename must be text")
    cleaned = filename.strip()
    if (
        not cleaned
        or len(cleaned) > 180
        or "\x00" in cleaned
        or Path(cleaned).name != cleaned
        or cleaned in {".", ".."}
    ):
        raise AutofillValidationError("Document filename is unsafe")
    return cleaned


def _preflight_docx_directory(content: bytes) -> None:
    """Bound a DOCX central directory before ``zipfile`` creates ZipInfo rows."""
    search_start = max(0, len(content) - _ZIP_EOCD_SIZE - _ZIP_MAX_COMMENT_BYTES)
    search_end = len(content)
    while True:
        offset = content.rfind(_ZIP_EOCD_SIGNATURE, search_start, search_end)
        if offset < 0:
            raise AutofillValidationError("DOCX container is invalid")
        search_end = offset
        if offset + _ZIP_EOCD_SIZE > len(content):
            continue
        (
            _signature,
            disk_number,
            central_disk,
            entries_on_disk,
            total_entries,
            central_size,
            central_offset,
            comment_size,
        ) = struct.unpack_from("<4s4H2LH", content, offset)
        if offset + _ZIP_EOCD_SIZE + comment_size != len(content):
            continue
        if (
            disk_number != 0
            or central_disk != 0
            or entries_on_disk != total_entries
            or total_entries in {0, 0xFFFF}
            or central_size == 0xFFFFFFFF
            or central_offset == 0xFFFFFFFF
            or central_offset + central_size != offset
        ):
            raise AutofillValidationError("DOCX container is invalid")
        if total_entries > _MAX_DOCX_ENTRIES:
            raise AutofillValidationError("DOCX container has too many entries")
        position = central_offset
        central_end = central_offset + central_size
        observed_entries = 0
        while position < central_end:
            if (
                position + _ZIP_CENTRAL_FIXED_SIZE > central_end
                or content[position:position + 4] != _ZIP_CENTRAL_SIGNATURE
            ):
                raise AutofillValidationError("DOCX container is invalid")
            filename_size, extra_size, entry_comment_size = struct.unpack_from(
                "<3H",
                content,
                position + 28,
            )
            record_size = (
                _ZIP_CENTRAL_FIXED_SIZE
                + filename_size
                + extra_size
                + entry_comment_size
            )
            if record_size < _ZIP_CENTRAL_FIXED_SIZE or position + record_size > central_end:
                raise AutofillValidationError("DOCX container is invalid")
            observed_entries += 1
            if observed_entries > _MAX_DOCX_ENTRIES:
                raise AutofillValidationError("DOCX container has too many entries")
            position += record_size
        if position != central_end or observed_entries != total_entries:
            raise AutofillValidationError("DOCX container is invalid")
        return


def _detect_document(filename: str, content: bytes, declared_mime: str | None) -> tuple[str, str]:
    if not isinstance(content, bytes) or not 1 <= len(content) <= MAX_DOCUMENT_BYTES:
        raise AutofillValidationError("Document must contain 1 byte to 10 MiB")
    suffix = Path(filename).suffix.casefold()
    if suffix == ".pdf":
        media_type = PDF_MEDIA_TYPE
        if not content.startswith(b"%PDF-") or b"%%EOF" not in content[-2048:]:
            raise AutofillValidationError("PDF signature is invalid")
    elif suffix == ".docx":
        media_type = DOCX_MEDIA_TYPE
        _preflight_docx_directory(content)
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                entries = archive.infolist()
                if len(entries) > _MAX_DOCX_ENTRIES:
                    raise AutofillValidationError("DOCX container has too many entries")
                names = {info.filename for info in entries}
                if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                    raise AutofillValidationError("DOCX container is invalid")
                if sum(max(0, info.file_size) for info in entries) > _MAX_DOCX_EXPANDED_BYTES:
                    raise AutofillValidationError("DOCX expanded content is too large")
        except (zipfile.BadZipFile, RuntimeError) as exc:
            raise AutofillValidationError("DOCX container is invalid") from exc
    else:
        raise AutofillValidationError("Only PDF and DOCX documents are supported")
    if declared_mime and declared_mime.split(";", 1)[0].strip().casefold() != media_type:
        raise AutofillValidationError("Declared document type does not match its content")
    return media_type, suffix


def create_document(
    conn: sqlite3.Connection,
    *,
    kind: str,
    label: str,
    now: object = None,
) -> dict[str, Any]:
    normalized_kind = str(kind or "").strip().lower()
    if normalized_kind not in _KIND_MEDIA:
        raise AutofillValidationError("Document kind must be resume or cover_letter")
    normalized_label = " ".join(str(label or "").split())
    if not 1 <= len(normalized_label) <= 200:
        raise AutofillValidationError("Document label must be 1 to 200 characters")
    document_id = str(uuid.uuid4())
    timestamp = utc_iso(now)
    with _transaction(conn):
        conn.execute(
            """INSERT INTO application_documents(
                   id, kind, label, created_at, updated_at
               ) VALUES (?, ?, ?, ?, ?)""",
            (document_id, normalized_kind, normalized_label, timestamp, timestamp),
        )
    return row_dict(conn.execute(
        "SELECT * FROM application_documents WHERE id=?", (document_id,)
    ).fetchone()) or {}


def get_document_version(conn: sqlite3.Connection, version_id: str) -> dict[str, Any]:
    version_id = validate_uuid(version_id, field="Document version ID")
    row = conn.execute(
        """SELECT v.*, d.kind, d.label, d.archived_at
           FROM application_document_versions v
           JOIN application_documents d ON d.id=v.document_id
           WHERE v.id=?""",
        (version_id,),
    ).fetchone()
    if row is None:
        raise AutofillNotFoundError("Document version not found", reason_code="document_version_not_found")
    return row_dict(row) or {}


def list_documents(conn: sqlite3.Connection, *, include_archived: bool = False) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT d.*,
                  v.id AS latest_version_id, v.version_number AS latest_version_number,
                  v.original_filename, v.media_type, v.byte_size, v.sha256,
                  v.import_state, v.available_at
           FROM application_documents d
           LEFT JOIN application_document_versions v
             ON v.document_id=d.id
            AND v.version_number=(
                SELECT MAX(v2.version_number)
                FROM application_document_versions v2
                WHERE v2.document_id=d.id
            )
           WHERE (?=1 OR d.archived_at IS NULL)
           ORDER BY d.kind, d.created_at DESC, d.id""",
        (int(include_archived),),
    ).fetchall()
    result = [row_dict(row) or {} for row in rows]
    for document in result:
        document["versions"] = list_document_versions(conn, document["id"])
    return result


def list_document_versions(
    conn: sqlite3.Connection,
    document_id: str,
    *,
    include_failed: bool = False,
) -> list[dict[str, Any]]:
    document_id = validate_uuid(document_id, field="Document ID")
    if conn.execute(
        "SELECT 1 FROM application_documents WHERE id=?", (document_id,)
    ).fetchone() is None:
        raise AutofillNotFoundError("Document not found", reason_code="document_not_found")
    rows = conn.execute(
        """SELECT v.*, d.kind, d.label, d.archived_at
           FROM application_document_versions v
           JOIN application_documents d ON d.id=v.document_id
           WHERE v.document_id=? AND (?=1 OR v.import_state='available')
           ORDER BY v.version_number DESC""",
        (document_id, int(include_failed)),
    ).fetchall()
    versions: list[dict[str, Any]] = []
    for row in rows:
        version = row_dict(row) or {}
        # The opaque storage key is an internal filesystem locator.  The API-facing
        # list contract needs the stable version ID and content hash, never a path
        # component that could be used to probe the managed document directory.
        version.pop("storage_key", None)
        if not include_failed:
            version.pop("reason_code", None)
        versions.append(version)
    return versions


def import_document_version(
    conn: sqlite3.Connection,
    *,
    storage_dir: str | Path,
    document_id: str,
    filename: str,
    content: bytes,
    declared_mime: str | None = None,
    now: object = None,
) -> dict[str, Any]:
    """Import a managed immutable copy using recoverable staging metadata."""
    if conn.in_transaction:
        raise AutofillConflictError("Document import must start outside a database transaction")
    document_id = validate_uuid(document_id, field="Document ID")
    safe_name = _safe_filename(filename)
    media_type, suffix = _detect_document(safe_name, content, declared_mime)
    root = _storage_root(storage_dir)
    version_id = str(uuid.uuid4())
    storage_key = version_id + suffix
    timestamp = utc_iso(now)
    digest = hashlib.sha256(content).hexdigest()
    with _transaction(conn):
        document = conn.execute(
            "SELECT archived_at FROM application_documents WHERE id=?", (document_id,)
        ).fetchone()
        if document is None:
            raise AutofillNotFoundError("Document not found", reason_code="document_not_found")
        if document[0] is not None:
            raise AutofillConflictError("Archived documents cannot receive new versions")
        version_number = int(conn.execute(
            """SELECT COALESCE(MAX(version_number), 0) + 1
               FROM application_document_versions WHERE document_id=?""",
            (document_id,),
        ).fetchone()[0])
        conn.execute(
            """INSERT INTO application_document_versions(
                   id, document_id, version_number, original_filename, media_type,
                   byte_size, sha256, storage_key, import_state, created_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'staging', ?)""",
            (
                version_id, document_id, version_number, safe_name, media_type,
                len(content), digest, storage_key, timestamp,
            ),
        )

    target = root / storage_key
    descriptor, temporary_name = tempfile.mkstemp(prefix=".document-import-", dir=root)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.chmod(0o600)
        if target.exists():
            raise AutofillConflictError("Managed document destination already exists")
        os.replace(temporary, target)
        target.chmod(0o600)
        directory_fd = os.open(root, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        with _transaction(conn):
            updated = conn.execute(
                """UPDATE application_document_versions
                   SET import_state='available', available_at=?
                   WHERE id=? AND import_state='staging'""",
                (timestamp, version_id),
            )
            if updated.rowcount != 1:
                raise AutofillConflictError("Document import state changed unexpectedly")
            conn.execute(
                "UPDATE application_documents SET updated_at=? WHERE id=?",
                (timestamp, document_id),
            )
    except BaseException:
        if temporary.exists():
            temporary.unlink()
        row = conn.execute(
            "SELECT import_state FROM application_document_versions WHERE id=?", (version_id,)
        ).fetchone()
        final_copy_is_valid = False
        try:
            final_content = target.read_bytes()
            final_copy_is_valid = (
                len(final_content) == len(content)
                and hashlib.sha256(final_content).hexdigest() == digest
            )
        except OSError:
            pass
        if row is not None and row[0] == "staging" and not final_copy_is_valid:
            try:
                with _transaction(conn):
                    conn.execute(
                        """UPDATE application_document_versions
                           SET import_state='failed', reason_code='storage_write_failed'
                           WHERE id=? AND import_state='staging'""",
                        (version_id,),
                    )
            except sqlite3.Error:
                pass
        raise
    return get_document_version(conn, version_id)


def read_document_version(
    conn: sqlite3.Connection,
    *,
    storage_dir: str | Path,
    version_id: str,
    expected_document_id: str | None = None,
) -> tuple[dict[str, Any], bytes]:
    metadata = get_document_version(conn, version_id)
    if expected_document_id is not None:
        normalized_document_id = validate_uuid(
            expected_document_id,
            field="Document ID",
        )
        if metadata["document_id"] != normalized_document_id:
            # Check the nested-resource relationship before resolving or
            # reading any managed bytes from the other document.
            raise AutofillNotFoundError(
                "Document version not found",
                reason_code="document_version_not_found",
            )
    if metadata["import_state"] != "available":
        raise AutofillConflictError("Document version is not available")
    root = _storage_root(storage_dir)
    path = (root / metadata["storage_key"]).resolve()
    if path.parent != root:
        raise AutofillConflictError("Managed document path escaped its private directory")
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise AutofillConflictError(
            "Managed document bytes are unavailable", reason_code="document_bytes_unavailable"
        ) from exc
    if len(content) != metadata["byte_size"] or hashlib.sha256(content).hexdigest() != metadata["sha256"]:
        raise AutofillConflictError(
            "Managed document integrity check failed", reason_code="document_integrity_failed"
        )
    return metadata, content


def recover_document_imports(
    conn: sqlite3.Connection,
    *,
    storage_dir: str | Path,
    now: object = None,
) -> dict[str, int]:
    root = _storage_root(storage_dir)
    timestamp = utc_iso(now)
    recovered = failed = 0
    rows = conn.execute(
        "SELECT id, storage_key, byte_size, sha256 FROM application_document_versions WHERE import_state='staging'"
    ).fetchall()
    for row in rows:
        path = (root / row[1]).resolve()
        valid = False
        if path.parent == root:
            try:
                content = path.read_bytes()
                valid = len(content) == row[2] and hashlib.sha256(content).hexdigest() == row[3]
            except OSError:
                pass
        with _transaction(conn):
            if valid:
                path.chmod(0o600)
                updated = conn.execute(
                    """UPDATE application_document_versions
                       SET import_state='available', available_at=?
                       WHERE id=? AND import_state='staging'""",
                    (timestamp, row[0]),
                )
                recovered += int(updated.rowcount == 1)
            else:
                updated = conn.execute(
                    """UPDATE application_document_versions
                       SET import_state='failed', reason_code='staging_recovery_failed'
                       WHERE id=? AND import_state='staging'""",
                    (row[0],),
                )
                failed += int(updated.rowcount == 1)
    return {"recovered": recovered, "failed": failed}


def archive_document(
    conn: sqlite3.Connection,
    document_id: str,
    *,
    now: object = None,
) -> dict[str, Any]:
    document_id = validate_uuid(document_id, field="Document ID")
    timestamp = utc_iso(now)
    with _transaction(conn):
        updated = conn.execute(
            """UPDATE application_documents
               SET archived_at=COALESCE(archived_at, ?), updated_at=? WHERE id=?""",
            (timestamp, timestamp, document_id),
        )
        if updated.rowcount != 1:
            raise AutofillNotFoundError("Document not found")
    return row_dict(conn.execute(
        "SELECT * FROM application_documents WHERE id=?", (document_id,)
    ).fetchone()) or {}
