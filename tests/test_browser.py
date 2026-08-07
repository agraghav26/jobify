"""Browser-level checks for the real HTMX/form request formats."""

from __future__ import annotations

import re
import sqlite3

import pytest

from core.db import get_connection, update_job_status


playwright = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.browser


@pytest.fixture
def page(live_server):
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        browser_page = browser.new_page()
        yield browser_page, live_server
        browser.close()


def test_status_filter_reactivation_and_tailoring_feedback(page):
    page, server = page
    legacy = get_connection(server["db_path"])
    update_job_status(legacy, server["job_id"], "applied")
    legacy.close()
    page.goto(server["url"] + f"/jobs/{server['job_id']}")
    assert page.get_by_role("button", name="Applied").count() == 0
    page.get_by_role("button", name="Interview").click()
    page.locator("#status-panel").get_by_text("Current: Interview").wait_for()

    conn = sqlite3.connect(server["db_path"])
    assert conn.execute("SELECT status FROM jobs WHERE id=?", (server["job_id"],)).fetchone()[0] == "interview"
    assert conn.execute("SELECT COUNT(*) FROM applications WHERE job_id=?", (server["job_id"],)).fetchone()[0] == 1
    conn.close()

    page.goto(server["url"] + "/companies")
    page.locator("tr", has_text="Inactive Test Co").get_by_role("button", name="Reactivate").click()
    page.wait_for_load_state("networkidle")
    page.locator("tr", has_text="Inactive Test Co").get_by_text("active", exact=True).wait_for()

    page.goto(server["url"] + "/jobs")
    page.evaluate("window.__jobifyLiveFilterMarker = 'preserved'")
    page.locator('[data-filter-label="locations"] summary').click()
    page.get_by_label("Locations").fill("Remote")
    page.wait_for_url(re.compile(r"[?&]location_query=Remote(?:&|$)"))
    page.get_by_role("link", name="Browser Engineer").wait_for()
    assert page.get_by_role("link", name="Office Designer").count() == 0
    assert page.locator("#jobs-total").inner_text() == "1 open jobs"
    assert page.evaluate("document.activeElement.id") == "jobs-location-query"
    assert page.evaluate("window.__jobifyLiveFilterMarker") == "preserved"

    page.get_by_label("Status").select_option("interview")
    page.wait_for_url(re.compile(r"[?&]status=interview(?:&|$)"))

    page.get_by_label("Search").fill("Browser Engineer")
    page.get_by_label("Discovered from").fill("2026-08-01")
    # The matching job is already visible before HTMX's 400 ms debounce, so
    # waiting on that locator does not prove that both filter changes committed.
    # Wait for the history URL written by the completed filter response instead.
    page.wait_for_url(re.compile(
        r"[?&]search=Browser\+Engineer(?:&|$).*"
        r"date_from=2026-08-01(?:&|$)"
    ))
    page.get_by_role("link", name="Browser Engineer").wait_for()
    assert "search=Browser+Engineer" in page.url
    assert "date_from=2026-08-01" in page.url
    assert "location_query=Remote" in page.url

    page.get_by_role("link", name="Browser Engineer").click()
    page.get_by_placeholder("Path to .docx, .txt, or .md resume (max 10 MB)").fill("/missing/resume.txt")
    page.get_by_role("button", name="Tailor Resume").click()
    page.get_by_text("Resume file not found").wait_for()


