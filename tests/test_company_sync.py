"""Tests for tools/company_sync.py."""

import pytest

from core.db import (
    add_company,
    get_companies,
    get_company_by_name,
    get_connection,
    init_db,
)
from tools.company_sync import (
    add_single_company,
    load_companies_from_file,
    remove_single_company,
    sync_companies,
)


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


class TestLoadCompaniesFromFile:

    def test_basic_load(self, tmp_path):
        f = tmp_path / "companies.txt"
        f.write_text("Anthropic\nStripe\nGoogle\n")
        result = load_companies_from_file(str(f))
        assert result == ["Anthropic", "Stripe", "Google"]

    def test_strips_whitespace(self, tmp_path):
        f = tmp_path / "companies.txt"
        f.write_text("  Google \nStripe\n  Anthropic  \n")
        result = load_companies_from_file(str(f))
        assert "Google" in result
        assert "Anthropic" in result

    def test_skips_blank_lines(self, tmp_path):
        f = tmp_path / "companies.txt"
        f.write_text("Anthropic\n\n\nStripe\n")
        result = load_companies_from_file(str(f))
        assert len(result) == 2

    def test_skips_comment_lines(self, tmp_path):
        f = tmp_path / "companies.txt"
        f.write_text("# legacy watchlist\nAnthropic\n  # note\nStripe\n")
        assert load_companies_from_file(str(f)) == ["Anthropic", "Stripe"]

    def test_deduplicates_case_insensitive(self, tmp_path):
        f = tmp_path / "companies.txt"
        f.write_text("Coinbase\ncoinbase\nCOINBASE\n")
        result = load_companies_from_file(str(f))
        assert len(result) == 1
        assert result[0] == "Coinbase"  # keeps first occurrence

    def test_resolves_aliases(self, tmp_path):
        f = tmp_path / "companies.txt"
        f.write_text("Goldman Sachs\nGS\nStripe\n")
        result = load_companies_from_file(str(f))
        # "GS" resolves to "Goldman Sachs", which is already in the list → deduped
        assert "Goldman Sachs" in result
        assert "GS" not in result
        assert len(result) == 2  # Goldman Sachs + Stripe


class TestSyncCompanies:

    def test_adds_new_companies(self, conn):
        result = sync_companies(conn, ["Anthropic", "Stripe"])
        assert result.added == ["Anthropic", "Stripe"]
        assert len(get_companies(conn, watchlist_only=True)) == 2

    def test_removes_from_watchlist(self, conn):
        add_company(conn, name="OldCorp", is_watchlist=True)
        result = sync_companies(conn, ["NewCorp"])
        assert "OldCorp" in result.removed_from_watchlist
        row = get_company_by_name(conn, "OldCorp")
        assert row["is_watchlist"] == 0

    def test_preserves_data_on_removal(self, conn):
        add_company(conn, name="OldCorp", is_watchlist=True,
                    ats_platform="greenhouse", ats_slug="oldcorp")
        sync_companies(conn, [])
        row = get_company_by_name(conn, "OldCorp")
        assert row is not None  # not deleted
        assert row["ats_platform"] == "greenhouse"  # data preserved
        assert row["is_watchlist"] == 0

    def test_reactivates_previously_removed(self, conn):
        add_company(conn, name="Returning", is_watchlist=False)
        result = sync_companies(conn, ["Returning"])
        assert "Returning" in result.reactivated
        row = get_company_by_name(conn, "Returning")
        assert row["is_watchlist"] == 1

    def test_already_current(self, conn):
        add_company(conn, name="Stable", is_watchlist=True)
        result = sync_companies(conn, ["Stable"])
        assert "Stable" in result.already_current
        assert len(result.added) == 0
        assert len(result.removed_from_watchlist) == 0

    def test_dry_run_no_changes(self, conn):
        result = sync_companies(conn, ["NewCorp"], dry_run=True)
        assert result.added == ["NewCorp"]
        # But nothing actually written to DB
        assert len(get_companies(conn)) == 0


class TestAddSingleCompany:

    def test_adds_new(self, conn):
        cid = add_single_company(conn, "Anthropic")
        assert cid > 0
        row = get_company_by_name(conn, "Anthropic")
        assert row["is_watchlist"] == 1

    def test_idempotent_existing_watchlist(self, conn):
        cid1 = add_single_company(conn, "Anthropic")
        cid2 = add_single_company(conn, "Anthropic")
        assert cid1 == cid2
        assert len(get_companies(conn)) == 1

    def test_reactivates_removed(self, conn):
        cid = add_company(conn, name="Removed", is_watchlist=False)
        returned_id = add_single_company(conn, "Removed")
        assert returned_id == cid
        row = get_company_by_name(conn, "Removed")
        assert row["is_watchlist"] == 1


class TestRemoveSingleCompany:

    def test_removes_from_watchlist(self, conn):
        add_company(conn, name="Target", is_watchlist=True)
        remove_single_company(conn, "Target")
        row = get_company_by_name(conn, "Target")
        assert row["is_watchlist"] == 0

    def test_preserves_data(self, conn):
        add_company(conn, name="Target", is_watchlist=True,
                    ats_platform="lever", ats_slug="target")
        remove_single_company(conn, "Target")
        row = get_company_by_name(conn, "Target")
        assert row is not None
        assert row["ats_platform"] == "lever"

    def test_noop_if_not_found(self, conn):
        # Should not raise
        remove_single_company(conn, "NonExistent")
