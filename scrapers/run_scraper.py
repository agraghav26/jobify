"""
CLI runner for ATS scrapers.

Usage:
    python -m scrapers.run_scraper                      # scrape all classified companies
    python -m scrapers.run_scraper --platform greenhouse # only greenhouse
    python -m scrapers.run_scraper --company "Anthropic" # single company
"""

from __future__ import annotations

import argparse
import asyncio

import httpx

from core.db import get_connection, get_companies, init_db
from core.logger import get_logger
from scrapers.base_scraper import ScrapeResult
from scrapers.greenhouse import GreenhouseScraper
from scrapers.lever import LeverScraper

logger = get_logger(__name__)

SUPPORTED_PLATFORMS = {"greenhouse": GreenhouseScraper, "lever": LeverScraper}
REQUEST_TIMEOUT = 15.0
CONCURRENCY_LIMIT = 5
USER_AGENT = "Jobify Scraper/1.0"


def _get_scrapeable_companies(conn, platform: str | None, company_name: str | None):
    """Return list of (company_row, scraper_class) tuples to scrape."""
    companies = get_companies(conn, watchlist_only=True)
    targets = []

    for row in companies:
        ats = row["ats_platform"]
        slug = row["ats_slug"]

        if ats not in SUPPORTED_PLATFORMS or not slug:
            continue
        if platform and ats != platform:
            continue
        if company_name and row["name"].lower() != company_name.lower():
            continue

        targets.append((row, SUPPORTED_PLATFORMS[ats]))

    return targets


async def _run_scrape(targets, conn) -> list[ScrapeResult]:
    """Run scrapers for all target companies."""
    sem = asyncio.Semaphore(CONCURRENCY_LIMIT)
    results: list[ScrapeResult] = []

    async with httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT,
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
    ) as client:
        async def scrape_one(row, scraper_cls):
            async with sem:
                scraper = scraper_cls(conn=conn, client=client)
                return await scraper.scrape_company(
                    row["id"], row["name"], row["ats_slug"]
                )

        tasks = [scrape_one(row, cls) for row, cls in targets]
        results = await asyncio.gather(*tasks)

    return list(results)


def _print_report(results: list[ScrapeResult]):
    """Print a formatted summary report."""
    if not results:
        print("\nNo companies to scrape.")
        return

    # Group by platform
    by_platform: dict[str, list[ScrapeResult]] = {}
    for r in results:
        by_platform.setdefault(r.ats_platform, []).append(r)

    totals = {"found": 0, "new": 0, "dupes": 0, "errors": 0}

    print("\n=== Scrape Results ===\n")
    for platform in sorted(by_platform):
        platform_results = by_platform[platform]
        print(f"{platform.upper()} ({len(platform_results)} companies):")
        for r in sorted(platform_results, key=lambda x: x.company_name):
            status = ""
            if r.errors and r.total_found == 0:
                status = f"  ERROR: {r.error_messages[0]}" if r.error_messages else "  ERROR"
            else:
                status = (
                    f"  {r.total_found:>4d} found, {r.new_added:>4d} new, "
                    f"{r.duplicates_skipped:>4d} dupes, {r.errors} errors"
                )
            print(f"  {r.company_name:<30s}{status}")

            totals["found"] += r.total_found
            totals["new"] += r.new_added
            totals["dupes"] += r.duplicates_skipped
            totals["errors"] += r.errors
        print()

    print(
        f"TOTALS: {totals['found']} found, {totals['new']} new, "
        f"{totals['dupes']} duplicates, {totals['errors']} errors"
    )


def main():
    parser = argparse.ArgumentParser(description="Run ATS career page scrapers")
    parser.add_argument(
        "--platform", choices=list(SUPPORTED_PLATFORMS), default=None,
        help="Only scrape companies on this platform",
    )
    parser.add_argument(
        "--company", default=None,
        help="Only scrape this single company (by name)",
    )
    args = parser.parse_args()

    init_db()
    conn = get_connection()

    try:
        targets = _get_scrapeable_companies(conn, args.platform, args.company)
        if not targets:
            print("No matching companies found to scrape.")
            if args.company:
                print(f"  Check: is '{args.company}' on the watchlist with a supported ATS slug?")
            return

        print(f"Scraping {len(targets)} companies...")
        results = asyncio.run(_run_scrape(targets, conn))
        _print_report(results)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