def test_comma_locations_and_multi_company_facets_use_or_semantics(page):
    page, server = page
    page.goto(server["url"] + "/jobs")

    page.locator('[data-filter-label="locations"] summary').click()
    location_query = page.get_by_label("Locations")
    location_query.fill("London, Dublin")
    page.wait_for_url(re.compile(r"[?&]location_query=London%2C\+Dublin(?:&|$)"))
    page.get_by_role("link", name="London Engineer").wait_for()
    page.get_by_role("link", name="Dublin Engineer").wait_for()
    assert page.get_by_role("link", name="Browser Engineer").count() == 0
    assert page.locator("#jobs-total").inner_text() == "2 open jobs"
    assert page.evaluate("document.activeElement.id") == "jobs-location-query"

    page.locator('[data-filter-label="companies"] summary').click()
    company_query = page.get_by_label("Companies")
    company_query.fill("Browser Test Co, Second Browser Co")
    page.wait_for_url(re.compile(r"company_query=Browser\+Test\+Co%2C\+Second\+Browser\+Co"))
    page.get_by_role("link", name="London Engineer").wait_for()
    page.get_by_role("link", name="Dublin Engineer").wait_for()
    assert page.evaluate("document.activeElement.id") == "jobs-company-query"

    page.get_by_label("Browser Test Co", exact=True).check()
    page.get_by_label("Second Browser Co", exact=True).check()
    page.wait_for_url(re.compile(r"company_id=1.*company_id=3"))
    page.get_by_role("link", name="London Engineer").wait_for()
    page.get_by_role("link", name="Dublin Engineer").wait_for()
    assert page.locator('[data-filter-label="companies"] [data-selected-chips] button').count() == 2

    page.locator('[data-filter-label="companies"] summary').click()
    page.get_by_role("button", name="Remove Browser Test Co").click()
    page.wait_for_url(re.compile(r"/jobs\?company_id=3(?:&|$)"))
    page.get_by_role("link", name="Dublin Engineer").wait_for()
    assert page.get_by_role("link", name="London Engineer").count() == 0
    assert page.locator('[data-filter-label="companies"] [data-selected-chips] button').count() == 1


def test_scrape_and_classification_controls_swap_html_feedback(page):
    page, server = page

    def feedback(route, label):
        route.fulfill(
            status=200,
            content_type="text/html",
            body=f'<div class="feedback" role="status">{label} complete</div>',
        )

    page.route("**/actions/scrape", lambda route: feedback(route, "Scrape"))
    page.route("**/actions/companies/classify-all", lambda route: feedback(route, "Classification"))
    page.goto(server["url"] + "/companies")
    page.get_by_role("button", name="Scrape All").click()
    page.get_by_text("Scrape complete").wait_for()
    page.get_by_role("button", name="Discover unresolved").click()
    page.get_by_text("Classification complete").wait_for()


def test_company_discovery_terminology_gating_and_mobile_width(page):
    page, server = page
    console_errors: list[str] = []
    page.on("console", lambda message: (
        console_errors.append(message.text) if message.type == "error" else None
    ))
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(server["url"] + "/companies")
    page.get_by_role("button", name="Add and discover").wait_for()
    page.get_by_role("button", name="Discover unresolved").wait_for()
    page.get_by_text("Board ID", exact=False).first.wait_for()
    assert page.get_by_text("Classify pending").count() == 0
    assert page.get_by_text("Slug", exact=True).count() == 0
    assert page.locator("tbody").get_by_role("button", name="Scrape jobs").count() == 0
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert console_errors == []


def test_closed_source_filters_detail_and_pipeline_remain_usable(page):
    page, server = page
    console_errors: list[str] = []
    page.on("console", lambda message: (
        console_errors.append(message.text) if message.type == "error" else None
    ))

    page.goto(server["url"] + f"/jobs/{server['job_id']}")
    page.get_by_role("button", name="Interview").click()
    page.locator("#status-panel").get_by_text("Current: Interview").wait_for()

    conn = sqlite3.connect(server["db_path"])
    conn.execute(
        """UPDATE jobs SET source_state='closed_at_source',
                  closed_at_source_at='2026-08-02T12:00:00+00:00'
           WHERE id=?""",
        (server["job_id"],),
    )
    conn.commit()
    conn.close()

    page.goto(server["url"] + "/jobs")
    assert page.get_by_role("link", name="Browser Engineer").count() == 0
    page.get_by_label("Source availability").select_option("closed_at_source")
    page.wait_for_url(re.compile(r"[?&]source_state=closed_at_source(?:&|$)"))
    page.get_by_role("link", name="Browser Engineer").wait_for()
    page.get_by_text("Closed at source", exact=True).wait_for()

    page.get_by_label("Source availability").select_option("all")
    page.wait_for_url(re.compile(r"[?&]source_state=all(?:&|$)"))
    page.get_by_role("link", name="Office Designer").wait_for()

    page.goto(server["url"] + "/")
    page.get_by_role("link", name="Browser Engineer").wait_for()
    page.get_by_text("Closed at source", exact=True).wait_for()

    page.goto(server["url"] + f"/jobs/{server['job_id']}")
    page.get_by_text("portal page may no longer be available").wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert console_errors == []


