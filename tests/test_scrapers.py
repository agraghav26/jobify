"""Tests for scrapers: base_scraper, greenhouse, lever."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from core.db import add_company, add_job, get_connection, get_jobs, init_db
from scrapers.base_scraper import JobData, ScrapeResult
from scrapers.greenhouse import GreenhouseScraper
from scrapers.lever import LeverScraper

_FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Shared test fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def db_path(tmp_path):
    path = str(tmp_path / "test.db")
    init_db(path)
    return path


@pytest.fixture
def conn(db_path):
    c = get_connection(db_path)
    yield c
    c.close()


def _mock_client(status_code=200, json_data=None):
    """Create a mocked httpx.AsyncClient with a preset response."""
    mock_resp = MagicMock()
    mock_resp.status_code = status_code
    mock_resp.json.return_value = json_data
    if status_code >= 400:
        mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            f"HTTP {status_code}", request=MagicMock(), response=mock_resp
        )
    else:
        mock_resp.raise_for_status.return_value = None
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get = AsyncMock(return_value=mock_resp)
    return client


# ---------------------------------------------------------------------------
# Dataclass tests
# ---------------------------------------------------------------------------

class TestJobData:

    def test_minimal_creation(self):
        job = JobData(source_job_id="123", title="SWE")
        assert job.source_job_id == "123"
        assert job.title == "SWE"
        assert job.location is None
        assert job.description is None
        assert job.salary_range is None

    def test_full_creation(self):
        job = JobData(
            source_job_id="456",
            title="Backend Engineer",
            location="Bangalore",
            description="Build APIs",
            job_url="https://example.com/jobs/456",
            posted_date="2026-04-10T08:00:00Z",
            salary_range="$150k-$200k",
        )
        assert job.location == "Bangalore"
        assert job.salary_range == "$150k-$200k"


class TestScrapeResult:

    def test_defaults(self):
        result = ScrapeResult(company_name="Acme", company_id=1, ats_platform="greenhouse")
        assert result.total_found == 0
        assert result.new_added == 0
        assert result.duplicates_skipped == 0
        assert result.errors == 0
        assert result.error_messages == []

    def test_error_tracking(self):
        result = ScrapeResult(company_name="Acme", company_id=1, ats_platform="lever")
        result.errors = 2
        result.error_messages.append("HTTP 404")
        result.error_messages.append("Parse error")
        assert len(result.error_messages) == 2


# ---------------------------------------------------------------------------
# Greenhouse scraper tests
# ---------------------------------------------------------------------------

class TestGreenhouseScraper:

    def _load_fixture(self):
        return json.loads((_FIXTURES / "greenhouse_scraper_sample.json").read_text())

    def test_fetch_jobs_success(self):
        fixture = self._load_fixture()
        client = _mock_client(json_data=fixture)
        scraper = GreenhouseScraper(conn=None, client=client)

        jobs = asyncio.run(scraper.fetch_jobs("testcorp"))
        assert len(jobs) == 3
        assert jobs[0]["title"] == "Senior Software Engineer"
        client.get.assert_called_once()

    def test_fetch_jobs_404(self):
        client = _mock_client(status_code=404)
        scraper = GreenhouseScraper(conn=None, client=client)

        with pytest.raises(httpx.HTTPStatusError):
            asyncio.run(scraper.fetch_jobs("nonexistent"))

    def test_parse_job_full_fields(self):
        fixture = self._load_fixture()
        scraper = GreenhouseScraper(conn=None, client=None)

        job = scraper.parse_job(fixture["jobs"][0])
        assert job.source_job_id == "4567890"
        assert job.title == "Senior Software Engineer"
        assert job.location == "Bangalore, India"
        assert job.job_url == "https://boards.greenhouse.io/testcorp/jobs/4567890"
        assert job.posted_date == "2026-04-10T08:30:00Z"
        assert "platform team" in job.description

    def test_parse_job_missing_location(self):
        """Third fixture entry has no location — should return None, not crash."""
        fixture = self._load_fixture()
        scraper = GreenhouseScraper(conn=None, client=None)

        job = scraper.parse_job(fixture["jobs"][2])
        assert job.source_job_id == "4567892"
        assert job.title == "Product Manager"
        assert job.location is None

    def test_scrape_company_inserts_jobs(self, conn):
        fixture = self._load_fixture()
        client = _mock_client(json_data=fixture)
        cid = add_company(conn, name="TestCorp", ats_platform="greenhouse",
                          ats_slug="testcorp", is_watchlist=True)

        scraper = GreenhouseScraper(conn=conn, client=client)
        result = asyncio.run(scraper.scrape_company(cid, "TestCorp", "testcorp"))

        assert result.total_found == 3
        assert result.new_added == 3
        assert result.duplicates_skipped == 0
        assert result.errors == 0

        jobs = get_jobs(conn)
        assert len(jobs) == 3
        assert jobs[0]["source"] == "greenhouse"

    def test_scrape_company_deduplicates(self, conn):
        """Run twice — second pass should find all as duplicates."""
        fixture = self._load_fixture()
        client = _mock_client(json_data=fixture)
        cid = add_company(conn, name="TestCorp", ats_platform="greenhouse",
                          ats_slug="testcorp", is_watchlist=True)

        scraper = GreenhouseScraper(conn=conn, client=client)
        result1 = asyncio.run(scraper.scrape_company(cid, "TestCorp", "testcorp"))
        assert result1.new_added == 3

        result2 = asyncio.run(scraper.scrape_company(cid, "TestCorp", "testcorp"))
        assert result2.new_added == 0
        assert result2.duplicates_skipped == 3

        # DB should still have exactly 3 jobs
        assert len(get_jobs(conn)) == 3


# ---------------------------------------------------------------------------
# Lever scraper tests
# ---------------------------------------------------------------------------

class TestLeverScraper:

    def _load_fixture(self):
        return json.loads((_FIXTURES / "lever_scraper_sample.json").read_text())

    def test_fetch_jobs_success(self):
        fixture = self._load_fixture()
        client = _mock_client(json_data=fixture)
        scraper = LeverScraper(conn=None, client=client)

        jobs = asyncio.run(scraper.fetch_jobs("testcorp"))
        assert len(jobs) == 3
        assert jobs[0]["text"] == "Senior Software Engineer"

    def test_fetch_jobs_404(self):
        client = _mock_client(status_code=404)
        scraper = LeverScraper(conn=None, client=client)

        with pytest.raises(httpx.HTTPStatusError):
            asyncio.run(scraper.fetch_jobs("nonexistent"))

    def test_parse_job_full_fields(self):
        fixture = self._load_fixture()
        scraper = LeverScraper(conn=None, client=None)

        job = scraper.parse_job(fixture[0])
        assert job.source_job_id == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeee01"
        assert job.title == "Senior Software Engineer"
        assert job.location == "Bangalore, India"
        assert job.job_url == "https://jobs.lever.co/testcorp/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeee01"
        assert "platform infrastructure" in job.description

    def test_parse_job_epoch_conversion(self):
        """Verify createdAt epoch ms is converted to ISO 8601."""
        fixture = self._load_fixture()
        scraper = LeverScraper(conn=None, client=None)

        job = scraper.parse_job(fixture[0])
        assert job.posted_date is not None
        assert "2024-04-09" in job.posted_date  # 1712700000000 ms = 2024-04-09T22:00:00Z

    def test_parse_job_missing_location(self):
        """Third fixture entry has no location in categories — should be None."""
        fixture = self._load_fixture()
        scraper = LeverScraper(conn=None, client=None)

        job = scraper.parse_job(fixture[2])
        assert job.title == "Product Manager"
        assert job.location is None

    def test_scrape_company_inserts_jobs(self, conn):
        fixture = self._load_fixture()
        client = _mock_client(json_data=fixture)
        cid = add_company(conn, name="LeverCorp", ats_platform="lever",
                          ats_slug="levercorp", is_watchlist=True)

        scraper = LeverScraper(conn=conn, client=client)
        result = asyncio.run(scraper.scrape_company(cid, "LeverCorp", "levercorp"))

        assert result.total_found == 3
        assert result.new_added == 3
        assert result.duplicates_skipped == 0

        jobs = get_jobs(conn)
        assert len(jobs) == 3
        assert jobs[0]["source"] == "lever"

    def test_scrape_company_deduplicates(self, conn):
        fixture = self._load_fixture()
        client = _mock_client(json_data=fixture)
        cid = add_company(conn, name="LeverCorp", ats_platform="lever",
                          ats_slug="levercorp", is_watchlist=True)

        scraper = LeverScraper(conn=conn, client=client)
        asyncio.run(scraper.scrape_company(cid, "LeverCorp", "levercorp"))

        result2 = asyncio.run(scraper.scrape_company(cid, "LeverCorp", "levercorp"))
        assert result2.new_added == 0
        assert result2.duplicates_skipped == 3


# ---------------------------------------------------------------------------
# Cross-source deduplication
# ---------------------------------------------------------------------------

class TestCrossSourceDedup:

    def test_fuzzy_match_across_sources(self, conn):
        """A job inserted via greenhouse should be detected as duplicate
        when lever tries to insert the same company+title+location."""
        cid = add_company(conn, name="SharedCorp", is_watchlist=True)

        # Insert a job from greenhouse
        add_job(
            conn,
            source="greenhouse",
            title="Backend Engineer",
            company_id=cid,
            source_job_id="gh-999",
            location="Bangalore, India",
        )

        # Now try inserting the same job from lever (different source_job_id)
        lever_fixture = [{
            "id": "lever-uuid-999",
            "text": "Backend Engineer",
            "categories": {"location": "Bangalore, India"},
            "createdAt": 1712700000000,
            "descriptionPlain": "Same job from lever",
            "hostedUrl": "https://jobs.lever.co/sharedcorp/lever-uuid-999",
        }]
        client = _mock_client(json_data=lever_fixture)
        scraper = LeverScraper(conn=conn, client=client)
        result = asyncio.run(scraper.scrape_company(cid, "SharedCorp", "sharedcorp"))

        assert result.total_found == 1
        assert result.duplicates_skipped == 1
        assert result.new_added == 0

        # Still only 1 job in DB
        assert len(get_jobs(conn)) == 1


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------

class TestScrapeErrorHandling:

    def test_http_error_returns_result_with_error(self, conn):
        """HTTP 404 should not crash — returns ScrapeResult with error."""
        client = _mock_client(status_code=404)
        cid = add_company(conn, name="GoneCorp", ats_platform="greenhouse",
                          ats_slug="gonecorp", is_watchlist=True)

        scraper = GreenhouseScraper(conn=conn, client=client)
        result = asyncio.run(scraper.scrape_company(cid, "GoneCorp", "gonecorp"))

        assert result.errors == 1
        assert result.total_found == 0
        assert result.new_added == 0
        assert "HTTP 404" in result.error_messages[0]

    def test_malformed_job_skipped(self, conn):
        """A job missing required 'id' field should be skipped, not crash."""
        bad_fixture = {"jobs": [
            {"title": "Missing ID Job", "location": {"name": "NY"}},
            {"id": 111, "title": "Good Job", "location": {"name": "SF"}},
        ]}
        client = _mock_client(json_data=bad_fixture)
        cid = add_company(conn, name="MixedCorp", ats_platform="greenhouse",
                          ats_slug="mixedcorp", is_watchlist=True)

        scraper = GreenhouseScraper(conn=conn, client=client)
        result = asyncio.run(scraper.scrape_company(cid, "MixedCorp", "mixedcorp"))

        assert result.total_found == 2
        assert result.errors == 1  # bad job
        assert result.new_added == 1  # good job still inserted
