"""Greenhouse public job-board adapter."""

from __future__ import annotations

import html
import re

from bs4 import BeautifulSoup

from core.ats_contracts import endpoint_url, validate_greenhouse_envelope
from scrapers.base_scraper import BaseScraper, JobData, SourceSnapshot


def normalize_greenhouse_description(value: str | None) -> str | None:
    """Decode escaped markup and preserve readable paragraph/list breaks."""
    if not value:
        return None
    decoded = html.unescape(value)
    soup = BeautifulSoup(decoded, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for item in soup.find_all("li"):
        item.insert_before("\n• ")
        item.append("\n")
    for block in soup.find_all(["p", "div", "section", "h1", "h2", "h3", "h4"]):
        block.insert_before("\n")
        block.append("\n")
    text = soup.get_text(" ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() or None


class GreenhouseScraper(BaseScraper):
    platform = "greenhouse"

    async def fetch_jobs(self, slug: str) -> SourceSnapshot:
        response = await self.get_with_retry(
            endpoint_url("greenhouse", slug), params={"content": "true"}
        )
        data = response.json()
        jobs = validate_greenhouse_envelope(data)
        return SourceSnapshot(jobs, is_complete=True, snapshot_at=self.snapshot_now())

    def parse_job(self, raw: dict) -> JobData:
        job_id = raw["id"]
        title = str(raw.get("title") or "").strip()
        location_data = raw.get("location") or {}
        location = location_data.get("name") if isinstance(location_data, dict) else None
        return JobData(
            source_job_id=str(job_id).strip(),
            title=title,
            location=location,
            description=normalize_greenhouse_description(raw.get("content")),
            job_url=raw.get("absolute_url"),
            posted_date=raw.get("first_published") or raw.get("updated_at"),
        )
