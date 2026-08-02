from __future__ import annotations

import yaml

from core.company_discovery import add_or_reactivate_and_enqueue
from core.db import add_company, get_connection, init_db
from core.registry_sync import (
    ensure_registry_baseline, file_sha256, process_registry_outbox_once,
    registry_sync_status,
)


def test_registry_outbox_exports_atomically_and_detects_external_change(tmp_path):
    db_path = tmp_path / "registry.db"
    registry_path = tmp_path / "company_registry.yaml"
    backup_dir = tmp_path / "backups"
    init_db(db_path)
    conn = get_connection(db_path)
    ensure_registry_baseline(conn, registry_path)
    add_or_reactivate_and_enqueue(conn, "Registry Co")
    assert registry_sync_status(conn)["pending_count"] == 1
    conn.close()

    assert process_registry_outbox_once(
        db_path=db_path, registry_path=registry_path,
        backup_dir=backup_dir, owner="test",
    )
    loaded = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    assert loaded["companies"][0]["name"] == "Registry Co"
    assert list(backup_dir.glob("company_registry-pre-phase-5-3-*.yaml"))
    sync = registry_sync_status(conn := get_connection(db_path))
    outbox_hash = conn.execute(
        "SELECT yaml_sha256 FROM registry_sync_outbox WHERE status='succeeded'"
    ).fetchone()[0]
    conn.close()
    assert sync["desired_registry_sha256"] == sync["last_registry_sha256"]
    assert outbox_hash == sync["last_registry_sha256"] == file_sha256(registry_path)

    registry_path.write_text("version: 1\ncompanies: []\n", encoding="utf-8")
    conn = get_connection(db_path)
    ensure_registry_baseline(conn, registry_path)
    assert registry_sync_status(conn)["status"] == "conflict"
    conn.close()


def test_registry_baseline_compares_canonical_urls(tmp_path):
    db_path = tmp_path / "registry.db"
    registry_path = tmp_path / "company_registry.yaml"
    init_db(db_path)
    conn = get_connection(db_path)
    add_company(
        conn,
        name="Legacy URL Co",
        career_page_url="https://careers.example.com/jobs?legacy=secret",
        is_watchlist=True,
    )
    registry_path.write_text(
        """version: 1
companies:
- name: Legacy URL Co
  watchlist: true
  ats_platform: null
  ats_slug: null
  career_page_url: https://careers.example.com/jobs?legacy=secret
  last_verified: null
  industry: null
  notes: null
""",
        encoding="utf-8",
    )

    ensure_registry_baseline(conn, registry_path)

    assert registry_sync_status(conn)["status"] == "healthy"
    conn.close()