def test_automation_and_inbox_controls_are_persistent_and_mobile_safe(page):
    page, server = page
    console_errors: list[str] = []
    page.on("console", lambda message: (
        console_errors.append(message.text) if message.type == "error" else None
    ))
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(server["url"] + "/automation")
    page.get_by_role("heading", name="Automation").wait_for()
    page.get_by_role("button", name="Enable automatic scraping").click()
    page.get_by_text("Enabled · revision", exact=False).wait_for()
    page.get_by_text("Next run:", exact=False).wait_for()
    page.get_by_role("button", name="Run now").click()
    page.get_by_text("No eligible targets", exact=False).wait_for()
    assert page.locator("[hx-refresh]").count() == 0
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    page.goto(server["url"] + "/notifications")
    page.get_by_role("heading", name="Inbox").wait_for()
    page.get_by_text("No confirmed new-job notifications yet.").wait_for()
    page.get_by_role("button", name="Mark all read").click()
    page.get_by_text("No confirmed new-job notifications yet.").wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert console_errors == []


def test_application_profile_review_and_explicit_confirmation_are_csp_safe(page):
    page, server = page
    console_errors: list[str] = []
    page.on("console", lambda message: (
        console_errors.append(message.text) if message.type == "error" else None
    ))
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(server["url"] + f"/jobs/{server['job_id']}")
    assert page.get_by_role("button", name="Applied").count() == 0
    page.get_by_role("link", name="Applied · confirm below").wait_for()
    page.get_by_role("button", name="Confirm application submitted").wait_for()
    page.get_by_text("No application-profile or document version", exact=False).wait_for()
    page.goto(server["url"] + "/application-profile")
    page.get_by_role("heading", name="Application Profile").wait_for()
    page.get_by_label("First name").fill("Ada")
    page.get_by_label("Last name").fill("Lovelace")
    page.get_by_label("Email").fill("ada@example.test")
    page.get_by_label("Other named HTTPS links", exact=False).fill(
        "Writing | https://ada.example.test/writing"
    )
    page.get_by_label("Currency").fill("INR")
    page.locator('select[name="compensation.period"]').select_option("annual")
    page.get_by_role("button", name="Review changes").click()
    page.wait_for_timeout(500)
    assert "Validation passed" in page.locator("#profile-feedback").inner_text()
    create = page.get_by_role("button", name="Create approved revision")
    assert create.is_disabled()
    page.get_by_label(
        "I reviewed this revision and approve these saved facts and sensitive declarations."
    ).check()
    create.click()
    page.get_by_text("Revision 1 active").wait_for()
    assert "Writing | https://ada.example.test/writing" in page.get_by_label(
        "Other named HTTPS links", exact=False
    ).input_value()
    assert page.locator('select[name="compensation.period"]').input_value() == "annual"
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    page.goto(server["url"] + f"/jobs/{server['job_id']}")
    page.get_by_text("Profile revision 1 is ready").wait_for()
    confirm = page.get_by_label(
        "I personally submitted this employer form and want Jobify to mark this job applied."
    )
    confirm.check()
    page.get_by_role("button", name="Confirm application submitted").click()
    page.get_by_text("Submission confirmed", exact=False).wait_for()
    conn = sqlite3.connect(server["db_path"])
    assert conn.execute(
        "SELECT COUNT(*) FROM application_submissions WHERE job_id=?",
        (server["job_id"],),
    ).fetchone()[0] == 1
    conn.close()
    assert console_errors == []
