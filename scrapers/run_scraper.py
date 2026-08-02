"""Library and CLI runner for one-off ATS scrapes."""

from __future__ import annotations

import argparse
import asyncio
import sqlite3

import httpx

from core.config import get_settings
from core.company_discovery import evaluate_scrape_eligibility
from core.db import get_companies, get_connection, init_db
from core.logger import configure_from_settings, get_logger
from core.scrape_queue import (
    ScrapeQueueConflict,
    ScrapeRequestNotFound,
    enqueue_scrape_request,
)
from core.scheduling_worker import SchedulingWorker, run_until_request_terminal
from scrapers.base_scraper import ScrapeResult
from scrapers.greenhouse import GreenhouseScraper
from scrapers.lever import LeverScraper


logger = get_logger(__name__)
SUPPORTED_PLATFORMS = {"greenhouse": GreenhouseScraper, "lever": LeverScraper}
REQUEST_TIMEOUT = 20.0
CONCURRENCY_LIMIT = 5
USER_AGENT = "Jobify/0.5.4 (+durable scraper)"


def _get_scrapeable_companies(conn, platform: str | None, company_name: str | None):
    targets = []
    for row in get_companies(conn, watchlist_only=True):
        ats = row["ats_platform"]
        eligible, reason = evaluate_scrape_eligibility(conn, int(row["id"]))
        if not eligible:
            logger.info(
                "Excluded company_id=%s from scrape selection: %s", row["id"], reason
            )
            continue
        if ats not in SUPPORTED_PLATFORMS or not row["ats_slug"]:
            continue
        if platform and ats != platform:
            continue
        if company_name and row["name"].casefold() != company_name.casefold():
            continue
        targets.append((dict(row), SUPPORTED_PLATFORMS[ats]))
    return targets


def _connection_path(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("PRAGMA database_list").fetchone()
    return row[2] if row and row[2] else None


async def _run_scrape(
    targets,
    conn: sqlite3.Connection | None = None,
    *,
    db_path: str | None = None,
) -> list[ScrapeResult]:
    """Run targets with an independent SQLite connection per company."""
    resolved_path = db_path or (_connection_path(conn) if conn is not None else None)
    shared_memory_connection = conn if not resolved_path else None
    semaphore = asyncio.Semaphore(1 if shared_memory_connection else CONCURRENCY_LIMIT)

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(REQUEST_TIMEOUT),
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
    ) as client:
        async def scrape_one(row, scraper_cls):
            async with semaphore:
                company_conn = shared_memory_connection or get_connection(resolved_path)
                try:
                    try:
                        scraper = scraper_cls(conn=company_conn, client=client)
                        return await scraper.scrape_company(
                            row["id"], row["name"], row["ats_slug"]
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.exception("Unexpected scrape failure for %s", row["name"])
                        return ScrapeResult(
                            company_name=row["name"],
                            company_id=row["id"],
                            ats_platform=row["ats_platform"],
                            source_scope=str(row["ats_slug"]).strip().lower(),
                            error_count=1,
                            error_messages=[f"{type(exc).__name__}: {exc}"],
                            status="failed",
                            reconciliation_status="failed",
                        )
                finally:
                    if company_conn is not shared_memory_connection:
                        company_conn.close()

        return list(await asyncio.gather(
            *(scrape_one(row, scraper_cls) for row, scraper_cls in targets)
        ))


def aggregate_results(results: list[ScrapeResult]) -> dict:
    statuses = [result.status for result in results]
    if not results or all(status == "failed" for status in statuses):
        status = "failed"
    elif any(status in {"failed", "partial"} for status in statuses):
        status = "partial"
    else:
        status = "succeeded"
    return {
        "companies_requested": len(results),
        "total_found": sum(result.total_found for result in results),
        "new_added": sum(result.new_added for result in results),
        "existing_updated": sum(result.existing_updated for result in results),
        "duplicates_skipped": sum(result.duplicates_skipped for result in results),
        "quarantined": sum(result.quarantined for result in results),
        "error_count": sum(result.error_count for result in results),
        "seen_count": sum(result.seen_count for result in results),
        "newly_closed": sum(result.newly_closed for result in results),
        "reopened": sum(result.reopened for result in results),
        "currently_open": (
            sum(result.currently_open or 0 for result in results)
            if results and all(
                result.reconciliation_status == "reconciled"
                and result.currently_open is not None
                for result in results
            )
            else None
        ),
        "status": status,
    }


def _print_report(results: list[ScrapeResult]) -> None:
    if not results:
        print("No companies to scrape.")
        return
    print("\n=== Scrape Results ===\n")
    for result in sorted(results, key=lambda item: (item.ats_platform, item.company_name)):
        print(
            f"{result.company_name:<30} {result.ats_platform:<10} "
            f"{result.total_found:>4} found, {result.new_added:>4} new, "
            f"{result.existing_updated:>4} updated, "
            f"{result.duplicates_skipped:>3} exact repeats, "
            f"{result.newly_closed:>3} closed, {result.reopened:>3} reopened, "
            f"{result.quarantined:>3} quarantined, {result.error_count:>3} errors "
            f"[{result.status}/{result.reconciliation_status}]"
        )
    totals = aggregate_results(results)
    print(
        "\nTOTALS: "
        f"{totals['total_found']} found, {totals['new_added']} new, "
        f"{totals['existing_updated']} updated, "
        f"{totals['duplicates_skipped']} exact repeats, "
        f"{totals['newly_closed']} closed, {totals['reopened']} reopened, "
        f"{totals['quarantined']} quarantined, {totals['error_count']} errors "
        f"[{totals['status']}]"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run ATS career-page scrapers")
    parser.add_argument("--platform", choices=sorted(SUPPORTED_PLATFORMS))
    parser.add_argument("--company", help="Exact watchlist company name")
    parser.add_argument("--no-wait", action="store_true", help="Print the durable request ID and exit")
    args = parser.parse_args()
    settings = get_settings()
    configure_from_settings(settings)
    init_db(settings.db_path, backup_dir=settings.backup_dir)
    conn = get_connection(settings.db_path)
    try:
        company_id = None
        if args.company:
            match = next(
                (row for row in get_companies(conn) if row["name"].casefold() == args.company.casefold()),
                None,
            )
            if match is None:
                print("Requested company was not found.")
                return 1
            company_id = int(match["id"])
        try:
            queued = enqueue_scrape_request(
                conn,
                trigger="manual_company" if company_id is not None else "manual_all",
                company_id=company_id,
                platform=args.platform,
            )
        except (ScrapeQueueConflict, ScrapeRequestNotFound, ValueError) as exc:
            print(str(exc))
            return 1
    finally:
        conn.close()
    request_id = queued.request["id"]
    print(f"Scrape request: {request_id}")
    if args.no_wait:
        return 0
    if queued.request["status"] == "succeeded":
        print(queued.request["message"])
        return 0

    async def consume_or_wait():
        worker = SchedulingWorker(db_path=settings.db_path, settings=settings)
        await worker.start()
        try:
            return await run_until_request_terminal(worker, request_id)
        finally:
            await worker.stop()

    request = asyncio.run(consume_or_wait())
    totals = request["totals"]
    print(
        f"{request['status']}: {totals['total_found']} found, "
        f"{totals['new_added']} new, {totals['existing_updated']} updated, "
        f"{totals['newly_closed']} closed, {totals['reopened']} reopened, "
        f"{totals['quarantined']} quarantined."
    )
    status = request["status"]
    return 0 if status == "succeeded" else (2 if status == "partial" else 1)


if __name__ == "__main__":
    raise SystemExit(main())
