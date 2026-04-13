"""Tests for tools/ats_classifier.py."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from core.db import add_company, get_company_by_name, get_connection, init_db
from tools.ats_classifier import (
    ClassificationResult,
    _extract_ats_from_html,
    check_greenhouse,
    check_lever,
    check_ashby,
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
        assert "goldman" in slugs
        assert "gs" in slugs

    def test_hints_come_first(self):
        slugs = generate_slugs("Meta")
        assert slugs[0] == "facebook"
        assert "meta" in slugs

    def test_special_characters_removed(self):
        slugs = generate_slugs("De Shaw & Co.")
        # Should still generate valid slugs
        assert all(c.isalnum() or c == "-" for s in slugs for c in s)

    def test_case_insensitive_hints(self):
        slugs = generate_slugs("HRT")
        assert "hudsonrivertrading" in slugs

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

    def test_greenhouse_match_stops_early(self):
        """If Greenhouse matches, don't try Lever/Ashby/Workday."""
        gh_data = {"jobs": [{"id": 1, "title": "SWE"}]}
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = gh_data

        client = AsyncMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(return_value=mock_resp)

        result = asyncio.run(classify_company(client, "Anthropic"))
        assert result.ats_platform == "greenhouse"
        assert result.company_name == "Anthropic"

    def test_manual_url_override(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "<html><body>Jobs here</body></html>"
        mock_resp.url = "https://example.com/careers"

        client = AsyncMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(return_value=mock_resp)

        result = asyncio.run(
            classify_company(client, "TestCorp", manual_url="https://example.com/careers")
        )
        assert result.detection_method == "manual"
        assert result.career_page_url == "https://example.com/careers"
        assert result.ats_platform == "custom"

    def test_unknown_when_nothing_matches(self):
        mock_resp = MagicMock()
        mock_resp.status_code = 404

        client = AsyncMock(spec=httpx.AsyncClient)
        client.get = AsyncMock(return_value=mock_resp)
        client.post = AsyncMock(return_value=mock_resp)

        result = asyncio.run(classify_company(client, "ObscureCorp"))
        assert result.ats_platform is None
        assert result.detection_method == "unknown"


# ---------------------------------------------------------------------------
# DB persistence
# ---------------------------------------------------------------------------

class TestSaveClassification:

    def test_saves_to_db(self, conn):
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
        assert row["ats_platform"] == "greenhouse"
        assert row["ats_slug"] == "anthropic"
        assert row["career_page_url"] == "https://boards.greenhouse.io/anthropic"
        assert row["last_verified"] is not None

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
        assert len(report["greenhouse"]) == 2
        assert len(report["lever"]) == 1
        assert len(report["unknown"]) == 1
