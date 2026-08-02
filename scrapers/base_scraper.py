"""Shared ATS adapter contract and exact-scope reconciliation pipeline."""

from __future__ import annotations

import abc
import asyncio
import email.utils
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Awaitable, Callable, Iterator

import httpx

from core.db import finalize_scrape, quarantine_record, start_scrape, transaction, _now
from core.identity import IdentityError, JobIdentity, resolve_job_identity
from core.ingestion import ingest_job, serialize_raw_payload
from core.lifecycle import (
    advance_scope_watermark,
    close_missing_jobs,
    count_open_in_scope,
    normalize_source_scope,
    snapshot_is_superseded,
    validate_scope_ownership,
)
from core.logger import get_logger


logger = get_logger(__name__)
TRANSIENT_HTTP_STATUSES = {408, 425, 429, 500, 502, 503, 504}


@dataclass(frozen=True, eq=False)
class SourceSnapshot:
    """Validated adapter response and its source-observation timestamp."""

    records: list[dict]
    is_complete: bool
    snapshot_at: str

    @property
    def raw_records(self) -> list[dict]:
        return self.records

    def __len__(self) -> int:
        return len(self.records)

    def __iter__(self) -> Iterator[dict]:
        return iter(self.records)

    def __getitem__(self, index):
        return self.records[index]

    def __eq__(self, other) -> bool:
        if isinstance(other, SourceSnapshot):
            return (
                self.records == other.records
                and self.is_complete == other.is_complete
                and self.snapshot_at == other.snapshot_at
            )
        if isinstance(other, list):
            return self.records == other
        return NotImplemented


@dataclass
class JobData:
    """Normalized source-owned fields produced by every adapter."""

    source_job_id: str | None
    title: str
    location: str | None = None
    description: str | None = None
    job_url: str | None = None
    posted_date: str | None = None
    salary_range: str | None = None


@dataclass
class ScrapeResult:
    """Committed result contract for one company scrape."""

    company_name: str
    company_id: int
    ats_platform: str
    source_scope: str = ""
    total_found: int = 0
    new_added: int = 0
    existing_updated: int = 0
    duplicates_skipped: int = 0
    quarantined: int = 0
    error_count: int = 0
    error_messages: list[str] = field(default_factory=list)
    status: str = "running"
    seen_count: int = 0
    newly_closed: int = 0
    reopened: int = 0
    currently_open: int | None = None
    reconciliation_status: str = "not_attempted"
    scrape_log_id: int | None = None
    reason_code: str | None = None
    failure_retryable: bool = False

    @property
    def errors(self) -> int:
        return self.error_count

    @errors.setter
    def errors(self, value: int) -> None:
        self.error_count = value

    @property
    def platform(self) -> str:
        return self.ats_platform

    @property
    def jobs_found(self) -> int:
        return self.total_found

    @property
    def jobs_new(self) -> int:
        return self.new_added

    def as_dict(self) -> dict:
        return {
            "company_id": self.company_id,
            "company_name": self.company_name,
            "ats_platform": self.ats_platform,
            "source_scope": self.source_scope,
            "total_found": self.total_found,
            "new_added": self.new_added,
            "existing_updated": self.existing_updated,
            "duplicates_skipped": self.duplicates_skipped,
            "quarantined": self.quarantined,
            "error_count": self.error_count,
            "error_messages": self.error_messages,
            "status": self.status,
            "seen_count": self.seen_count,
            "newly_closed": self.newly_closed,
            "reopened": self.reopened,
            "currently_open": self.currently_open,
            "reconciliation_status": self.reconciliation_status,
            "scrape_log_id": self.scrape_log_id,
            "reason_code": self.reason_code,
            "failure_retryable": self.failure_retryable,
        }


@dataclass(frozen=True)
class _PreparedRecord:
    raw: dict
    job: JobData | None
    identity: JobIdentity | None
    error: str | None = None


