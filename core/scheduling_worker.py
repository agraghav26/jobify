"""Shared automation worker for schedule, scrape, inbox, and Telegram loops."""

from __future__ import annotations

import asyncio
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from core.config import Settings
from core.db import get_connection, transaction
from core.logger import get_logger
from core.scheduling import materialize_due_request
from core.scrape_queue import (
    WorkItemFencedError,
    claim_work_item,
    fail_work_item,
    heartbeat_work_items,
    recover_expired_work,
    release_owner_claims,
)
from notifications.service import (
    claim_digest,
    finalize_delivery,
    materialize_terminal_digests,
    observe_telegram_configuration,
    recover_expired_deliveries,
)
from notifications.telegram import TelegramAdapter
from scrapers.greenhouse import GreenhouseScraper
from scrapers.lever import LeverScraper


logger = get_logger(__name__)
LEADER_LEASE = "automation_dispatcher"
SCRAPERS = {"greenhouse": GreenhouseScraper, "lever": LeverScraper}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _later(seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


class SchedulingWorker:
    """One lease-elected dispatcher; safe to run in multiple processes."""

    def __init__(
        self,
        *,
        db_path: str | Path,
        settings: Settings,
        telegram_transport=None,
    ) -> None:
        self.db_path = str(db_path)
        self.settings = settings
        self.owner = str(uuid.uuid4())
        self._telegram_transport = telegram_transport
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()
        self._dispatcher: asyncio.Task | None = None
        self._active: dict[str, asyncio.Task] = {}
        self._delivery: asyncio.Task | None = None

    async def start(self) -> None:
        conn = get_connection(self.db_path)
        try:
            observe_telegram_configuration(
                conn,
                enabled=self.settings.telegram_notifications_enabled,
                token=self.settings.telegram_bot_token,
                chat_id=self.settings.telegram_chat_id,
            )
        finally:
            conn.close()
        self._dispatcher = asyncio.create_task(
            self._dispatch_loop(), name="jobify-automation-dispatcher"
        )

    def notify(self) -> None:
        self._wake.set()

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._dispatcher:
            try:
                await asyncio.wait_for(
                    self._dispatcher, timeout=self.settings.automation_shutdown_timeout + 1
                )
            except asyncio.TimeoutError:
                self._dispatcher.cancel()
                await asyncio.gather(self._dispatcher, return_exceptions=True)

    def _renew_leader(self, conn) -> bool:
        now = _now()
        with transaction(conn, immediate=True):
            conn.execute(
                """INSERT INTO background_worker_leases(name, owner, heartbeat_at, expires_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(name) DO UPDATE SET owner=excluded.owner,
                       heartbeat_at=excluded.heartbeat_at, expires_at=excluded.expires_at
                   WHERE background_worker_leases.owner=excluded.owner
                      OR background_worker_leases.expires_at < excluded.heartbeat_at""",
                (
                    LEADER_LEASE, self.owner, now,
                    _later(self.settings.automation_lease_expiry),
                ),
            )
            row = conn.execute(
                "SELECT owner FROM background_worker_leases WHERE name=?", (LEADER_LEASE,)
            ).fetchone()
        return bool(row and row["owner"] == self.owner)

    def _is_leader(self, conn) -> bool:
        row = conn.execute(
            "SELECT owner, expires_at FROM background_worker_leases WHERE name=?",
            (LEADER_LEASE,),
        ).fetchone()
        return bool(row and row["owner"] == self.owner and row["expires_at"] >= _now())

    async def _execute(self, claim) -> None:
        conn = get_connection(self.db_path)
        try:
            scraper_cls = SCRAPERS[claim.platform]
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(20.0),
                headers={"User-Agent": "Jobify/0.5.4 (+durable worker)"},
                follow_redirects=True,
            ) as client:
                try:
                    result = await asyncio.wait_for(
                        scraper_cls(conn=conn, client=client).scrape_company(
                            claim.company_id, claim.company_name,
                            claim.source_scope, work_claim=claim,
                        ),
                        timeout=self.settings.scrape_attempt_timeout,
                    )
                except asyncio.TimeoutError:
                    fail_work_item(
                        conn, claim, reason_code="attempt_timeout",
                        message="The whole company scrape attempt timed out.",
                        retryable=True,
                    )
                    return
                except asyncio.CancelledError:
                    if not self._stop.is_set():
                        try:
                            fail_work_item(
                                conn, claim, reason_code="task_cancelled",
                                message="The scrape task was cancelled.", retryable=False,
                            )
                        except WorkItemFencedError:
                            pass
                    raise
                if result.status == "failed":
                    try:
                        fail_work_item(
                            conn, claim,
                            reason_code=result.reason_code or "scrape_failed",
                            message=(result.error_messages[0] if result.error_messages else "Scrape failed."),
                            retryable=result.failure_retryable,
                            scrape_log_id=result.scrape_log_id,
                        )
                    except WorkItemFencedError:
                        logger.info(
                            "Discarded fenced scrape result request_id=%s work_item_id=%s",
                            claim.notification_request_id, claim.id,
                        )
        except WorkItemFencedError:
            logger.info("Scrape work was fenced work_item_id=%s", claim.id)
        except BaseException as exc:
            logger.warning(
                "Unexpected scrape worker failure work_item_id=%s kind=%s",
                claim.id, type(exc).__name__,
            )
            try:
                fail_work_item(
                    conn, claim, reason_code="worker_error",
                    message="The scrape worker encountered a retryable infrastructure error.",
                    retryable=True,
                )
            except WorkItemFencedError:
                pass
        finally:
            conn.close()

    async def _deliver_one(self, claim: dict) -> None:
        if not self.settings.telegram_bot_token or not self.settings.telegram_chat_id:
            return
        adapter = TelegramAdapter(
            token=self.settings.telegram_bot_token,
            chat_id=self.settings.telegram_chat_id,
            transport=self._telegram_transport,
        )
        result = await adapter.deliver(str(claim["text"]))
        conn = get_connection(self.db_path)
        try:
            finalize_delivery(
                conn, claim, outcome=result.outcome,
                duration_ms=result.duration_ms, http_status=result.http_status,
                error_code=result.error_code,
                provider_message_id=result.provider_message_id,
            )
        finally:
            conn.close()

    async def _dispatch_loop(self) -> None:
        last_heartbeat = 0.0
        loop = asyncio.get_running_loop()
        try:
            while not self._stop.is_set():
                conn = get_connection(self.db_path)
                try:
                    tick = loop.time()
                    if tick - last_heartbeat >= self.settings.automation_leader_heartbeat:
                        leader = self._renew_leader(conn)
                        if leader:
                            # Recovery is periodic after leadership acquisition,
                            # not a startup-only operation.
                            recover_expired_work(conn)
                            recover_expired_deliveries(conn)
                            heartbeat_work_items(
                                conn, owner=self.owner,
                                lease_seconds=self.settings.automation_lease_expiry,
                            )
                        last_heartbeat = tick
                    else:
                        leader = self._is_leader(conn)

                    for work_id in [key for key, task in self._active.items() if task.done()]:
                        task = self._active.pop(work_id)
                        try:
                            task.result()
                        except asyncio.CancelledError:
                            pass
                        except BaseException:
                            logger.exception("Automation task failed", extra={"work_item_id": work_id})
                    if self._delivery and self._delivery.done():
                        try:
                            self._delivery.result()
                        except asyncio.CancelledError:
                            pass
                        except BaseException:
                            logger.exception("Telegram delivery task failed")
                        self._delivery = None

                    if leader:
                        materialize_due_request(conn)
                        materialize_terminal_digests(conn)
                        while len(self._active) < self.settings.scrape_concurrency:
                            claim = claim_work_item(
                                conn, owner=self.owner,
                                lease_seconds=self.settings.automation_lease_expiry,
                            )
                            if claim is None:
                                break
                            self._active[claim.id] = asyncio.create_task(
                                self._execute(claim), name=f"jobify-scrape-{claim.id}"
                            )
                        if self._delivery is None:
                            digest = claim_digest(
                                conn, owner=self.owner,
                                lease_seconds=self.settings.automation_lease_expiry,
                            )
                            if digest:
                                self._delivery = asyncio.create_task(
                                    self._deliver_one(digest),
                                    name=f"jobify-telegram-{digest['id']}",
                                )
                finally:
                    conn.close()
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=0.5)
                except asyncio.TimeoutError:
                    pass
        finally:
            if self._active:
                _done, pending = await asyncio.wait(
                    self._active.values(),
                    timeout=self.settings.automation_shutdown_timeout,
                )
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
            if self._delivery and not self._delivery.done():
                try:
                    await asyncio.wait_for(
                        self._delivery, timeout=self.settings.automation_shutdown_timeout
                    )
                except asyncio.TimeoutError:
                    self._delivery.cancel()
                    await asyncio.gather(self._delivery, return_exceptions=True)
            conn = get_connection(self.db_path)
            try:
                release_owner_claims(conn, owner=self.owner)
                with transaction(conn, immediate=True):
                    conn.execute(
                        "DELETE FROM background_worker_leases WHERE name=? AND owner=?",
                        (LEADER_LEASE, self.owner),
                    )
            finally:
                conn.close()


