"""Read-only live adapter smoke check (no database writes)."""

from __future__ import annotations

import argparse
import asyncio

import httpx

from scrapers.greenhouse import GreenhouseScraper
from scrapers.lever import LeverScraper


async def smoke(greenhouse_slug: str, lever_slug: str) -> int:
    checks = [
        ("greenhouse", greenhouse_slug, GreenhouseScraper),
        ("lever", lever_slug, LeverScraper),
    ]
    failed = 0
    async with httpx.AsyncClient(
        timeout=20.0,
        follow_redirects=True,
        headers={"User-Agent": "Jobify/0.5.4 read-only smoke test"},
    ) as client:
        for platform, slug, scraper_class in checks:
            scraper = scraper_class(conn=None, client=client)
            try:
                raw_jobs = await scraper.fetch_jobs(slug)
                parsed = scraper.parse_job(raw_jobs[0]) if raw_jobs else None
                identity = parsed.source_job_id if parsed else "empty board (valid response)"
                print(f"PASS {platform}:{slug} jobs={len(raw_jobs)} sample_identity={identity}")
            except Exception as exc:
                failed += 1
                print(f"FAIL {platform}:{slug}: {type(exc).__name__}: {exc}")
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only live ATS smoke test")
    parser.add_argument("--greenhouse-slug", default="airbnb")
    parser.add_argument("--lever-slug", default="spotify")
    args = parser.parse_args()
    return asyncio.run(smoke(args.greenhouse_slug, args.lever_slug))


if __name__ == "__main__":
    raise SystemExit(main())
