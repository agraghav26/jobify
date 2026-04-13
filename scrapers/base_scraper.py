"""
Abstract base class for ATS career page scrapers.

Each ATS platform scraper inherits from BaseScraper and implements
two methods: fetch_jobs() and parse_job(). The base class handles
deduplication, DB insertion, error handling, and result reporting.

Library-first design: scraper instances are created with a DB connection
and httpx client, and can be driven from CLI, scheduler, or dashboard.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field

import httpx

from core.db import add_job, find_duplicate_job
from core.logger import get_logger

logger = get_logger(__name__)


@dataclass
class JobData:
    """Normalized job data extracted from any ATS API response.

    Intermediate format between raw API data and the DB.
    Every scraper's parse_job() produces one of these.
    """

    source_job_id: str
    title: str
    location: str | None = None
    description: str | None = None
    job_url: str | None = None
    posted_date: str | None = None
    salary_range: str | None = None


@dataclass
class ScrapeResult:
    """Summary of a single scrape run for one company."""

    company_name: str
    company_id: int
    ats_platform: str
    total_found: int = 0
    new_added: int = 0
    duplicates_skipped: int = 0
    errors: int = 0
    error_messages: list[str] = field(default_factory=list)


class BaseScraper(abc.ABC):
    """Abstract base for ATS platform scrapers.

    Subclasses set ``platform`` and implement ``fetch_jobs`` + ``parse_job``.
    The shared ``scrape_company`` pipeline handles dedup, insertion, and
    error reporting.
    """

    platform: str  # "greenhouse", "lever", etc. — set by subclass

    def __init__(self, conn, client: httpx.AsyncClient):
        self.conn = conn
        self.client = client

    @abc.abstractmethod
    async def fetch_jobs(self, slug: str) -> list[dict]:
        """Fetch raw job listings from the ATS API.

        Returns the raw list of job dicts from the API response.
        Raises httpx.HTTPStatusError on 4xx/5xx.
        """
        ...

    @abc.abstractmethod
    def parse_job(self, raw: dict) -> JobData:
        """Parse a single raw API job dict into normalized JobData."""
        ...

    async def scrape_company(
        self, company_id: int, company_name: str, slug: str
    ) -> ScrapeResult:
        """Full scrape pipeline for one company: fetch, parse, dedup, insert."""
        result = ScrapeResult(
            company_name=company_name,
            company_id=company_id,
            ats_platform=self.platform,
        )

        # 1. Fetch
        try:
            raw_jobs = await self.fetch_jobs(slug)
        except httpx.HTTPStatusError as exc:
            msg = f"HTTP {exc.response.status_code} for {slug}"
            result.errors = 1
            result.error_messages.append(msg)
            logger.warning("Scrape failed for %s: %s", company_name, msg)
            return result
        except (httpx.HTTPError, Exception) as exc:
            msg = f"{type(exc).__name__}: {exc}"
            result.errors = 1
            result.error_messages.append(msg)
            logger.warning("Scrape failed for %s: %s", company_name, msg)
            return result

        result.total_found = len(raw_jobs)

        # 2. Parse + dedup + insert
        for raw in raw_jobs:
            try:
                job = self.parse_job(raw)
            except (KeyError, TypeError, ValueError) as exc:
                result.errors += 1
                result.error_messages.append(f"Parse error: {exc}")
                logger.debug("Parse error in %s job: %s", company_name, exc)
                continue

            # Dedup: exact source_job_id first, then fuzzy company+title+location
            dup = find_duplicate_job(
                self.conn,
                source_job_id=job.source_job_id,
                company_name=company_name,
                title=job.title,
                location=job.location,
            )
            if dup:
                result.duplicates_skipped += 1
                continue

            add_job(
                self.conn,
                source=self.platform,
                title=job.title,
                company_id=company_id,
                source_job_id=job.source_job_id,
                description=job.description,
                location=job.location,
                salary_range=job.salary_range,
                job_url=job.job_url,
                posted_date=job.posted_date,
            )
            result.new_added += 1

        logger.info(
            "Scraped %s: %d found, %d new, %d dupes, %d errors",
            company_name, result.total_found, result.new_added,
            result.duplicates_skipped, result.errors,
        )
        return result