async def run_until_request_terminal(
    worker: SchedulingWorker,
    request_id: str,
    *,
    timeout: float = 600,
) -> dict:
    from core.scrape_queue import serialize_request

    deadline = asyncio.get_running_loop().time() + timeout
    worker.notify()
    while asyncio.get_running_loop().time() < deadline:
        conn = get_connection(worker.db_path)
        try:
            request = serialize_request(conn, request_id)
            if request["status"] in {"succeeded", "partial", "failed", "cancelled"}:
                return request
        finally:
            conn.close()
        await asyncio.sleep(0.1)
    raise TimeoutError(f"Scrape request {request_id} did not finish before the timeout")


class SchedulingWorkerThread:
    """Dashboard host wrapper keeping scraper transactions off Uvicorn's loop."""

    def __init__(self, *, db_path: str | Path, settings: Settings) -> None:
        self.worker = SchedulingWorker(db_path=db_path, settings=settings)
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return

        def run() -> None:
            loop = asyncio.new_event_loop()
            self._loop = loop
            asyncio.set_event_loop(loop)
            loop.run_until_complete(self.worker.start())
            self._ready.set()
            assert self.worker._dispatcher is not None
            loop.run_until_complete(self.worker._dispatcher)
            loop.close()

        self._thread = threading.Thread(
            target=run, name="jobify-automation-worker", daemon=True
        )
        self._thread.start()
        self._ready.wait(timeout=5)

    def notify(self) -> None:
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self.worker.notify)

    async def stop(self) -> None:
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self.worker._stop.set)
            self._loop.call_soon_threadsafe(self.worker._wake.set)
        if self._thread:
            await asyncio.to_thread(
                self._thread.join, self.worker.settings.automation_shutdown_timeout + 2
            )
            if self._thread.is_alive():
                logger.error("Automation worker thread did not stop before its deadline")
