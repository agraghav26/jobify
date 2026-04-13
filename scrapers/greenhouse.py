"""
Greenhouse ATS career page scraper.

Scrapes all job postings for companies using Greenhouse via their
public boards API. One scraper covers all Greenhouse companies
in the watchlist.

API: https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true
"""

from __future__ import annotations

import httpx

from core.logger import get_logger
from scrapers.base_scraper import BaseScraper, JobData

logger = get_logger(__name__)

API_BASE = "https://boards-api.greenhouse.io/v1/boards"


class GreenhouseScraper(BaseScraper):
    """Scraper for Greenhouse ATS public boards API."""

    platform = "greenhouse"

    async def fetch_jobs(self, slug: str) -> list[dict]:
        """Fetch all jobs from Greenhouse boards API with full descriptions."""
        url = f"{API_BASE}/{slug}/jobs"
        resp = await self.client.get(url, params={"content": "true"})
        resp.raise_for_status()
        data = resp.json()
        jobs = data.get("jobs", [])
        if not isinstance(jobs, list):
            return []
        return jobs

    def parse_job(self, raw: dict) -> JobData:
        """Parse a Greenhouse job dict into normalized JobData."""
        job_id = raw["id"]
        title = raw.get("title", "")
        location = raw.get("location", {}).get("name") if raw.get("location") else None
        url = raw.get("absolute_url")
        description = raw.get("content")
        posted_date = raw.get("updated_at")

        return JobData(
            source_job_id=str(job_id),
            title=title,
            location=location,
            description=description,
            job_url=url,
            posted_date=posted_date,
        )
