"""
Lever ATS career page scraper.

Scrapes all job postings for companies using Lever via their
public postings API. Covers Lever companies in the watchlist.

API: https://api.lever.co/v0/postings/{slug}
"""

from __future__ import annotations

from datetime import datetime, timezone

import httpx

from core.logger import get_logger
from scrapers.base_scraper import BaseScraper, JobData

logger = get_logger(__name__)

API_BASE = "https://api.lever.co/v0/postings"


class LeverScraper(BaseScraper):
    """Scraper for Lever ATS public postings API."""

    platform = "lever"

    async def fetch_jobs(self, slug: str) -> list[dict]:
        """Fetch all postings from Lever API."""
        url = f"{API_BASE}/{slug}"
        resp = await self.client.get(url)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list):
            return []
        return data

    def parse_job(self, raw: dict) -> JobData:
        """Parse a Lever posting dict into normalized JobData."""
        job_id = raw["id"]
        title = raw.get("text", "")

        categories = raw.get("categories") or {}
        location = categories.get("location")

        url = raw.get("hostedUrl")
        description = raw.get("descriptionPlain")

        # Lever createdAt is epoch milliseconds
        posted_date = None
        created_ms = raw.get("createdAt")
        if created_ms and isinstance(created_ms, (int, float)):
            dt = datetime.fromtimestamp(created_ms / 1000, tz=timezone.utc)
            posted_date = dt.isoformat()

        return JobData(
            source_job_id=job_id,
            title=title,
            location=location,
            description=description,
            job_url=url,
            posted_date=posted_date,
        )
