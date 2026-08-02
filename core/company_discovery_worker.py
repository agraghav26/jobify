"""Trigger-driven durable discovery and registry-outbox worker."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.company_discovery import (
    DiscoveryConflictError,
    DiscoveryOutcome,
    apply_discovery_outcome,
    discover_company,
    store_evidence,
)
from core.config import Settings
from core.db import get_connection, transaction
from core.logger import get_logger
from core.registry_sync import ensure_registry_baseline, process_registry_outbox_once


logger = get_logger(__name__)
LEADER_LEASE = "company_discovery_dispatcher"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _later(seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


class CompanyDiscoveryWorker:
    def __init__(
        self,
        *,
        db_path: str | Path,
        registry_path: str | Path,
        backup_dir: str | Path,
        settings: Settings,
        engine=discover_company,
    ) -> None:
        self.db_path = str(db_path)
        self.registry_path = Path(registry_path)
        self.backup_dir = Path(backup_dir)
        self.settings = settings
        self.engine = engine
        self.owner = f"{uuid.uuid4()}"
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()
        self._dispatcher: asyncio.Task | None = None
        self._active: dict[int, asyncio.Task] = {}
        self._loop: asyncio.AbstractEventLoop | None = None

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        conn = get_connection(self.db_path)
        try:
            self._recover_expired(conn)
            await asyncio.to_thread(ensure_registry_baseline, conn, self.registry_path)
        finally:
            conn.close()
        self._dispatcher = asyncio.create_task(
            self._dispatch_loop(), name="jobify-company-discovery-dispatcher"
        )

    def notify(self) -> None:
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._wake.set)

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._dispatcher:
            try:
                await asyncio.wait_for(
                    self._dispatcher, timeout=self.settings.discovery_shutdown_timeout
                )
            except asyncio.TimeoutError:
                self._dispatcher.cancel()
                await asyncio.gather(self._dispatcher, return_exceptions=True)

    def _recover_expired(self, conn: sqlite3.Connection) -> None:
        with transaction(conn):
            now = _now()
            conn.execute(
                """UPDATE company_discovery_runs
                   SET status='cancelled', terminal_outcome='cancelled', finished_at=?,
                       lease_owner=NULL, lease_token=NULL, lease_expires_at=NULL,
                       reason_code='cancelled_during_worker_loss',
                       message='Cancellation was preserved while recovering an expired claim.'
                   WHERE status='running' AND lease_expires_at < ? AND cancel_requested=1""",
                (now, now),
            )
            conn.execute(
                """UPDATE company_discovery_state
                   SET state='needs_input', reason_code='discovery_cancelled',
                       message='Discovery was cancelled. Add input or retry.', updated_at=?
                   WHERE state='discovering' AND accepted_board_id IS NULL
                     AND latest_requested_run_id IN (
                         SELECT id FROM company_discovery_runs
                         WHERE status='cancelled'
                           AND reason_code='cancelled_during_worker_loss'
                     )""",
                (now,),
            )
            conn.execute(
                """UPDATE company_discovery_runs AS expired
                   SET status='superseded', terminal_outcome='superseded', finished_at=?,
                       lease_owner=NULL, lease_token=NULL, lease_expires_at=NULL,
                       reason_code='replacement_already_pending',
                       message='A newer pending discovery run superseded the expired claim.'
                   WHERE expired.status='running' AND expired.lease_expires_at < ?
                     AND EXISTS (
                         SELECT 1 FROM company_discovery_runs replacement
                         WHERE replacement.company_id=expired.company_id
                           AND replacement.id<>expired.id
                           AND replacement.status IN ('queued','retry_wait')
                     )""",
                (now, now),
            )
            conn.execute(
                """UPDATE company_discovery_runs
                   SET status='failed', terminal_outcome='failed', finished_at=?,
                       lease_owner=NULL, lease_token=NULL, lease_expires_at=NULL,
                       reason_code='worker_lease_expired_attempts_exhausted',
                       message='Worker recovery found no retry attempts remaining.'
                   WHERE status='running' AND lease_expires_at < ?
                     AND attempts >= max_attempts""",
                (now, now),
            )
            conn.execute(
                """UPDATE company_discovery_state
                   SET state='failed', reason_code='worker_lease_expired_attempts_exhausted',
                       message='Discovery could not resume after the worker stopped.', updated_at=?
                   WHERE accepted_board_id IS NULL
                     AND latest_requested_run_id IN (
                         SELECT id FROM company_discovery_runs
                         WHERE status='failed'
                           AND reason_code='worker_lease_expired_attempts_exhausted'
                     )""",
                (now,),
            )
            conn.execute(
                """UPDATE company_discovery_runs
                   SET status='retry_wait', available_at=?, lease_owner=NULL,
                       lease_token=NULL, lease_expires_at=NULL, reason_code='worker_lease_expired',
                       message='The prior worker stopped; this run is reclaimable.'
                   WHERE status='running' AND lease_expires_at < ?
                     AND attempts < max_attempts""",
                (now, now),
            )
            conn.execute(
                """UPDATE registry_sync_outbox
                   SET status='retry_wait', available_at=?, lease_owner=NULL,
                       lease_expires_at=NULL
                   WHERE status='running' AND lease_expires_at < ?""",
                (_now(), _now()),
            )

    def _renew_leader(self, conn: sqlite3.Connection) -> bool:
        now, expiry = _now(), _later(self.settings.discovery_lease_expiry)
        with transaction(conn):
            conn.execute(
                """INSERT INTO background_worker_leases(name, owner, heartbeat_at, expires_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(name) DO UPDATE SET
                       owner=excluded.owner, heartbeat_at=excluded.heartbeat_at,
                       expires_at=excluded.expires_at
                   WHERE background_worker_leases.owner=excluded.owner
                      OR background_worker_leases.expires_at < excluded.heartbeat_at""",
                (LEADER_LEASE, self.owner, now, expiry),
            )
            row = conn.execute(
                "SELECT owner FROM background_worker_leases WHERE name=?", (LEADER_LEASE,)
            ).fetchone()
        return bool(row and row["owner"] == self.owner)

    def _heartbeat_runs(self, conn: sqlite3.Connection) -> None:
        if not self._active:
            return
        with transaction(conn):
            conn.executemany(
                """UPDATE company_discovery_runs
                   SET lease_expires_at=? WHERE id=? AND status='running' AND lease_owner=?""",
                [(_later(self.settings.discovery_lease_expiry), run_id, self.owner) for run_id in self._active],
            )

    def _claim(self, conn: sqlite3.Connection) -> sqlite3.Row | None:
        with transaction(conn):
            row = conn.execute(
                """SELECT r.* FROM company_discovery_runs r
                   JOIN companies c ON c.id=r.company_id
                   WHERE r.status IN ('queued','retry_wait')
                     AND r.available_at <= ? AND c.is_watchlist=1
                     AND r.attempts < r.max_attempts
                     AND NOT EXISTS (
                         SELECT 1 FROM company_discovery_runs running
                         WHERE running.company_id=r.company_id AND running.status='running'
                     )
                   ORDER BY r.available_at, r.id LIMIT 1""",
                (_now(),),
            ).fetchone()
            if row is None:
                return None
            token = str(uuid.uuid4())
            generation = int(row["lease_generation"]) + 1
            updated = conn.execute(
                """UPDATE company_discovery_runs
                   SET status='running', attempts=attempts+1, started_at=COALESCE(started_at, ?),
                       lease_owner=?, lease_token=?, lease_generation=?, lease_expires_at=?, reason_code='running',
                       message='Discovery probes are running.'
                   WHERE id=? AND status IN ('queued','retry_wait')""",
                (
                    _now(), self.owner, token, generation,
                    _later(self.settings.discovery_lease_expiry), row["id"],
                ),
            )
            if updated.rowcount != 1:
                return None
            return conn.execute(
                "SELECT * FROM company_discovery_runs WHERE id=?", (row["id"],)
            ).fetchone()

    async def _dispatch_loop(self) -> None:
        last_heartbeat = 0.0
        loop = asyncio.get_running_loop()
        while not self._stop.is_set():
            conn = get_connection(self.db_path)
            try:
                monotonic = loop.time()
                if monotonic - last_heartbeat >= self.settings.discovery_leader_heartbeat:
                    leader = self._renew_leader(conn)
                    if leader:
                        self._recover_expired(conn)
                        self._heartbeat_runs(conn)
                    last_heartbeat = monotonic
                else:
                    row = conn.execute(
                        "SELECT owner FROM background_worker_leases WHERE name=?", (LEADER_LEASE,)
                    ).fetchone()
                    leader = bool(row and row["owner"] == self.owner)
                done = [run_id for run_id, task in self._active.items() if task.done()]
                for run_id in done:
                    task = self._active.pop(run_id)
                    try:
                        task.result()
                    except asyncio.CancelledError:
                        pass
                    except BaseException:
                        logger.exception("Discovery task failed unexpectedly", extra={"run_id": run_id})
                if leader:
                    if self.settings.discovery_worker_enabled:
                        while len(self._active) < self.settings.discovery_concurrency:
                            claimed = self._claim(conn)
                            if claimed is None:
                                break
                            run_id = int(claimed["id"])
                            self._active[run_id] = asyncio.create_task(
                                self._execute(
                                    run_id, str(claimed["lease_token"]),
                                    int(claimed["lease_generation"]),
                                ), name=f"jobify-discovery-{run_id}"
                            )
                    await asyncio.to_thread(
                        process_registry_outbox_once,
                        db_path=self.db_path, registry_path=self.registry_path,
                        backup_dir=self.backup_dir, owner=self.owner,
                    )
            finally:
                conn.close()
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=0.5)
            except asyncio.TimeoutError:
                pass
        if self._active:
            done, pending = await asyncio.wait(
                self._active.values(), timeout=self.settings.discovery_shutdown_timeout
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        conn = get_connection(self.db_path)
        try:
            with transaction(conn):
                conn.execute(
                    "DELETE FROM background_worker_leases WHERE name=? AND owner=?",
                    (LEADER_LEASE, self.owner),
                )
        finally:
            conn.close()

    async def _cancel_requested(self, run_id: int) -> bool:
        if self._stop.is_set():
            # Shutdown cancellation leaves the lease reclaimable, rather than
            # recording a user cancellation.
            raise asyncio.CancelledError
        conn = get_connection(self.db_path)
        try:
            row = conn.execute(
                "SELECT cancel_requested FROM company_discovery_runs WHERE id=?", (run_id,)
            ).fetchone()
            return not row or bool(row["cancel_requested"])
        finally:
            conn.close()

    async def _execute(self, run_id: int, lease_token: str, lease_generation: int) -> None:
        conn = get_connection(self.db_path)
        try:
            run = conn.execute(
                "SELECT * FROM company_discovery_runs WHERE id=?", (run_id,)
            ).fetchone()
            if run is None:
                return
            state = conn.execute(
                "SELECT * FROM company_discovery_state WHERE company_id=?", (run["company_id"],)
            ).fetchone()
            snapshot = json.loads(run["input_snapshot"])
            company_id = int(run["company_id"])
        finally:
            conn.close()

        async def persist(evidence) -> None:
            evidence_conn = get_connection(self.db_path)
            try:
                current = evidence_conn.execute(
                    """SELECT status, lease_owner, lease_token, lease_generation
                       FROM company_discovery_runs WHERE id=?""",
                    (run_id,),
                ).fetchone()
                if not current or (
                    current["status"] != "running"
                    or current["lease_owner"] != self.owner
                    or current["lease_token"] != lease_token
                    or int(current["lease_generation"]) != lease_generation
                ):
                    raise DiscoveryConflictError("Stale discovery evidence lease")
                store_evidence(evidence_conn, run_id, company_id, evidence)
            finally:
                evidence_conn.close()

        try:
            outcome = await asyncio.wait_for(
                self.engine(
                    snapshot["company_name"],
                    career_page_url=snapshot.get("career_page_url"),
                    platform_hint=snapshot.get("platform_hint"),
                    board_id=snapshot.get("board_id"),
                    accepted_platform=state["accepted_platform"],
                    accepted_board_id=state["accepted_board_id"],
                    resolution_accept=bool(snapshot.get("resolution_accept")),
                    evidence_callback=persist,
                    cancellation_check=lambda: self._cancel_requested(run_id),
                ),
                timeout=self.settings.discovery_attempt_timeout,
            )
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            outcome = DiscoveryOutcome(
                "failed", "attempt_timeout", "The discovery attempt timed out.",
                (), 0, 0, infrastructure_exhausted=True,
            )
        except BaseException as exc:
            logger.warning(
                "Discovery engine error company_id=%s run_id=%s kind=%s",
                company_id, run_id, type(exc).__name__,
            )
            outcome = DiscoveryOutcome(
                "failed", "worker_error",
                "Discovery encountered a retryable infrastructure error.",
                (), 0, 0, infrastructure_exhausted=True,
            )

        finish_conn = get_connection(self.db_path)
        try:
            current = finish_conn.execute(
                "SELECT * FROM company_discovery_runs WHERE id=?", (run_id,)
            ).fetchone()
            if current is None:
                return
            if (
                current["status"] != "running"
                or current["lease_owner"] != self.owner
                or current["lease_token"] != lease_token
                or int(current["lease_generation"]) != lease_generation
            ):
                logger.info("Discarded stale discovery result run_id=%s", run_id)
                return
            if current["cancel_requested"]:
                apply_discovery_outcome(
                    finish_conn, run_id, outcome, lease_owner=self.owner,
                    lease_token=lease_token, lease_generation=lease_generation,
                )
                return
            if outcome.infrastructure_exhausted and int(current["attempts"]) < int(current["max_attempts"]):
                delay = 5 if int(current["attempts"]) == 1 else 30
                with transaction(finish_conn):
                    finish_conn.execute(
                        """UPDATE company_discovery_runs
                           SET status='retry_wait', available_at=?, lease_owner=NULL,
                               lease_token=NULL, lease_expires_at=NULL,
                               reason_code=?, message=?
                           WHERE id=? AND status='running' AND lease_owner=?
                             AND lease_token=? AND lease_generation=?""",
                        (
                            _later(delay), outcome.reason_code, outcome.message,
                            run_id, self.owner, lease_token, lease_generation,
                        ),
                    )
                return
            apply_discovery_outcome(
                finish_conn, run_id, outcome, lease_owner=self.owner,
                lease_token=lease_token, lease_generation=lease_generation,
            )
        except DiscoveryConflictError:
            logger.info("Discovery finalization was fenced run_id=%s", run_id)
        finally:
            finish_conn.close()


async def run_until_terminal(
    worker: CompanyDiscoveryWorker,
    run_id: int,
    *,
    timeout: float = 180,
) -> dict:
    """CLI/test helper using the same durable queue consumer."""
    deadline = asyncio.get_running_loop().time() + timeout
    worker.notify()
    while asyncio.get_running_loop().time() < deadline:
        conn = get_connection(worker.db_path)
        try:
            row = conn.execute(
                "SELECT * FROM company_discovery_runs WHERE id=?", (run_id,)
            ).fetchone()
            if row and row["status"] in {"succeeded", "failed", "cancelled", "superseded"}:
                return dict(row)
        finally:
            conn.close()
        await asyncio.sleep(0.1)
    raise TimeoutError(f"Discovery run {run_id} did not finish before the timeout")
