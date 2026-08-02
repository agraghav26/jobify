"""Lever public postings adapter."""

from __future__ import annotations

from datetime import datetime, timezone

from core.ats_contracts import endpoint_url, validate_lever_envelope
from scrapers.base_scraper import BaseScraper, JobData, SourceSnapshot


class LeverScraper(BaseScraper):
    platform = "lever"

    async def fetch_jobs(self, slug: str) -> SourceSnapshot:
        response = await self.get_with_retry(endpoint_url("lever", slug))
        data = response.json()
        return SourceSnapshot(
            validate_lever_envelope(data), is_complete=True,
            snapshot_at=self.snapshot_now(),
        )

    def parse_job(self, raw: dict) -> JobData:
        job_id = str(raw["id"]).strip()
        categories = raw.get("categories") or {}
        created_ms = raw.get("createdAt")
        posted_date = None
        if isinstance(created_ms, (int, float)):
            posted_date = datetime.fromtimestamp(
                created_ms / 1000, tz=timezone.utc
            ).isoformat()
        return JobData(
            source_job_id=job_id,
            title=str(raw.get("text") or "").strip(),
            location=categories.get("location") if isinstance(categories, dict) else None,
            description=raw.get("descriptionPlain"),
            job_url=raw.get("hostedUrl") or raw.get("applyUrl"),
            posted_date=posted_date,
        )
