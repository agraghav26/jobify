"""Tests for tools/ats_classifier.py."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from core.db import add_company, get_company_by_name, get_connection, init_db
from tools.ats_classifier import (
    ClassificationResult,
    _extract_ats_from_html,
    check_greenhouse,
    check_lever,
    classify_company,
    generate_slugs,
    get_classification_report,
    save_classification,
)

_FIXTURES = Path(__file__).parent / "fixtures"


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


# ---------------------------------------------------------------------------
# Slug generation
# ---------------------------------------------------------------------------

class TestGenerateSlugs:

    def test_single_word(self):
        slugs = generate_slugs("Anthropic")
        assert "anthropic" in slugs

    def test_multi_word(self):
        slugs = generate_slugs("Goldman Sachs")
        assert "goldmansachs" in slugs
        assert "goldman-sachs" in slugs
        assert "goldman_sachs" in slugs

    def test_no_company_specific_hints(self):
        slugs = generate_slugs("Meta")
        assert slugs == ["meta"]

    def test_special_characters_removed(self):
        slugs = generate_slugs("De Shaw & Co.")
        # Should still generate valid slugs
        assert all(c.isalnum() or c in "-_" for s in slugs for c in s)

    def test_case_insensitive_generation(self):
        assert generate_slugs("HRT") == generate_slugs("hrt")

    def test_deduplicates(self):
        slugs = generate_slugs("Stripe")
        assert len(slugs) == len(set(slugs))


# ---------------------------------------------------------------------------
# HTML scanning
# ---------------------------------------------------------------------------

class TestExtractAtsFromHtml:

    def test_finds_greenhouse(self):
        html = (_FIXTURES / "career_page_with_greenhouse.html").read_text()
        result = _extract_ats_from_html(html)
        assert result is not None
        platform, slug = result
        assert platform == "greenhouse"
        assert slug == "testcorp"

    def test_finds_lever(self):
        html = '<iframe src="https://jobs.lever.co/acme"></iframe>'
        result = _extract_ats_from_html(html)
        assert result is not None
        assert result[0] == "lever"
        assert result[1] == "acme"

    def test_no_ats_in_custom_page(self):
        html = (_FIXTURES / "career_page_custom.html").read_text()
        result = _extract_ats_from_html(html)
        assert result is None

    def test_finds_workday(self):
        html = '<a href="https://company.wd5.myworkdayjobs.com/careers">Jobs</a>'
        result = _extract_ats_from_html(html)
        assert result is not None
        assert result[0] == "workday"


# ---------------------------------------------------------------------------
# ATS probe functions (mocked HTTP)
# ---------------------------------------------------------------------------

class TestCheckGreenhouse:

    def test_match(self):
        fixture_data = json.loads((_FIXTURES / "greenhouse_response.json").read_text())
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = fixture_data

        client = AsyncMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(return_value=mock_resp)

        result = asyncio.run(check_greenhouse(client, "testcompany"))
        assert result is not None
        assert result.ats_platform == "greenhouse"
        assert result.ats_slug == "testcompany"
        assert result.job_count == 2

    def test_404_returns_none(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 404

        client = AsyncMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(return_value=mock_resp)

        result = asyncio.run(check_greenhouse(client, "nonexistent"))
        assert result is None


class TestCheckLever:

    def test_match(self):
        fixture_data = json.loads((_FIXTURES / "lever_response.json").read_text())
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = fixture_data

        client = AsyncMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(return_value=mock_resp)

        result = asyncio.run(check_lever(client, "testcompany"))
        assert result is not None
        assert result.ats_platform == "lever"
        assert result.job_count == 2


# ---------------------------------------------------------------------------
# Full classification pipeline
# ---------------------------------------------------------------------------

class TestClassifyCompany:

    def test_greenhouse_match_uses_strict_safe_discovery(self):
        def handler(request):
            if request.url.host == "boards-api.greenhouse.io" and "/anthropic/" in request.url.path:
                return httpx.Response(200, json={"jobs": []})
            return httpx.Response(404)

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await classify_company(
                    client, "Anthropic", resolver=lambda _host: ["93.184.216.34"]
                )

        result = asyncio.run(run())
        assert result.ats_platform == "greenhouse"
        assert result.company_name == "Anthropic"

    def test_manual_url_override(self):
        def handler(request):
            if request.url.host == "example.com":
                return httpx.Response(200, text="<html><body>Jobs here</body></html>")
            return httpx.Response(404)

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await classify_company(
                    client, "TestCorp", manual_url="https://example.com/careers",
                    resolver=lambda _host: ["93.184.216.34"],
                )

        result = asyncio.run(run())
        assert result.detection_method == "custom_career_page_detected"
        assert result.career_page_url == "https://example.com/careers"
        assert result.ats_platform == "custom"

    def test_unknown_when_nothing_matches(self):
        async def run():
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _request: httpx.Response(404))
            ) as client:
                return await classify_company(
                    client, "ObscureCorp", resolver=lambda _host: ["93.184.216.34"]
                )

        result = asyncio.run(run())
        assert result.ats_platform is None
        assert result.detection_method == "unknown"


# ---------------------------------------------------------------------------
# DB persistence
# ---------------------------------------------------------------------------

class TestSaveClassification:

    def test_legacy_result_is_queued_as_unverified_hints(self, conn):
        add_company(conn, name="Anthropic", is_watchlist=True)
        result = ClassificationResult(
            company_name="Anthropic",
            ats_platform="greenhouse",
            ats_slug="anthropic",
            career_page_url="https://boards.greenhouse.io/anthropic",
            detection_method="ats_probe",
            job_count=142,
        )
        save_classification(conn, result)

        row = get_company_by_name(conn, "Anthropic")
        assert row["ats_platform"] is None
        assert row["ats_slug"] is None
        assert row["career_page_url"] == "https://boards.greenhouse.io/anthropic"
        assert row["last_verified"] is None
        run = conn.execute("SELECT * FROM company_discovery_runs").fetchone()
        assert run["status"] == "queued"

    def test_skips_unknown_company(self, conn):
        result = ClassificationResult(
            company_name="NotInDB",
            ats_platform="lever",
        )
        # Should not raise
        save_classification(conn, result)


class TestGetClassificationReport:

    def test_groups_by_platform(self, conn):
        add_company(conn, name="A", is_watchlist=True, ats_platform="greenhouse")
        add_company(conn, name="B", is_watchlist=True, ats_platform="greenhouse")
        add_company(conn, name="C", is_watchlist=True, ats_platform="lever")
        add_company(conn, name="D", is_watchlist=True)  # no platform

        report = get_classification_report(conn)
        assert report["states"]["needs_input"] == 4
        assert report["eligible_target_count"] == 0
