"""Explicit, local and revocable Chromium-extension pairing."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import uuid
from datetime import timedelta
from typing import Any

from .contracts import (
    AutofillAuthenticationError,
    AutofillNotFoundError,
    AutofillValidationError,
    parse_utc,
    row_dict,
    utc_iso,
    utc_now,
    validate_extension_origin,
    validate_uuid,
)
from .profile import _transaction


_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){0,3}(?:[-+][A-Za-z0-9.-]+)?$")


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _now_datetime(now: object = None):
    if now is None:
        return utc_now()
    return parse_utc(utc_iso(now))


def _public_pairing(row) -> dict[str, Any]:
    data = row_dict(row) or {}
    data.pop("credential_hash", None)
    return data


def create_pairing_attempt(
    conn: sqlite3.Connection,
    *,
    now: object = None,
    ttl_seconds: int = 300,
) -> dict[str, Any]:
    if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or not 60 <= ttl_seconds <= 600:
        raise AutofillValidationError("Pairing-code lifetime must be 60 to 600 seconds")
    instant = _now_datetime(now)
    attempt_id = str(uuid.uuid4())
    secret = secrets.token_urlsafe(16)
    code = f"{attempt_id}.{secret}"
    expires = instant + timedelta(seconds=ttl_seconds)
    with _transaction(conn):
        conn.execute(
            """INSERT INTO extension_pairing_attempts(
                   id, code_hash, expires_at, failed_attempts, created_at
               ) VALUES (?, ?, ?, 0, ?)""",
            (attempt_id, _token_hash(code), utc_iso(expires), utc_iso(instant)),
        )
    return {
        "id": attempt_id,
        "pairing_code": code,
        "expires_at": utc_iso(expires),
        "max_attempts": 5,
    }


def exchange_pairing_code(
    conn: sqlite3.Connection,
    *,
    code: str,
    installation_id: str,
    extension_origin: str,
    extension_version: str,
    now: object = None,
) -> dict[str, Any]:
    raw_code = str(code or "").strip()
    prefix, separator, _secret = raw_code.partition(".")
    if not separator:
        raise AutofillAuthenticationError("Pairing code is invalid", reason_code="invalid_pairing_code")
    try:
        attempt_id = validate_uuid(prefix, field="Pairing attempt ID")
        installation_id = validate_uuid(installation_id, field="Installation ID")
    except AutofillValidationError as exc:
        raise AutofillAuthenticationError("Pairing code is invalid", reason_code="invalid_pairing_code") from exc
    origin = validate_extension_origin(extension_origin)
    version = str(extension_version or "").strip()
    if not _VERSION_RE.fullmatch(version) or len(version) > 40:
        raise AutofillValidationError("Extension version is invalid")
    instant = _now_datetime(now)
    timestamp = utc_iso(instant)
    token = secrets.token_urlsafe(32)
    pairing_id = str(uuid.uuid4())
    authentication_failed = False
    with _transaction(conn):
        attempt = conn.execute(
            """SELECT code_hash, expires_at, failed_attempts, consumed_at
               FROM extension_pairing_attempts WHERE id=?""",
            (attempt_id,),
        ).fetchone()
        valid = (
            attempt is not None
            and attempt[3] is None
            and int(attempt[2]) < 5
            and parse_utc(attempt[1]) >= instant
            and hmac.compare_digest(attempt[0], _token_hash(raw_code))
        )
        if not valid:
            if attempt is not None and attempt[3] is None and int(attempt[2]) < 5:
                conn.execute(
                    """UPDATE extension_pairing_attempts
                       SET failed_attempts=failed_attempts+1 WHERE id=?""",
                    (attempt_id,),
                )
            authentication_failed = True
        else:
            conn.execute(
                "UPDATE extension_pairing_attempts SET consumed_at=? WHERE id=? AND consumed_at IS NULL",
                (timestamp, attempt_id),
            )
            conn.execute(
                """UPDATE extension_pairings SET revoked_at=?
                   WHERE installation_id=? AND revoked_at IS NULL""",
                (timestamp, installation_id),
            )
            conn.execute(
                """INSERT INTO extension_pairings(
                       id, installation_id, extension_origin, extension_version,
                       credential_hash, created_at, last_used_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    pairing_id, installation_id, origin, version, _token_hash(token),
                    timestamp, timestamp,
                ),
            )
    if authentication_failed:
        raise AutofillAuthenticationError(
            "Pairing code is invalid or expired", reason_code="invalid_pairing_code"
        )
    pairing = _public_pairing(conn.execute(
        "SELECT * FROM extension_pairings WHERE id=?", (pairing_id,)
    ).fetchone())
    return {"pairing": pairing, "token": token}


def authenticate_pairing(
    conn: sqlite3.Connection,
    *,
    token: str,
    extension_origin: str,
    now: object = None,
) -> dict[str, Any]:
    raw_token = str(token or "")
    if len(raw_token) < 32:
        raise AutofillAuthenticationError("Extension credential is invalid")
    try:
        origin = validate_extension_origin(extension_origin)
    except AutofillValidationError as exc:
        raise AutofillAuthenticationError("Extension credential is invalid") from exc
    row = conn.execute(
        """SELECT * FROM extension_pairings
           WHERE credential_hash=? AND revoked_at IS NULL""",
        (_token_hash(raw_token),),
    ).fetchone()
    if row is None or not hmac.compare_digest(row["extension_origin"], origin):
        raise AutofillAuthenticationError("Extension credential is invalid or revoked")
    timestamp = utc_iso(now)
    with _transaction(conn):
        updated = conn.execute(
            """UPDATE extension_pairings SET last_used_at=?
               WHERE id=? AND revoked_at IS NULL""",
            (timestamp, row["id"]),
        )
        if updated.rowcount != 1:
            raise AutofillAuthenticationError("Extension credential was revoked")
    result = _public_pairing(row)
    result["last_used_at"] = timestamp
    return result


def list_pairings(conn: sqlite3.Connection, *, include_revoked: bool = True) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT * FROM extension_pairings
           WHERE (?=1 OR revoked_at IS NULL)
           ORDER BY created_at DESC, id""",
        (int(include_revoked),),
    ).fetchall()
    return [_public_pairing(row) for row in rows]


def revoke_pairing(
    conn: sqlite3.Connection,
    pairing_id: str,
    *,
    now: object = None,
) -> dict[str, Any]:
    pairing_id = validate_uuid(pairing_id, field="Pairing ID")
    timestamp = utc_iso(now)
    with _transaction(conn):
        updated = conn.execute(
            """UPDATE extension_pairings
               SET revoked_at=COALESCE(revoked_at, ?) WHERE id=?""",
            (timestamp, pairing_id),
        )
        if updated.rowcount != 1:
            raise AutofillNotFoundError("Extension pairing not found")
    return _public_pairing(conn.execute(
        "SELECT * FROM extension_pairings WHERE id=?", (pairing_id,)
    ).fetchone())
