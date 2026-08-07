"""Explicit local extension-pairing tests."""

from __future__ import annotations

import sqlite3

import pytest

from autofill.contracts import AutofillAuthenticationError
from autofill.pairing import (
    authenticate_pairing,
    create_pairing_attempt,
    exchange_pairing_code,
    revoke_pairing,
)
from core.migrations import migrate


NOW = "2026-08-06T10:00:00+00:00"
ORIGIN = "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
INSTALLATION = "11111111-1111-4111-8111-111111111111"


def _connection(tmp_path):
    path = tmp_path / "pairing.db"
    migrate(path)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def test_pairing_is_single_use_hash_only_persistent_and_revocable(tmp_path):
    conn = _connection(tmp_path)
    attempt = create_pairing_attempt(conn, now=NOW)
    exchange = exchange_pairing_code(
        conn, code=attempt["pairing_code"], installation_id=INSTALLATION,
        extension_origin=ORIGIN, extension_version="0.5.5", now=NOW,
    )
    token = exchange["token"]
    database_text = " ".join(
        str(value) for row in conn.execute("SELECT * FROM extension_pairings") for value in row
    )
    assert token not in database_text
    assert attempt["pairing_code"] not in database_text
    authenticated = authenticate_pairing(conn, token=token, extension_origin=ORIGIN, now=NOW)
    assert authenticated["id"] == exchange["pairing"]["id"]
    with pytest.raises(AutofillAuthenticationError):
        exchange_pairing_code(
            conn, code=attempt["pairing_code"], installation_id=INSTALLATION,
            extension_origin=ORIGIN, extension_version="0.5.5", now=NOW,
        )
    revoke_pairing(conn, authenticated["id"], now="2026-08-06T10:01:00+00:00")
    with pytest.raises(AutofillAuthenticationError):
        authenticate_pairing(conn, token=token, extension_origin=ORIGIN, now=NOW)


def test_pairing_is_bound_to_exact_extension_origin_and_expires(tmp_path):
    conn = _connection(tmp_path)
    attempt = create_pairing_attempt(conn, now=NOW, ttl_seconds=60)
    with pytest.raises(AutofillAuthenticationError, match="expired"):
        exchange_pairing_code(
            conn, code=attempt["pairing_code"], installation_id=INSTALLATION,
            extension_origin=ORIGIN, extension_version="0.5.5",
            now="2026-08-06T10:02:00+00:00",
        )
    valid = create_pairing_attempt(conn, now=NOW)
    exchange = exchange_pairing_code(
        conn, code=valid["pairing_code"], installation_id=INSTALLATION,
        extension_origin=ORIGIN, extension_version="0.5.5", now=NOW,
    )
    with pytest.raises(AutofillAuthenticationError):
        authenticate_pairing(
            conn, token=exchange["token"],
            extension_origin="chrome-extension://bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            now=NOW,
        )


def test_wrong_pairing_codes_consume_the_bounded_attempt_budget(tmp_path):
    conn = _connection(tmp_path)
    attempt = create_pairing_attempt(conn, now=NOW)
    for index in range(5):
        with pytest.raises(AutofillAuthenticationError):
            exchange_pairing_code(
                conn, code=f"{attempt['id']}.wrong-secret-{index}",
                installation_id=INSTALLATION, extension_origin=ORIGIN,
                extension_version="0.5.5", now=NOW,
            )
    assert conn.execute(
        "SELECT failed_attempts FROM extension_pairing_attempts WHERE id=?", (attempt["id"],)
    ).fetchone()[0] == 5
    with pytest.raises(AutofillAuthenticationError):
        exchange_pairing_code(
            conn, code=attempt["pairing_code"], installation_id=INSTALLATION,
            extension_origin=ORIGIN, extension_version="0.5.5", now=NOW,
        )