class BaseScraper(abc.ABC):
    platform: str
    max_attempts = 3

    def __init__(
        self,
        conn: sqlite3.Connection | None,
        client: httpx.AsyncClient | None,
        *,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.conn = conn
        self.client = client
        self._sleep = sleeper

    @abc.abstractmethod
    async def fetch_jobs(self, slug: str) -> SourceSnapshot: ...

    @abc.abstractmethod
    def parse_job(self, raw: dict) -> JobData: ...

    @staticmethod
    def snapshot_now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _retry_delay(response: httpx.Response, attempt: int) -> float:
        retry_after = response.headers.get("Retry-After") if response.headers else None
        if retry_after:
            try:
                return min(30.0, max(0.0, float(retry_after)))
            except ValueError:
                try:
                    retry_time = email.utils.parsedate_to_datetime(retry_after)
                    if retry_time.tzinfo is None:
                        retry_time = retry_time.replace(tzinfo=timezone.utc)
                    return min(
                        30.0,
                        max(
                            0.0,
                            (retry_time - datetime.now(timezone.utc)).total_seconds(),
                        ),
                    )
                except (TypeError, ValueError):
                    pass
        return 0.25 * (2 ** attempt)

    async def get_with_retry(self, url: str, **kwargs) -> httpx.Response:
        if self.client is None:
            raise RuntimeError("HTTP client is required")
        last_error: Exception | None = None
        for attempt in range(self.max_attempts):
            try:
                response = await self.client.get(url, **kwargs)
                if response.status_code not in TRANSIENT_HTTP_STATUSES:
                    response.raise_for_status()
                    return response
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                last_error = exc
                status = exc.response.status_code
                if status not in TRANSIENT_HTTP_STATUSES or attempt == self.max_attempts - 1:
                    raise
                await self._sleep(self._retry_delay(exc.response, attempt))
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                last_error = exc
                if attempt == self.max_attempts - 1:
                    raise
                await self._sleep(0.25 * (2 ** attempt))
        assert last_error is not None
        raise last_error

    @staticmethod
    def _quarantine_candidate(
        conn: sqlite3.Connection,
        *,
        scrape_id: int,
        company_id: int,
        source: str,
        source_scope: str,
        raw,
        reason: str,
    ) -> None:
        raw_hash, payload = serialize_raw_payload(raw)
        quarantine_record(
            conn,
            scrape_run_id=scrape_id,
            company_id=company_id,
            source=source,
            source_scope=source_scope,
            reason=reason,
            raw_hash=raw_hash,
            raw_payload=payload,
        )

    def _prepare_records(
        self, records: list[dict], source_scope: str
    ) -> tuple[list[_PreparedRecord], int, int, list[str]]:
        prepared: list[_PreparedRecord] = []
        seen: set[tuple[str, str, str]] = set()
        duplicate_count = 0
        parse_error_count = 0
        messages: list[str] = []
        for raw in records:
            try:
                job = self.parse_job(raw)
            except Exception as exc:
                message = f"Parse error: {exc}"
                prepared.append(_PreparedRecord(raw, None, None, message))
                parse_error_count += 1
                messages.append(message)
                continue
            try:
                identity = resolve_job_identity(
                    source=self.platform,
                    source_scope=source_scope,
                    native_job_id=job.source_job_id,
                    job_url=job.job_url,
                )
            except IdentityError as exc:
                message = f"missing_or_invalid_identity: {exc}"
                prepared.append(_PreparedRecord(raw, job, None, message))
                messages.append(message)
                continue
            key = (identity.source, identity.source_scope, identity.source_job_id)
            if key in seen:
                duplicate_count += 1
                continue
            seen.add(key)
            prepared.append(_PreparedRecord(raw, job, identity))
        return prepared, duplicate_count, parse_error_count, messages

    def _best_effort_failed_finalize(
        self,
        scrape_id: int,
        result: ScrapeResult,
        *,
        snapshot_at: str | None,
    ) -> None:
        assert self.conn is not None
        try:
            finalize_scrape(
                self.conn,
                scrape_id,
                total_found=result.total_found,
                new_added=0,
                existing_updated=0,
                duplicates_skipped=result.duplicates_skipped,
                quarantined=0,
                error_count=result.error_count,
                error_messages=result.error_messages,
                status="failed",
                snapshot_at=snapshot_at,
                reconciliation_status="failed",
            )
        except Exception:
            logger.exception("Could not finalize failed scrape log %s", scrape_id)

    async def scrape_company(
        self, company_id: int, company_name: str, slug: str, *, work_claim=None
    ) -> ScrapeResult:
        if self.conn is None:
            raise RuntimeError("Database connection is required for ingestion")
        source, source_scope = normalize_source_scope(self.platform, slug)
        result = ScrapeResult(
            company_name, company_id, source, source_scope=source_scope
        )
        scrape_id = start_scrape(
            self.conn,
            company_id=company_id,
            platform=source,
            source_scope=source_scope,
            scrape_work_item_id=work_claim.id if work_claim else None,
            attempt_number=work_claim.attempt_number if work_claim else None,
        )
        result.scrape_log_id = scrape_id

        try:
            snapshot = await self.fetch_jobs(source_scope)
        except asyncio.CancelledError:
            result.status = "failed"
            result.error_count = 1
            result.error_messages.append("Scrape interrupted")
            self._best_effort_failed_finalize(scrape_id, result, snapshot_at=None)
            raise
        except httpx.HTTPStatusError as exc:
            message = f"HTTP {exc.response.status_code} for {source_scope}"
            result.status = "failed"
            result.error_count = 1
            result.error_messages.append(message)
            result.reason_code = f"http_{exc.response.status_code}"
            result.failure_retryable = exc.response.status_code in TRANSIENT_HTTP_STATUSES
            self._best_effort_failed_finalize(scrape_id, result, snapshot_at=None)
            if exc.response.status_code in {404, 410}:
                from core.company_discovery import record_permanent_invalidation
                if work_claim:
                    record_permanent_invalidation(
                        self.conn, company_id, http_status=exc.response.status_code,
                        expected_platform=work_claim.platform,
                        expected_board_id=work_claim.source_scope,
                        expected_config_revision=work_claim.config_revision,
                        scrape_id=scrape_id,
                    )
            logger.warning("Scrape failed for %s: %s", company_name, message)
            return result
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            result.status = "failed"
            result.error_count = 1
            result.error_messages.append(message)
            result.reason_code = "transport_failure" if isinstance(
                exc, (httpx.TimeoutException, httpx.NetworkError)
            ) else "adapter_failure"
            result.failure_retryable = isinstance(
                exc, (httpx.TimeoutException, httpx.NetworkError)
            )
            self._best_effort_failed_finalize(scrape_id, result, snapshot_at=None)
            logger.warning("Scrape failed for %s: %s", company_name, message)
            return result

        if not isinstance(snapshot, SourceSnapshot) or not isinstance(snapshot.records, list):
            message = "Adapter returned an invalid source snapshot"
            result.status = "failed"
            result.error_count = 1
            result.error_messages.append(message)
            result.reason_code = "invalid_snapshot"
            self._best_effort_failed_finalize(scrape_id, result, snapshot_at=None)
            return result
        try:
            parsed_snapshot_at = datetime.fromisoformat(
                snapshot.snapshot_at.replace("Z", "+00:00")
            )
            if parsed_snapshot_at.tzinfo is None:
                raise ValueError("snapshot timestamp must include a timezone")
        except (AttributeError, TypeError, ValueError) as exc:
            result.status = "failed"
            result.error_count = 1
            result.error_messages.append(f"Invalid snapshot timestamp: {exc}")
            result.reason_code = "invalid_snapshot_timestamp"
            self._best_effort_failed_finalize(scrape_id, result, snapshot_at=None)
            return result

        result.total_found = len(snapshot.records)
        prepared, duplicates, parse_errors, messages = self._prepare_records(
            snapshot.records, source_scope
        )
        result.duplicates_skipped = duplicates

        committed = {
            "new_added": 0,
            "existing_updated": 0,
            "quarantined": 0,
            "seen_count": 0,
            "newly_closed": 0,
            "reopened": 0,
        }
        committed_currently_open: int | None = None
        seen_job_ids: list[int] = []
        try:
            with transaction(self.conn, immediate=True):
                if work_claim:
                    from core.scrape_queue import assert_work_item_fence
                    assert_work_item_fence(self.conn, work_claim)
                watermark = validate_scope_ownership(
                    self.conn,
                    source=source,
                    source_scope=source_scope,
                    company_id=company_id,
                )
                if snapshot_is_superseded(
                    watermark,
                    snapshot_at=snapshot.snapshot_at,
                    scrape_id=scrape_id,
                ):
                    result.status = "partial" if messages else "succeeded"
                    result.error_count = parse_errors
                    result.error_messages = messages
                    result.reconciliation_status = "superseded"
                    finalize_scrape(
                        self.conn, scrape_id,
                        total_found=result.total_found, new_added=0,
                        existing_updated=0, duplicates_skipped=duplicates,
                        quarantined=0, error_count=result.error_count,
                        error_messages=result.error_messages, status=result.status,
                        snapshot_at=snapshot.snapshot_at, seen_count=0,
                        reconciliation_status="superseded",
                    )
                    if work_claim:
                        from core.scrape_queue import finalize_work_item_in_transaction
                        finalize_work_item_in_transaction(
                            self.conn, work_claim, status="superseded",
                            scrape_log_id=scrape_id,
                            result={
                                "total_found": result.total_found,
                                "duplicates_skipped": duplicates,
                                "error_count": parse_errors,
                            },
                            reason_code="lifecycle_watermark_superseded",
                            message="A newer exact-scope snapshot was already applied.",
                        )
                else:
                    for candidate in prepared:
                        if candidate.error:
                            self._quarantine_candidate(
                                self.conn,
                                scrape_id=scrape_id,
                                company_id=company_id,
                                source=source,
                                source_scope=source_scope,
                                raw=candidate.raw,
                                reason=candidate.error,
                            )
                            committed["quarantined"] += 1
                            continue
                        assert candidate.job is not None
                        job = candidate.job
                        outcome = ingest_job(
                            self.conn,
                            source=source,
                            source_scope=source_scope,
                            company_id=company_id,
                            native_job_id=job.source_job_id,
                            title=job.title,
                            description=job.description,
                            location=job.location,
                            salary_range=job.salary_range,
                            job_url=job.job_url,
                            posted_date=job.posted_date,
                            scrape_run_id=scrape_id,
                            snapshot_at=snapshot.snapshot_at,
                            raw=candidate.raw,
                        )
                        if outcome.action == "inserted":
                            committed["new_added"] += 1
                            committed["seen_count"] += 1
                            if outcome.job_id is not None:
                                seen_job_ids.append(int(outcome.job_id))
                            if work_claim and outcome.job_id is not None:
                                from notifications.service import create_pending_event
                                create_pending_event(
                                    self.conn, job_id=int(outcome.job_id),
                                    company_id=company_id, source=source,
                                    source_scope=source_scope,
                                    source_job_id=str(candidate.identity.source_job_id),
                                    scrape_id=scrape_id, work_item_id=work_claim.id,
                                )
                        elif outcome.action == "updated":
                            committed["existing_updated"] += 1
                            committed["seen_count"] += 1
                            committed["reopened"] += int(outcome.reopened)
                            if outcome.job_id is not None:
                                seen_job_ids.append(int(outcome.job_id))
                        else:
                            committed["quarantined"] += 1
                            if outcome.reason:
                                messages.append(outcome.reason)

                    eligible = (
                        snapshot.is_complete
                        and parse_errors == 0
                        and committed["quarantined"] == 0
                    )
                    reconciliation_status = (
                        "reconciled" if eligible else "skipped_incomplete"
                    )
                    currently_open = None
                    if eligible:
                        committed["newly_closed"] = close_missing_jobs(
                            self.conn,
                            source=source,
                            source_scope=source_scope,
                            scrape_run_id=scrape_id,
                            snapshot_at=snapshot.snapshot_at,
                        )
                        currently_open = count_open_in_scope(
                            self.conn, source=source, source_scope=source_scope
                        )
                        committed_currently_open = currently_open
                    advance_scope_watermark(
                        self.conn,
                        source=source,
                        source_scope=source_scope,
                        company_id=company_id,
                        snapshot_at=snapshot.snapshot_at,
                        scrape_id=scrape_id,
                        reconciled=eligible,
                        updated_at=_now(),
                    )
                    final_status = "succeeded" if eligible else "partial"
                    final_error_count = parse_errors
                    finalize_scrape(
                        self.conn,
                        scrape_id,
                        total_found=result.total_found,
                        new_added=committed["new_added"],
                        existing_updated=committed["existing_updated"],
                        duplicates_skipped=duplicates,
                        quarantined=committed["quarantined"],
                        error_count=final_error_count,
                        error_messages=messages,
                        status=final_status,
                        snapshot_at=snapshot.snapshot_at,
                        seen_count=committed["seen_count"],
                        newly_closed=committed["newly_closed"],
                        reopened=committed["reopened"],
                        currently_open=currently_open,
                        reconciliation_status=reconciliation_status,
                    )
                    if work_claim:
                        from notifications.service import finalize_reconciliation
                        from core.scrape_queue import finalize_work_item_in_transaction
                        finalize_reconciliation(
                            self.conn, source=source, source_scope=source_scope,
                            seen_job_ids=seen_job_ids, scrape_id=scrape_id,
                            work_item_id=work_claim.id,
                            request_id=work_claim.notification_request_id,
                            authoritative_complete=eligible,
                        )
                        finalize_work_item_in_transaction(
                            self.conn, work_claim,
                            status="succeeded" if eligible else "partial",
                            scrape_log_id=scrape_id,
                            result={
                                "total_found": result.total_found,
                                "new_added": committed["new_added"],
                                "existing_updated": committed["existing_updated"],
                                "duplicates_skipped": duplicates,
                                "quarantined": committed["quarantined"],
                                "error_count": final_error_count,
                                "seen_count": committed["seen_count"],
                                "newly_closed": committed["newly_closed"],
                                "reopened": committed["reopened"],
                            },
                            reason_code=reconciliation_status,
                            message=(
                                "Complete authoritative snapshot reconciled."
                                if eligible else "Partial snapshot committed positive sightings only."
                            ),
                        )

            # Publish only committed values.
            if result.reconciliation_status != "superseded":
                result.new_added = committed["new_added"]
                result.existing_updated = committed["existing_updated"]
                result.quarantined = committed["quarantined"]
                result.seen_count = committed["seen_count"]
                result.newly_closed = committed["newly_closed"]
                result.reopened = committed["reopened"]
                result.error_count = parse_errors
                result.error_messages = messages
                result.reconciliation_status = (
                    "reconciled"
                    if snapshot.is_complete and not parse_errors and not result.quarantined
                    else "skipped_incomplete"
                )
                result.currently_open = committed_currently_open
                result.status = (
                    "succeeded"
                    if result.reconciliation_status == "reconciled"
                    else "partial"
                )
        except asyncio.CancelledError:
            result.status = "failed"
            result.error_count = 1
            result.error_messages = ["Scrape interrupted"]
            self._best_effort_failed_finalize(
                scrape_id, result, snapshot_at=snapshot.snapshot_at
            )
            raise
        except Exception as exc:
            result.status = "failed"
            result.error_count = 1
            result.error_messages = [f"{type(exc).__name__}: {exc}"]
            result.reason_code = (
                str(exc) if type(exc).__name__ == "WorkItemFencedError"
                else "apply_failure"
            )
            result.failure_retryable = not (
                type(exc).__name__ == "WorkItemFencedError"
                or isinstance(exc, (ValueError, sqlite3.IntegrityError))
            )
            result.reconciliation_status = "failed"
            result.currently_open = None
            self._best_effort_failed_finalize(
                scrape_id, result, snapshot_at=snapshot.snapshot_at
            )
            logger.warning("Scrape apply failed for %s: %s", company_name, exc)
            return result

        logger.info(
            "Scraped %s: %d found, %d seen, %d new, %d updated, "
            "%d closed, %d reopened [%s/%s]",
            company_name, result.total_found, result.seen_count,
            result.new_added, result.existing_updated, result.newly_closed,
            result.reopened, result.status, result.reconciliation_status,
        )
        return result
