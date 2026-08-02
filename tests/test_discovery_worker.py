from __future__ import annotations

import asyncio

from core.company_discovery import (
    DiscoveryEvidence, DiscoveryOutcome, add_or_reactivate_and_enqueue,
    get_discovery,
)
from core.company_discovery_worker import CompanyDiscoveryWorker, run_until_terminal
from core.config import Settings
from core.db import get_connection, init_db


def test_worker_claims_persists_progress_and_applies_ready_outcome(tmp_path):
    db_path = tmp_path / "worker.db"
    registry = tmp_path / "registry.yaml"
    init_db(db_path)
    conn = get_connection(db_path)
    queued = add_or_reactivate_and_enqueue(conn, "Worker Co")
    conn.close()

    async def engine(name, evidence_callback, **_kwargs):
        evidence = DiscoveryEvidence(
            "endpoint_verified", "ats_endpoint", "name_derived", "verified",
            "lever", "workerco", "https://api.lever.co/v0/postings/workerco",
            200, "b" * 64,
        )
        await evidence_callback(evidence)
        return DiscoveryOutcome(
            "ready_to_scrape", "unique_endpoint_verified", "verified", (evidence,),
            1, 1, "lever", "workerco", None, "endpoint_verified",
            selected_evidence_index=0,
        )

    async def run():
        settings = Settings(registry_path=registry)
        settings.discovery_leader_heartbeat = 0.1
        worker = CompanyDiscoveryWorker(
            db_path=db_path, registry_path=registry,
            backup_dir=tmp_path / "backups", settings=settings, engine=engine,
        )
        await worker.start()
        try:
            terminal = await run_until_terminal(worker, queued["run_id"], timeout=3)
            assert terminal["status"] == "succeeded"
        finally:
            await worker.stop()

    asyncio.run(run())
    conn = get_connection(db_path)
    detail = get_discovery(conn, queued["company_id"])
    assert detail["state"] == "ready_to_scrape"
    assert detail["progress"]["completed"] == 1
    assert conn.execute("SELECT COUNT(*) FROM company_discovery_evidence").fetchone()[0] == 1
    conn.close()


def test_expired_running_lease_is_recovered(tmp_path):
    db_path = tmp_path / "recovery.db"
    init_db(db_path)
    conn = get_connection(db_path)
    queued = add_or_reactivate_and_enqueue(conn, "Recovery Co")
    conn.execute(
        """UPDATE company_discovery_runs SET status='running', attempts=1,
               lease_owner='dead', lease_expires_at='2000-01-01T00:00:00+00:00'
           WHERE id=?""", (queued["run_id"],),
    )
    settings = Settings(registry_path=tmp_path / "registry.yaml")
    worker = CompanyDiscoveryWorker(
        db_path=db_path, registry_path=tmp_path / "registry.yaml",
        backup_dir=tmp_path / "backups", settings=settings,
    )
    worker._recover_expired(conn)
    row = conn.execute(
        "SELECT status, lease_owner FROM company_discovery_runs WHERE id=?", (queued["run_id"],)
    ).fetchone()
    assert tuple(row) == ("retry_wait", None)
    conn.close()
