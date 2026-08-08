"""Browser-level checks for the real HTMX/form request formats."""

from __future__ import annotations

import io
import json
import re
import sqlite3
import uuid

import pytest

from autofill.documents import create_document, import_document_version
from core.db import get_connection, update_job_status


playwright = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.browser


def _resume_docx_bytes(lines: list[str]) -> bytes:
    import docx

    document = docx.Document()
    for line in lines:
        document.add_paragraph(line)
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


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


def test_application_profile_review_and_single_confirmation_are_csp_safe(page):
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
    page.get_by_role("button", name="Review changes").first.click()
    page.wait_for_timeout(500)
    assert "ready to review" in page.locator("#profile-feedback").inner_text()
    assert page.evaluate("document.activeElement.id") == "profile-review"
    create = page.get_by_role("button", name="Approve & save profile")
    assert create.is_enabled()
    assert page.locator("#profile-review-approved").count() == 0
    assert sqlite3.connect(server["db_path"]).execute(
        "SELECT COUNT(*) FROM application_profile_revisions"
    ).fetchone()[0] == 0
    create.click()
    page.get_by_text("Revision 1 active").wait_for()
    assert "Writing | https://ada.example.test/writing" in page.get_by_label(
        "Other named HTTPS links", exact=False
    ).input_value()
    assert page.locator('select[name="compensation.period"]').input_value() == "annual"
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    page.goto(server["url"] + f"/jobs/{server['job_id']}")
    page.get_by_text("Profile revision 1 is ready").wait_for()
    page.get_by_label("Application country").select_option("IN")
    page.get_by_role("button", name="Save job-specific selection").click()
    page.get_by_text("Job-specific selection saved.").wait_for()
    conn = sqlite3.connect(server["db_path"])
    assert conn.execute(
        "SELECT application_country FROM job_application_selections WHERE job_id=?",
        (server["job_id"],),
    ).fetchone() == ("IN",)
    conn.close()
    page.get_by_label("Application country").select_option("US")
    page.get_by_text(
        "Selection changed — save to use these choices."
    ).wait_for()
    conn = sqlite3.connect(server["db_path"])
    assert conn.execute(
        "SELECT application_country FROM job_application_selections WHERE job_id=?",
        (server["job_id"],),
    ).fetchone() == ("IN",)
    conn.close()
    page.get_by_label("Application country").select_option("IN")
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


def test_country_aware_profile_preserves_legacy_answers_until_explicit_removal(page):
    page, server = page
    from autofill.profile import create_profile_revision

    conn = get_connection(server["db_path"])
    create_profile_revision(
        conn,
        expected_state_revision=0,
        facts={
            "contact": {
                "phone": "+919876543210",
                "phone_country": "IN",
                "country": "IN",
            },
            "eligibility": {
                "countries": [{
                    "country": "IN",
                    "work_authorized": True,
                    "sponsorship_required": False,
                }],
                "work_authorized": False,
                "sponsorship_required": True,
                "relocation": True,
            },
        },
    )
    conn.close()

    page.goto(server["url"] + "/application-profile")
    assert page.get_by_label("Phone number (international format)").input_value() == (
        "+919876543210"
    )
    assert page.get_by_label("Phone country/region").input_value() == "IN"
    assert page.get_by_label("Country/region of residence").input_value() == "IN"
    warning = page.locator("#legacy-eligibility-warning")
    assert warning.is_visible()
    assert "unsafe for autofill" in warning.inner_text()
    assert "country unknown" in warning.inner_text()

    rows = page.locator(
        '[data-repeat-list="eligibility_countries"] > [data-repeat-item]'
    )
    assert rows.count() == 1
    assert rows.first.locator('[data-field="country"]').input_value() == "IN"
    assert rows.first.locator('[data-field="work_authorized"]').input_value() == "true"
    assert rows.first.locator('[data-field="sponsorship_required"]').input_value() == "false"

    page.get_by_role("button", name="Add country eligibility").click()
    assert rows.count() == 2
    assert page.evaluate("document.activeElement.dataset.field") == "country"
    rows.last.locator('[data-field="country"]').select_option("GB")
    rows.last.locator('[data-field="work_authorized"]').select_option("false")
    rows.last.locator('[data-field="sponsorship_required"]').select_option("true")
    assert rows.last.locator('[data-field="country"]').get_attribute(
        "aria-label"
    ) == "Application country or region for eligibility row 2"
    page.get_by_role("button", name="Add country eligibility").click()
    assert rows.count() == 3
    assert rows.last.locator('[data-field="country"]').get_attribute(
        "aria-label"
    ) == "Application country or region for eligibility row 3"
    rows.last.get_by_role("button", name="Remove country eligibility").click()
    assert rows.count() == 2
    assert page.evaluate("document.activeElement.dataset.field") == "country"
    assert page.evaluate("document.activeElement.getAttribute('aria-label')") == (
        "Application country or region for eligibility row 2"
    )
    page.get_by_role("button", name="Review changes").first.click()
    page.get_by_role("heading", name="Save these profile changes?").wait_for()
    preview = json.loads(page.locator("#profile-review-json").text_content())
    eligibility = preview["facts"]["eligibility"]
    assert eligibility["work_authorized"] is False
    assert eligibility["sponsorship_required"] is True
    assert sorted(eligibility["countries"], key=lambda item: item["country"]) == [
        {
            "country": "GB",
            "sponsorship_required": True,
            "work_authorized": False,
        },
        {
            "country": "IN",
            "sponsorship_required": False,
            "work_authorized": True,
        },
    ]

    page.get_by_role("button", name="Back to editing").click()
    page.get_by_label(
        "Remove the older country-less work-authorization answer from the next saved revision"
    ).check()
    page.get_by_label(
        "Remove the older country-less sponsorship answer from the next saved revision"
    ).check()
    page.get_by_role("button", name="Review changes").first.click()
    page.get_by_role("heading", name="Save these profile changes?").wait_for()
    preview = json.loads(page.locator("#profile-review-json").text_content())
    eligibility = preview["facts"]["eligibility"]
    assert "work_authorized" not in eligibility
    assert "sponsorship_required" not in eligibility
    assert len(eligibility["countries"]) == 2


def test_resume_fill_only_adds_empty_phone_not_country_or_eligibility(page):
    page, server = page
    conn = get_connection(server["db_path"])
    document = create_document(conn, kind="resume", label="Country-safe résumé")
    import_document_version(
        conn,
        storage_dir=server["documents_dir"],
        document_id=document["id"],
        filename="resume.docx",
        content=_resume_docx_bytes(["Phone: +919876543210"]),
    )
    conn.close()

    page.goto(server["url"] + "/application-profile")
    page.evaluate("""() => {
        const originalFetch = window.JobifyDashboard.fetch;
        window.JobifyDashboard.fetch = async (url, options) => {
            if (!url.endsWith("/profile-suggestions")) {
                return originalFetch(url, options);
            }
            return new Response(JSON.stringify({
                status: "ready",
                reason_code: null,
                suggestions: [
                    {suggestion_id: "1".repeat(64), field_path: "contact.phone", value: "+919876543210"},
                    {suggestion_id: "2".repeat(64), field_path: "contact.phone_country", value: "IN"},
                    {suggestion_id: "3".repeat(64), field_path: "contact.country", value: "IN"},
                    {suggestion_id: "4".repeat(64), field_path: "eligibility.countries", value: [{
                        country: "IN", work_authorized: true, sponsorship_required: false
                    }]}
                ],
                warnings: []
            }), {status: 200, headers: {"Content-Type": "application/json"}});
        };
    }""")

    page.get_by_role(
        "button", name="Fill empty profile fields from Country-safe résumé version 1"
    ).click()
    page.locator("#profile-feedback").get_by_text(
        "1 profile area was filled", exact=False
    ).wait_for()
    assert page.get_by_label("Phone number (international format)").input_value() == (
        "+919876543210"
    )
    assert page.get_by_label("Phone country/region").input_value() == ""
    assert page.get_by_label("Country/region of residence").input_value() == ""
    assert page.locator(
        '[data-repeat-list="eligibility_countries"] > [data-repeat-item]'
    ).count() == 0
    assert page.locator("#legacy-eligibility-warning").count() == 0
    assert page.locator(".resume-source-badge").count() == 1

    page.get_by_role("button", name="Undo this résumé fill").click()
    assert page.get_by_label("Phone number (international format)").input_value() == ""
    assert page.get_by_label("Phone country/region").input_value() == ""
    assert page.get_by_label("Country/region of residence").input_value() == ""


def test_null_legacy_eligibility_never_becomes_false_during_an_unrelated_edit(page):
    page, server = page
    from autofill.profile import create_profile_revision

    conn = get_connection(server["db_path"])
    create_profile_revision(
        conn,
        expected_state_revision=0,
        facts={
            "eligibility": {
                "work_authorized": None,
                "sponsorship_required": None,
            },
        },
    )
    conn.close()

    page.goto(server["url"] + "/application-profile")
    assert page.locator("#legacy-eligibility-warning").count() == 0
    page.get_by_label("First name").fill("Ada")
    page.get_by_role("button", name="Review changes").first.click()
    page.get_by_role("heading", name="Save these profile changes?").wait_for()
    preview = json.loads(page.locator("#profile-review-json").text_content())
    eligibility = preview["facts"].get("eligibility", {})
    assert eligibility.get("work_authorized") is not False
    assert eligibility.get("sponsorship_required") is not False


def test_country_eligibility_validation_error_is_visible_and_focused(page):
    page, server = page
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(server["url"] + "/application-profile")
    page.get_by_role("button", name="Add country eligibility").click()
    row = page.locator(
        '[data-repeat-list="eligibility_countries"] > [data-repeat-item]'
    ).last
    row.locator('[data-field="country"]').select_option("IN")
    page.get_by_role("button", name="Review changes").last.click()
    feedback = page.locator("#profile-feedback")
    feedback.get_by_text(
        "must include work_authorized or sponsorship_required", exact=False
    ).wait_for()
    assert page.evaluate("document.activeElement.id") == "profile-feedback"
    assert feedback.evaluate(
        "element => element.getBoundingClientRect().top >= 0 && "
        "element.getBoundingClientRect().bottom <= window.innerHeight"
    )


def test_profile_resume_import_autofills_unsaved_draft_and_supports_targeted_undo(page):
    page, server = page
    console_errors: list[str] = []
    page.on("console", lambda message: (
        console_errors.append(message.text) if message.type == "error" else None
    ))
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(server["url"] + "/application-profile")
    page.evaluate("""() => {
        const help = document.createElement("span");
        help.id = "existing-skills-help";
        help.textContent = "Existing skills help";
        help.className = "sr-only";
        document.body.appendChild(help);
        const skills = document.querySelector('[name="skills"]');
        skills.setAttribute("aria-describedby", help.id);
        skills.setAttribute("title", "Existing skills title");
    }""")

    assert page.locator("#document-import-form").evaluate(
        "form => Boolean(form.compareDocumentPosition(document.getElementById('application-profile-form')) & Node.DOCUMENT_POSITION_FOLLOWING)"
    )

    page.get_by_label("First name").fill("Ada")
    page.get_by_label("Email").fill("typed@example.test")
    page.get_by_role("button", name="Add employment").click()
    employment = page.locator(
        '[data-repeat-list="employment"] > [data-repeat-item]'
    ).last
    employment.locator('[data-field="employer"]').fill("Analytical Engines")
    end_date = employment.locator('[data-field="end_date"]')
    end_date.fill("2025-01")
    current = employment.locator('[data-field="current"]')
    current.check()
    assert end_date.is_disabled()
    assert end_date.input_value() == ""
    current.uncheck()
    assert end_date.is_enabled()
    end_date.fill("2025-01")
    current.check()

    assert page.locator("#profile-dirty-indicator").inner_text() == "Unsaved profile changes"
    guard = page.evaluate("""() => {
        const event = new Event("beforeunload", {cancelable: true});
        window.dispatchEvent(event);
        return event.defaultPrevented;
    }""")
    assert guard is True

    page.get_by_role("button", name="Review changes").first.click()
    page.get_by_text("Save these profile changes?").wait_for()
    preview_before = page.locator("#profile-review-json").text_content()
    assert preview_before is not None
    preview = json.loads(preview_before)
    assert preview["facts"]["employment"][0]["current"] is True
    assert "end_date" not in preview["facts"]["employment"][0]
    assert page.locator("#profile-dirty-indicator").inner_text() == (
        "Review ready — choose Approve & save profile"
    )
    save = page.get_by_role("button", name="Approve & save profile")
    assert save.is_enabled()
    review_summary = page.locator("#profile-review-summary").inner_text()
    assert "Work history will be added." in review_summary
    assert "facts." not in review_summary

    page.evaluate("window.__jobifyDraftMarker = 'preserved'")
    document_form = page.locator("#document-import-form")
    document_form.locator('input[name="label"]').fill("General resume")
    document_form.locator('input[name="file"]').set_input_files({
        "name": "resume.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes([
                "Email: parsed@example.test",
                "SKILLS",
                "Python, SQL",
            "WORK EXPERIENCE",
            "Second Engines | Engineer | Pune | 2023-01 | 2024-12",
        ]),
    })
    page.evaluate("""() => {
        const originalFetch = window.JobifyDashboard.fetch;
        window.__resumeUploadStarted = false;
        window.JobifyDashboard.fetch = async (url, options) => {
            if (url.startsWith("/api/application-documents/") &&
                url.endsWith("/versions") && !window.__resumeUploadStarted) {
                window.__resumeUploadStarted = true;
                await new Promise(resolve => { window.__releaseResumeUpload = resolve; });
            }
            return originalFetch(url, options);
        };
    }""")
    document_form.get_by_role("button", name="Import immutable version").click()
    for _ in range(100):
        if page.evaluate("window.__resumeUploadStarted === true"):
            break
        page.wait_for_timeout(50)
    else:
        pytest.fail("Résumé upload did not start")
    assert page.locator("#profile-review").evaluate(
        "element => element.classList.contains('hidden')"
    )
    assert page.locator("#profile-confirm-save").is_disabled()
    page.evaluate("window.__releaseResumeUpload()")
    page.locator("#resume-autofill-summary").wait_for(state="visible")
    page.get_by_text("safe empty profile fields were added", exact=False).wait_for()

    assert page.evaluate("window.__jobifyDraftMarker") == "preserved"
    assert page.get_by_label("First name").input_value() == "Ada"
    assert page.locator("#profile-review").evaluate(
        "element => element.classList.contains('hidden')"
    )
    assert page.locator("#profile-confirm-save").is_disabled()
    assert "General resume" in page.locator("#application-document-list").inner_text()
    assert "General resume" in page.locator(
        'select[name="document_defaults.resume"]'
    ).inner_text()
    assert page.locator('input[name="contact.email"]').input_value() == (
        "typed@example.test"
    )
    assert page.get_by_label("Skills (one per line)").input_value() == "Python\nSQL"
    assert page.locator(
        '[data-repeat-list="employment"] > [data-repeat-item]'
    ).count() == 2
    assert page.locator("#profile-review").evaluate(
        "element => element.classList.contains('hidden')"
    )
    assert page.locator("#profile-dirty-indicator").inner_text() == (
        "Unsaved profile changes"
    )
    assert page.locator(".resume-derived-draft").count() == 2
    assert page.locator(".resume-source-badge").count() == 2
    assert page.locator(".resume-source-badge").all_text_contents() == [
        "From résumé", "From résumé"
    ]
    skills_field = page.get_by_label("Skills (one per line)")
    assert skills_field.get_attribute("aria-describedby") == (
        "existing-skills-help resume-autofill-field-description"
    )
    assert skills_field.get_attribute("title") == "Unsaved draft value from General resume · v1"
    assert page.locator("#resume-suggestions").count() == 0

    page.get_by_role("button", name="Undo this résumé fill").click()
    page.get_by_text("3 unchanged résumé additions were removed", exact=False).wait_for()
    assert page.evaluate("document.activeElement.id") == "profile-feedback"
    assert page.get_by_label("Skills (one per line)").input_value() == ""
    assert skills_field.get_attribute("aria-describedby") == "existing-skills-help"
    assert skills_field.get_attribute("title") == "Existing skills title"
    assert skills_field.get_attribute("data-resume-autofill-batch") is None
    assert page.locator(
        '[data-repeat-list="employment"] > [data-repeat-item]'
    ).count() == 1
    assert page.locator('input[name="contact.email"]').input_value() == (
        "typed@example.test"
    )
    assert page.get_by_label("First name").input_value() == "Ada"

    page.get_by_role("button", name="Fill empty profile fields").click()
    page.locator("#profile-feedback").get_by_text(
        "2 profile areas were filled", exact=False
    ).wait_for()
    assert page.get_by_label("Skills (one per line)").input_value() == "Python\nSQL"
    assert page.locator(
        '[data-repeat-list="employment"] > [data-repeat-item]'
    ).count() == 2
    page.get_by_label("Skills (one per line)").fill("Python\nRust")
    assert skills_field.get_attribute("aria-describedby") == "existing-skills-help"
    assert skills_field.get_attribute("title") == "Existing skills title"
    assert skills_field.get_attribute("data-resume-autofill-batch") is None
    page.get_by_role("button", name="Undo this résumé fill").click()
    page.get_by_text("manually edited value was preserved", exact=False).wait_for()
    assert page.get_by_label("Skills (one per line)").input_value() == "Python\nRust"
    assert page.locator(
        '[data-repeat-list="employment"] > [data-repeat-item]'
    ).count() == 1
    conn = sqlite3.connect(server["db_path"])
    assert conn.execute(
        "SELECT COUNT(*) FROM application_profile_revisions"
    ).fetchone()[0] == 0
    conn.close()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert console_errors == []


def test_resume_fill_has_one_friendly_review_and_one_final_save(page):
    page, server = page
    revision_posts: list[str] = []
    page.on("request", lambda request: (
        revision_posts.append(request.url)
        if request.method == "POST" and
        request.url == server["url"] + "/api/application-profile/revisions"
        else None
    ))
    page.goto(server["url"] + "/application-profile")
    document_form = page.locator("#document-import-form")
    document_form.locator('input[name="label"]').fill("Save-flow résumé")
    document_form.locator('input[name="file"]').set_input_files({
        "name": "resume.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes([
            "Ada Lovelace",
            "Email: ada@example.test",
            "SKILLS",
            "Python, SQL",
        ]),
    })
    document_form.get_by_role("button", name="Import immutable version").click()
    page.get_by_role("heading", name="Résumé filled this draft").wait_for()
    assert page.get_by_label("Skills (one per line)").input_value() == "Python\nSQL"
    assert page.locator(".resume-source-badge").count() >= 1

    page.get_by_role("button", name="Review changes").first.click()
    page.get_by_role("heading", name="Save these profile changes?").wait_for()
    assert "Skills will be added." in page.locator("#profile-review-summary").inner_text()
    page.get_by_role("button", name="Approve & save profile").click()
    page.get_by_text("Revision 1 active").wait_for()

    assert len(revision_posts) == 1
    assert page.get_by_label("Skills (one per line)").input_value() == "Python\nSQL"
    assert page.locator(".resume-source-badge").count() == 0
    assert page.locator("#resume-autofill-summary").evaluate(
        "element => element.classList.contains('hidden')"
    )
    assert sqlite3.connect(server["db_path"]).execute(
        "SELECT COUNT(*) FROM application_profile_revisions"
    ).fetchone()[0] == 1


def test_profile_reset_restores_repeat_entries_and_month_controls(page):
    page, server = page
    from autofill.profile import create_profile_revision

    employment_id = str(uuid.uuid4())
    education_id = str(uuid.uuid4())
    certification_id = str(uuid.uuid4())
    conn = get_connection(server["db_path"])
    create_profile_revision(
        conn,
        expected_state_revision=0,
        facts={
            "employment": [{
                "id": employment_id,
                "employer": "Original Employer",
                "title": "Engineer",
                "start_date": "2020-01-15",
                "end_date": "2024-02-28",
                "current": False,
            }],
            "education": [{
                "id": education_id,
                "institution": "Original University",
                "start_date": "2016-07-01",
                "end_date": "2020-05-31",
            }],
            "certifications": [{
                "id": certification_id,
                "name": "Original Certificate",
                "issued_date": "2024-03-12",
                "expires_date": "2027-03-12",
            }],
        },
    )
    conn.close()

    page.goto(server["url"] + "/application-profile")
    employment_list = page.locator('[data-repeat-list="employment"]')
    education_list = page.locator('[data-repeat-list="education"]')
    certification_list = page.locator('[data-repeat-list="certifications"]')
    original_employment = employment_list.locator("[data-repeat-item]")
    assert original_employment.locator('[data-field="start_date"]').get_attribute("type") == "month"
    assert original_employment.locator('[data-field="start_date"]').get_attribute("placeholder") == "YYYY-MM"
    assert original_employment.locator('[data-field="start_date"]').input_value() == "2020-01"
    assert original_employment.locator('[data-field="end_date"]').input_value() == "2024-02"
    assert education_list.locator('[data-field="start_date"]').input_value() == "2016-07"
    assert certification_list.locator('[data-field="issued_date"]').input_value() == "2024-03"

    original_employment.get_by_role("button", name="Remove employment").click()
    page.get_by_role("button", name="Add employment").click()
    page.get_by_role("button", name="Add employment").click()
    employment_list.locator("[data-repeat-item]").first.locator(
        '[data-field="employer"]'
    ).fill("Unsaved Employer")
    education_list.get_by_role("button", name="Remove education").click()
    page.get_by_role("button", name="Add education").click()
    certification_list.get_by_role("button", name="Remove certification").click()
    page.get_by_role("button", name="Add certification").click()
    page.get_by_role("button", name="Add exact answer").click()
    assert page.locator("#profile-dirty-indicator").inner_text() == "Unsaved profile changes"

    page.get_by_role("button", name="Reset", exact=True).click()
    page.get_by_text("Unsaved profile changes were reset", exact=False).wait_for()
    assert employment_list.locator("[data-repeat-item]").count() == 1
    assert education_list.locator("[data-repeat-item]").count() == 1
    assert certification_list.locator("[data-repeat-item]").count() == 1
    assert page.locator('[data-repeat-list="screening_answers"] [data-repeat-item]').count() == 0
    assert employment_list.locator('[data-field="employer"]').input_value() == "Original Employer"
    assert education_list.locator('[data-field="institution"]').input_value() == "Original University"
    assert certification_list.locator('[data-field="name"]').input_value() == "Original Certificate"
    assert page.locator("#profile-dirty-indicator").inner_text() == "No unsaved changes"

    stored = sqlite3.connect(server["db_path"]).execute(
        "SELECT facts_json FROM application_profile_revisions"
    ).fetchone()[0]
    assert '"start_date":"2020-01-15"' in stored
    assert '"end_date":"2024-02-28"' in stored


def test_profile_validation_never_reopens_a_stale_review(page):
    page, server = page
    page.goto(server["url"] + "/application-profile")
    page.get_by_label("First name").fill("Ada")
    page.evaluate("""() => {
        const originalFetch = window.JobifyDashboard.fetch;
        window.__validationStarted = false;
        window.__validationDelayed = false;
        window.JobifyDashboard.fetch = async (url, options) => {
            if (url === "/api/application-profile/revisions/validate" &&
                !window.__validationDelayed) {
                window.__validationDelayed = true;
                window.__validationStarted = true;
                await new Promise(resolve => { window.__releaseValidation = resolve; });
            }
            return originalFetch(url, options);
        };
    }""")

    page.get_by_role("button", name="Review changes").first.click()
    page.wait_for_function("window.__validationStarted === true")
    page.get_by_label("Last name").fill("Changed")
    page.evaluate("window.__releaseValidation()")
    page.get_by_text("changed while validation was running", exact=False).wait_for()

    assert page.locator("#profile-review").evaluate(
        "element => element.classList.contains('hidden')"
    )
    assert page.locator("#profile-dirty-indicator").inner_text() == (
        "Unsaved profile changes"
    )

    page.get_by_role("button", name="Review changes").first.click()
    page.get_by_text("Save these profile changes?").wait_for()
    preferred_name = page.get_by_label("Preferred name")
    preferred_name.fill("Grace")
    assert page.evaluate("document.activeElement.name") == "identity.preferred_name"
    assert page.locator("#profile-review").evaluate(
        "element => element.classList.contains('hidden')"
    )


def test_profile_save_failure_keeps_the_validated_review_actionable(page):
    page, server = page
    page.goto(server["url"] + "/application-profile")
    page.get_by_label("First name").fill("Ada")
    page.get_by_role("button", name="Add employment").click()
    employment = page.locator('[data-repeat-list="employment"] [data-repeat-item]')
    employment.locator('[data-field="employer"]').fill("Example")
    employment.locator('[data-field="current"]').check()
    end_date = employment.locator('[data-field="end_date"]')
    assert end_date.is_disabled()
    page.get_by_role("button", name="Review changes").first.click()
    page.get_by_text("Save these profile changes?").wait_for()
    save = page.get_by_role("button", name="Approve & save profile")
    assert save.is_enabled()

    page.evaluate("""() => {
        const originalFetch = window.JobifyDashboard.fetch;
        window.__profileSaveCalls = 0;
        window.JobifyDashboard.fetch = async (url, options) => {
            if (url !== "/api/application-profile/revisions") {
                return originalFetch(url, options);
            }
            window.__profileSaveCalls += 1;
            if (window.__profileSaveCalls === 1) {
                window.__profileSaveStarted = true;
                await new Promise(resolve => { window.__releaseProfileSave = resolve; });
            }
            return new Response(JSON.stringify({
                detail: "Profile changed elsewhere; review and retry."
            }), {status: 409, headers: {"Content-Type": "application/json"}});
        };
    }""")
    save.click()
    page.wait_for_function("window.__profileSaveStarted === true")
    workspace = page.locator("#application-profile-workspace")
    assert workspace.evaluate("element => element.inert")
    assert workspace.get_attribute("aria-busy") == "true"
    assert save.is_disabled()
    assert page.evaluate("document.activeElement.id") == "profile-feedback"
    assert "Saving the approved profile" in page.locator("#profile-feedback").inner_text()
    page.evaluate("""() => {
        document.getElementById("profile-cancel-review").click();
        document.getElementById("profile-confirm-save").click();
        document.querySelector('[name="identity.first_name"]').focus();
    }""")
    assert page.evaluate("window.__profileSaveCalls") == 1
    assert page.evaluate("document.activeElement.id") == "profile-feedback"
    assert not page.locator("#profile-review").evaluate(
        "element => element.classList.contains('hidden')"
    )
    assert sqlite3.connect(server["db_path"]).execute(
        "SELECT COUNT(*) FROM application_profile_revisions"
    ).fetchone()[0] == 0

    page.evaluate("window.__releaseProfileSave()")
    page.get_by_text("Profile changed elsewhere", exact=False).wait_for()

    assert not workspace.evaluate("element => element.inert")
    assert workspace.get_attribute("aria-busy") is None
    assert save.is_enabled()
    assert end_date.is_disabled()
    assert page.evaluate("document.activeElement.id") == "profile-review"
    assert page.locator("#profile-review").evaluate(
        "element => { const box = element.getBoundingClientRect(); "
        "return box.bottom > 0 && box.top < window.innerHeight; }"
    )
    assert not page.locator("#profile-review").evaluate(
        "element => element.classList.contains('hidden')"
    )
    assert sqlite3.connect(server["db_path"]).execute(
        "SELECT COUNT(*) FROM application_profile_revisions"
    ).fetchone()[0] == 0
    save.click()
    page.wait_for_function("window.__profileSaveCalls === 2")
    page.get_by_text("Profile changed elsewhere", exact=False).wait_for()
    assert save.is_enabled()


def test_profile_review_uses_friendly_update_and_removal_labels_and_back_preserves_draft(page):
    page, server = page
    from autofill.profile import create_profile_revision

    conn = get_connection(server["db_path"])
    create_profile_revision(
        conn,
        expected_state_revision=0,
        facts={"contact": {"phone": "+919876543210"}, "skills": ["Python"]},
        sensitive_facts={"answers": [{
            "question": "Voluntary declaration",
            "answer_type": "single_select",
            "value": "Prefer not to say",
            "category": "demographic",
        }]},
    )
    conn.close()

    page.goto(server["url"] + "/application-profile")
    page.get_by_label("Phone number (international format)").fill("+919999999999")
    page.get_by_label("Skills (one per line)").fill("")
    page.get_by_role("button", name="Remove sensitive declaration").click()
    page.get_by_role("button", name="Review changes").first.click()
    page.get_by_text("Save these profile changes?").wait_for()

    summary = page.locator("#profile-review-summary").inner_text()
    assert "Phone number will be updated." in summary
    assert "Skills will be removed." in summary
    assert "Sensitive declarations will be removed." in summary
    assert "facts." not in summary
    assert page.evaluate("document.activeElement.id") == "profile-review"

    page.get_by_role("button", name="Back to editing").click()
    assert page.get_by_label(
        "Phone number (international format)"
    ).input_value() == "+919999999999"
    assert page.get_by_label("Skills (one per line)").input_value() == ""
    assert page.locator("#profile-confirm-save").is_disabled()
    assert page.locator("#profile-review").evaluate(
        "element => element.classList.contains('hidden')"
    )
    assert sqlite3.connect(server["db_path"]).execute(
        "SELECT COUNT(*) FROM application_profile_revisions"
    ).fetchone()[0] == 1


def test_resume_import_supersedes_in_flight_profile_validation(page):
    page, server = page
    page.goto(server["url"] + "/application-profile")
    page.get_by_label("First name").fill("Ada")
    page.evaluate("""() => {
        const originalFetch = window.JobifyDashboard.fetch;
        window.__validationStarted = false;
        window.__uploadStarted = false;
        window.JobifyDashboard.fetch = async (url, options) => {
            if (url === "/api/application-profile/revisions/validate") {
                window.__validationStarted = true;
                await new Promise(resolve => { window.__releaseValidation = resolve; });
            }
            if (url.startsWith("/api/application-documents/") &&
                url.endsWith("/versions") && !window.__uploadStarted) {
                window.__uploadStarted = true;
                await new Promise(resolve => { window.__releaseUpload = resolve; });
            }
            return originalFetch(url, options);
        };
    }""")
    page.get_by_role("button", name="Review changes").first.click()
    for _ in range(100):
        if page.evaluate("window.__validationStarted === true"):
            break
        page.wait_for_timeout(50)
    else:
        pytest.fail("Profile validation did not start")

    document_form = page.locator("#document-import-form")
    document_form.locator('input[name="label"]').fill("Validation race resume")
    document_form.locator('input[name="file"]').set_input_files({
        "name": "resume.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes(["SKILLS", "Python"]),
    })
    document_form.get_by_role("button", name="Import immutable version").click()
    for _ in range(100):
        if page.evaluate("window.__uploadStarted === true"):
            break
        page.wait_for_timeout(50)
    else:
        pytest.fail("Résumé upload did not start")

    page.evaluate("window.__releaseValidation()")
    page.get_by_text("superseded this validation", exact=False).wait_for()
    assert page.locator("#profile-review").evaluate(
        "element => element.classList.contains('hidden')"
    )
    assert page.locator("#profile-confirm-save").is_disabled()

    page.evaluate("window.__releaseUpload()")
    page.locator("#resume-autofill-summary").wait_for(state="visible")
    assert page.get_by_label("Skills (one per line)").input_value() == "Python"
    assert sqlite3.connect(server["db_path"]).execute(
        "SELECT COUNT(*) FROM application_profile_revisions"
    ).fetchone()[0] == 0


def test_profile_save_fences_an_already_running_resume_extraction(page):
    page, server = page
    conn = get_connection(server["db_path"])
    document = create_document(conn, kind="resume", label="Delayed résumé")
    import_document_version(
        conn,
        storage_dir=server["documents_dir"],
        document_id=document["id"],
        filename="resume.docx",
        content=_resume_docx_bytes(["SKILLS", "Must not arrive late"]),
    )
    conn.close()

    page.goto(server["url"] + "/application-profile")
    page.get_by_label("First name").fill("Ada")
    page.evaluate("""() => {
        const originalFetch = window.JobifyDashboard.fetch;
        window.JobifyDashboard.fetch = async (url, options) => {
            if (url.endsWith("/profile-suggestions")) {
                window.__lateExtractionStarted = true;
                await new Promise(resolve => { window.__releaseLateExtraction = resolve; });
            }
            if (url === "/api/application-profile/revisions") {
                window.__lateSaveStarted = true;
                await new Promise(resolve => { window.__releaseLateSave = resolve; });
            }
            return originalFetch(url, options);
        };
    }""")
    refill = page.get_by_role("button", name="Fill empty profile fields")
    refill.click()
    page.wait_for_function("window.__lateExtractionStarted === true")

    page.get_by_role("button", name="Review changes").first.click()
    page.get_by_role("heading", name="Save these profile changes?").wait_for()
    page.get_by_role("button", name="Approve & save profile").click()
    page.wait_for_function("window.__lateSaveStarted === true")
    assert page.locator("#application-profile-workspace").evaluate(
        "element => element.inert"
    )

    page.evaluate("window.__releaseLateExtraction()")
    page.wait_for_function(
        "() => !document.querySelector('[data-resume-autofill]').disabled"
    )
    assert page.get_by_label("Skills (one per line)").input_value() == ""
    assert page.locator(".resume-source-badge").count() == 0
    assert "Saving the approved profile" in page.locator("#profile-feedback").inner_text()
    assert sqlite3.connect(server["db_path"]).execute(
        "SELECT COUNT(*) FROM application_profile_revisions"
    ).fetchone()[0] == 0

    page.evaluate("window.__releaseLateSave()")
    page.get_by_text("Revision 1 active").wait_for()
    assert page.get_by_label("First name").input_value() == "Ada"
    assert page.get_by_label("Skills (one per line)").input_value() == ""
    stored = sqlite3.connect(server["db_path"]).execute(
        "SELECT facts_json FROM application_profile_revisions"
    ).fetchone()[0]
    assert "Must not arrive late" not in stored


def test_stale_validation_cannot_hide_newer_review_or_survive_cancel(page):
    page, server = page
    page.goto(server["url"] + "/application-profile")
    page.get_by_label("First name").fill("Ada")
    page.evaluate("""() => {
        const originalFetch = window.JobifyDashboard.fetch;
        window.__validationCalls = 0;
        window.JobifyDashboard.fetch = async (url, options) => {
            if (url !== "/api/application-profile/revisions/validate") {
                return originalFetch(url, options);
            }
            const call = ++window.__validationCalls;
            if (call === 1) {
                await new Promise(resolve => { window.__releaseOldValidation = resolve; });
            }
            if (call === 3) {
                await new Promise(resolve => { window.__releaseCancelledValidation = resolve; });
            }
            const response = await originalFetch(url, options);
            if (call === 1) { window.__oldValidationFinished = true; }
            return response;
        };
    }""")

    review_button = page.get_by_role("button", name="Review changes").first
    review_button.click()
    for _ in range(100):
        if page.evaluate("window.__validationCalls === 1"):
            break
        page.wait_for_timeout(50)
    else:
        pytest.fail("First profile validation did not start")
    page.get_by_label("Last name").fill("Current")
    review_button.click()
    page.get_by_text("Save these profile changes?").wait_for()

    page.evaluate("window.__releaseOldValidation()")
    page.wait_for_function("window.__oldValidationFinished === true")
    assert "ready to review" in page.locator("#profile-feedback").inner_text()
    assert not page.locator("#profile-review").evaluate(
        "element => element.classList.contains('hidden')"
    )

    review_button.click()
    for _ in range(100):
        if page.evaluate("window.__validationCalls === 3"):
            break
        page.wait_for_timeout(50)
    else:
        pytest.fail("Third profile validation did not start")
    page.get_by_role("button", name="Back to editing").click()
    page.evaluate("window.__releaseCancelledValidation()")
    page.get_by_text("superseded this validation", exact=False).wait_for()
    assert page.locator("#profile-review").evaluate(
        "element => element.classList.contains('hidden')"
    )


def test_dirty_draft_confirmation_precedes_activation_and_pairing_revoke(page):
    page, server = page
    from autofill.profile import create_profile_revision

    conn = get_connection(server["db_path"])
    first = create_profile_revision(
        conn,
        expected_state_revision=0,
        facts={"identity": {"first_name": "First"}},
    )
    second = create_profile_revision(
        conn,
        expected_state_revision=1,
        facts={"identity": {"first_name": "Second"}},
    )
    pairing_id = str(uuid.uuid4())
    timestamp = "2026-08-08T00:00:00+00:00"
    conn.execute(
        """INSERT INTO extension_pairings(
               id, installation_id, extension_origin, extension_version,
               credential_hash, created_at, last_used_at
           ) VALUES (?, ?, ?, '1.0.0', ?, ?, ?)""",
        (
            pairing_id,
            str(uuid.uuid4()),
            "chrome-extension://" + "a" * 32,
            "a" * 64,
            timestamp,
            timestamp,
        ),
    )
    conn.commit()
    conn.close()

    page.goto(server["url"] + "/application-profile")
    page.get_by_label("Preferred name").fill("Unsaved")
    mutation_posts: list[str] = []
    page.on("request", lambda request: (
        mutation_posts.append(request.url)
        if request.method == "POST" and (
            request.url.endswith("/activate") or request.url.endswith("/revoke")
        ) else None
    ))

    page.once("dialog", lambda dialog: dialog.dismiss())
    page.get_by_role("button", name="Activate this revision").click()
    page.once("dialog", lambda dialog: dialog.dismiss())
    page.get_by_role("button", name="Revoke", exact=True).click()

    conn = sqlite3.connect(server["db_path"])
    state = conn.execute(
        "SELECT active_revision_id, revision FROM application_profile_state WHERE singleton_id=1"
    ).fetchone()
    revoked_at = conn.execute(
        "SELECT revoked_at FROM extension_pairings WHERE id=?", (pairing_id,)
    ).fetchone()[0]
    conn.close()
    assert first["id"] != second["id"]
    assert state == (second["id"], 2)
    assert revoked_at is None
    assert mutation_posts == []
    assert page.get_by_label("Preferred name").input_value() == "Unsaved"

    accepted_dialogs: list[str] = []
    page.once("dialog", lambda dialog: (
        accepted_dialogs.append(dialog.message), dialog.accept()
    ))
    page.get_by_role("button", name="Activate this revision").click()
    page.get_by_text("Revision 1 active").wait_for()
    assert len(accepted_dialogs) == 1
    conn = sqlite3.connect(server["db_path"])
    state = conn.execute(
        "SELECT active_revision_id, revision FROM application_profile_state WHERE singleton_id=1"
    ).fetchone()
    conn.close()
    assert state == (first["id"], 3)


def test_archiving_a_reviewed_default_clears_it_and_invalidates_preview(page):
    page, server = page
    page.goto(server["url"] + "/application-profile")
    document_form = page.locator("#document-import-form")
    document_form.locator('input[name="label"]').fill("Reviewed default resume")
    document_form.locator('input[name="file"]').set_input_files({
        "name": "resume.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes(["Email: reviewed@example.test"]),
    })
    document_form.get_by_role("button", name="Import immutable version").click()
    page.get_by_text("Résumé imported", exact=False).wait_for()
    assert page.locator('input[name="contact.email"]').input_value() == (
        "reviewed@example.test"
    )

    default_resume = page.locator('select[name="document_defaults.resume"]')
    version_id = default_resume.locator("option").nth(1).get_attribute("value")
    assert version_id
    page.get_by_label("First name").fill("Reviewed draft")
    default_resume.select_option(version_id)
    page.get_by_role("button", name="Review changes").first.click()
    page.get_by_text("Save these profile changes?").wait_for()
    assert json.loads(page.locator("#profile-review-json").text_content())[
        "document_defaults"
    ]["resume"] == version_id

    page.get_by_role("button", name="Archive", exact=True).click()
    page.get_by_text("document used by this draft is no longer available", exact=False).wait_for()
    assert default_resume.input_value() == ""
    assert page.locator("#profile-review").evaluate(
        "element => element.classList.contains('hidden')"
    )
    assert page.locator("#profile-dirty-indicator").inner_text() == "Unsaved profile changes"
    archived_option = default_resume.locator('option[value="' + version_id + '"]')
    assert archived_option.get_attribute("disabled") is not None
    assert archived_option.get_attribute("data-document-available") == "false"
    conn = sqlite3.connect(server["db_path"])
    assert conn.execute("SELECT COUNT(*) FROM application_profile_revisions").fetchone()[0] == 0
    assert conn.execute(
        "SELECT archived_at IS NOT NULL FROM application_documents"
    ).fetchone()[0] == 1
    conn.close()


def test_committed_document_mutations_recover_with_get_only_refresh(page):
    page, server = page
    page.goto(server["url"] + "/application-profile")
    fail_next_refresh = {"value": False}

    def intercept_profile_refresh(route, request):
        if (
            fail_next_refresh["value"]
            and request.method == "GET"
            and request.url == server["url"] + "/application-profile"
        ):
            fail_next_refresh["value"] = False
            route.fulfill(status=503, content_type="text/plain", body="fixture refresh failure")
        else:
            route.continue_()

    page.route("**/application-profile", intercept_profile_refresh)
    document_form = page.locator("#document-import-form")
    document_form.locator('input[name="label"]').fill("Recovery resume")
    document_form.locator('input[name="file"]').set_input_files({
        "name": "resume-v1.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes(["Email: recovery@example.test"]),
    })
    fail_next_refresh["value"] = True
    import_button = document_form.get_by_role("button", name="Import immutable version")
    import_button.click()
    recovery = page.locator("#document-refresh-recovery")
    recovery.wait_for(state="visible")
    assert import_button.is_disabled()
    conn = sqlite3.connect(server["db_path"])
    assert conn.execute("SELECT COUNT(*) FROM application_documents").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM application_document_versions").fetchone()[0] == 1
    conn.close()
    page.get_by_role("button", name="Retry document panel refresh").click()
    recovery.wait_for(state="hidden")
    conn = sqlite3.connect(server["db_path"])
    assert conn.execute("SELECT COUNT(*) FROM application_documents").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM application_document_versions").fetchone()[0] == 1
    conn.close()

    version_form = page.locator("[data-document-version-form]")
    version_form.locator('input[name="file"]').set_input_files({
        "name": "resume-v2.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes(["Email: recovery-v2@example.test"]),
    })
    fail_next_refresh["value"] = True
    version_button = version_form.get_by_role("button", name="Import version")
    version_button.click()
    recovery.wait_for(state="visible")
    assert version_button.is_disabled()
    conn = sqlite3.connect(server["db_path"])
    assert conn.execute("SELECT COUNT(*) FROM application_document_versions").fetchone()[0] == 2
    conn.close()
    page.get_by_role("button", name="Retry document panel refresh").click()
    recovery.wait_for(state="hidden")
    assert sqlite3.connect(server["db_path"]).execute(
        "SELECT COUNT(*) FROM application_document_versions"
    ).fetchone()[0] == 2

    recovery_default = page.locator('select[name="document_defaults.resume"]')
    recovery_version_id = recovery_default.locator("option").nth(1).get_attribute("value")
    assert recovery_version_id
    recovery_default.select_option(recovery_version_id)
    assert page.locator("#profile-review").evaluate(
        "element => element.classList.contains('hidden')"
    )
    fail_next_refresh["value"] = True
    archive = page.get_by_role("button", name="Archive", exact=True)
    archive.click()
    recovery.wait_for(state="visible")
    assert archive.is_disabled()
    conn = sqlite3.connect(server["db_path"])
    assert conn.execute(
        "SELECT archived_at IS NOT NULL FROM application_documents"
    ).fetchone()[0] == 1
    conn.close()
    page.get_by_role("button", name="Retry document panel refresh").click()
    recovery.wait_for(state="hidden")
    page.get_by_text("document used by this draft is no longer available", exact=False).wait_for()
    assert recovery_default.input_value() == ""
    page.get_by_text("Archived", exact=True).wait_for()
    conn = sqlite3.connect(server["db_path"])
    assert conn.execute("SELECT COUNT(*) FROM application_documents").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM application_document_versions").fetchone()[0] == 2
    conn.close()


def test_resume_autofill_preserves_duplicates_without_stealing_focus(page):
    page, server = page
    page.goto(server["url"] + "/application-profile")
    page.get_by_role("button", name="Add certification").click()
    saved_certification = page.locator(
        '[data-repeat-list="certifications"] > [data-repeat-item]'
    )
    saved_certification.locator('[data-field="name"]').fill("Cloud Certificate")
    saved_certification.locator('[data-field="issuer"]').fill("Example Cloud")
    saved_certification.locator('[data-field="issued_date"]').fill("2023-01")
    document_form = page.locator("#document-import-form")
    document_form.locator('input[name="label"]').fill("Focus resume")
    document_form.locator('input[name="file"]').set_input_files({
        "name": "resume.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes([
            "SKILLS",
            "Python, SQL",
            "CERTIFICATIONS",
            "Cloud Certificate | Example Cloud | 2023-01",
            "Cloud Certificate | Example Cloud | 2024-01",
        ]),
    })
    document_form.get_by_role("button", name="Import immutable version").click()
    panel = page.locator("#resume-autofill-summary")
    panel.wait_for(state="visible")
    assert page.evaluate("document.activeElement.id !== 'resume-autofill-summary'")
    assert page.get_by_label("Skills (one per line)").input_value() == "Python\nSQL"
    certifications = page.locator(
        '[data-repeat-list="certifications"] > [data-repeat-item]'
    )
    assert certifications.count() == 2
    assert certifications.first.locator('[data-field="issued_date"]').input_value() == "2023-01"
    assert certifications.last.locator('[data-field="issued_date"]').input_value() == "2024-01"

    panel.get_by_role("button", name="Undo this résumé fill").click()
    panel.wait_for(state="hidden")
    assert page.get_by_label("Skills (one per line)").input_value() == ""
    assert certifications.count() == 1

    version_form = page.locator("[data-document-version-form]")
    version_form.locator('input[name="file"]').set_input_files({
        "name": "resume-v2.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes(["SKILLS", "Rust"]),
    })
    version_form.get_by_role("button", name="Import version").click()
    page.locator("#resume-autofill-status").get_by_text(
        "filled from Focus resume · v2", exact=False
    ).wait_for()
    assert page.get_by_label("Skills (one per line)").input_value() == "Rust"
    assert "2 immutable versions" in page.locator(
        "#application-document-list"
    ).inner_text()

    version_form = page.locator("[data-document-version-form]")
    version_form.locator('input[name="file"]').set_input_files({
        "name": "resume-v3.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes(["SKILLS", "Go"]),
    })
    version_form.get_by_role("button", name="Import version").click()
    page.locator("#resume-autofill-status").get_by_text(
        "filled from Focus resume · v3", exact=False
    ).wait_for()
    assert page.get_by_label("Skills (one per line)").input_value() == "Rust\nGo"
    page.get_by_role("button", name="Undo this résumé fill").click()
    assert page.get_by_label("Skills (one per line)").input_value() == "Rust"


def test_cover_letter_import_never_runs_resume_extraction(page):
    page, server = page
    suggestion_requests: list[str] = []
    page.on("request", lambda request: (
        suggestion_requests.append(request.url)
        if request.url.endswith("/profile-suggestions") else None
    ))
    page.goto(server["url"] + "/application-profile")
    page.get_by_label("First name").fill("Existing")
    document_form = page.locator("#document-import-form")
    document_form.locator('select[name="kind"]').select_option("cover_letter")
    document_form.locator('input[name="label"]').fill("General cover")
    document_form.locator('input[name="file"]').set_input_files({
        "name": "cover.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes(["Email: should-not-parse@example.test"]),
    })
    document_form.get_by_role("button", name="Import immutable version").click()
    page.get_by_text("Document imported. Your unsaved profile values were preserved.").wait_for()
    assert suggestion_requests == []
    assert page.get_by_label("First name").input_value() == "Existing"
    assert page.locator('input[name="contact.email"]').input_value() == ""
    assert page.locator("#resume-autofill-summary").evaluate(
        "element => element.classList.contains('hidden')"
    )


def test_resume_autofill_fails_closed_when_extractor_is_not_ready(page):
    page, server = page
    page.route("**/profile-suggestions", lambda route: route.fulfill(
        status=200,
        content_type="application/json",
        body=json.dumps({
            "status": "failed",
            "reason_code": "resume_extraction_busy",
            "suggestions": [{
                "suggestion_id": "a" * 64,
                "field_path": "contact.email",
                "value": "must-not-apply@example.test",
            }],
            "warnings": [],
        }),
    ))
    page.goto(server["url"] + "/application-profile")
    document_form = page.locator("#document-import-form")
    document_form.locator('input[name="label"]').fill("Busy parser resume")
    document_form.locator('input[name="file"]').set_input_files({
        "name": "resume.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes(["Email: fixture@example.test"]),
    })
    document_form.get_by_role("button", name="Import immutable version").click()
    page.locator("#profile-feedback").get_by_text(
        "local extraction stopped safely", exact=False
    ).wait_for()

    page.get_by_role("heading", name="Résumé saved, profile unchanged").wait_for()
    assert "resume extraction busy" in page.locator("#resume-autofill-status").inner_text()
    assert page.locator("#resume-autofill-detail").inner_text() == (
        "Your current profile draft was not changed."
    )
    assert "Busy parser resume" in page.locator(
        "#application-document-list"
    ).inner_text()
    assert page.locator('input[name="contact.email"]').input_value() == ""
    assert page.get_by_role(
        "button", name="Undo this résumé fill"
    ).is_disabled()
    conn = sqlite3.connect(server["db_path"])
    assert conn.execute("SELECT COUNT(*) FROM application_documents").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM application_profile_revisions").fetchone()[0] == 0
    conn.close()


def test_failed_later_resume_read_preserves_previous_fill_markers_and_undo(page):
    page, server = page
    page.goto(server["url"] + "/application-profile")
    document_form = page.locator("#document-import-form")
    document_form.locator('input[name="label"]').fill("Stable résumé")
    document_form.locator('input[name="file"]').set_input_files({
        "name": "resume.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes(["SKILLS", "Python"]),
    })
    document_form.get_by_role("button", name="Import immutable version").click()
    page.get_by_role("heading", name="Résumé filled this draft").wait_for()
    previous_status = page.locator("#resume-autofill-status").inner_text()
    assert page.get_by_label("Skills (one per line)").input_value() == "Python"
    assert page.locator(".resume-source-badge").count() == 1

    page.route("**/profile-suggestions", lambda route: route.fulfill(
        status=200,
        content_type="application/json",
        body=json.dumps({
            "status": "failed",
            "reason_code": "resume_extraction_busy",
            "suggestions": [],
            "warnings": [],
        }),
    ))
    page.get_by_role("button", name="Fill empty profile fields").click()
    page.get_by_text("Local résumé extraction stopped safely", exact=False).wait_for()

    assert page.locator("#resume-autofill-status").inner_text() == previous_status
    assert page.locator(".resume-source-badge").count() == 1
    undo = page.get_by_role("button", name="Undo this résumé fill")
    assert undo.is_enabled()

    page.unroute("**/profile-suggestions")
    page.route("**/profile-suggestions", lambda route: route.fulfill(
        status=500,
        content_type="application/json",
        body=json.dumps({"detail": "Temporary extraction outage"}),
    ))
    page.get_by_role("button", name="Fill empty profile fields").click()
    page.get_by_text("Temporary extraction outage", exact=False).wait_for()
    assert page.locator("#resume-autofill-status").inner_text() == previous_status
    assert page.locator(".resume-source-badge").count() == 1
    assert undo.is_enabled()
    undo.click()
    assert page.get_by_label("Skills (one per line)").input_value() == ""
    assert page.locator(".resume-source-badge").count() == 0


def test_first_resume_no_op_uses_a_compact_friendly_status(page):
    page, server = page
    page.goto(server["url"] + "/application-profile")
    page.get_by_label("Skills (one per line)").fill("Python")
    document_form = page.locator("#document-import-form")
    document_form.locator('input[name="label"]').fill("Duplicate-only résumé")
    document_form.locator('input[name="file"]').set_input_files({
        "name": "resume.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes(["SKILLS", "Python"]),
    })
    document_form.get_by_role("button", name="Import immutable version").click()

    page.get_by_role("heading", name="No new résumé fields to add").wait_for()
    assert "had no clear new values" in page.locator("#resume-autofill-status").inner_text()
    assert page.locator("#resume-autofill-detail").inner_text().startswith(
        "1 résumé item was left unchanged"
    )
    assert page.get_by_label("Skills (one per line)").input_value() == "Python"
    assert page.locator(".resume-source-badge").count() == 0
    assert page.get_by_role("button", name="Undo this résumé fill").is_disabled()


def test_resume_autofill_keeps_conflicting_scalar_candidates_manual(page):
    page, server = page
    page.goto(server["url"] + "/application-profile")
    document_form = page.locator("#document-import-form")
    document_form.locator('input[name="label"]').fill("Ambiguous email resume")
    document_form.locator('input[name="file"]').set_input_files({
        "name": "resume.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes([
            "Email: first@example.test; second@example.test",
            "SKILLS",
            "Python",
        ]),
    })
    document_form.get_by_role("button", name="Import immutable version").click()
    page.locator("#resume-autofill-summary").wait_for(state="visible")

    assert page.locator('input[name="contact.email"]').input_value() == ""
    assert page.get_by_label("Skills (one per line)").input_value() == "Python"
    assert "left unchanged" in page.locator("#resume-autofill-detail").inner_text()


def test_resume_undo_preserves_a_manually_edited_history_entry(page):
    page, server = page
    page.goto(server["url"] + "/application-profile")
    document_form = page.locator("#document-import-form")
    document_form.locator('input[name="label"]').fill("Editable history")
    document_form.locator('input[name="file"]').set_input_files({
        "name": "resume.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes([
            "WORK EXPERIENCE",
            "Example Labs | Engineer | Pune | 2023-01 | Present",
        ]),
    })
    document_form.get_by_role("button", name="Import immutable version").click()
    page.locator("#resume-autofill-summary").wait_for(state="visible")
    employment = page.locator(
        '[data-repeat-list="employment"] > [data-repeat-item]'
    )
    assert employment.count() == 1
    employment.locator('[data-field="title"]').fill("Senior Engineer")

    page.get_by_role("button", name="Undo this résumé fill").click()
    page.get_by_text("manually edited value was preserved", exact=False).wait_for()
    assert employment.count() == 1
    assert employment.locator('[data-field="title"]').input_value() == "Senior Engineer"


def test_resume_autofill_fences_out_of_order_extraction_responses(page):
    page, server = page
    conn = get_connection(server["db_path"])
    document = create_document(conn, kind="resume", label="Ordered resume")
    for number in (1, 2):
        import_document_version(
            conn,
            storage_dir=server["documents_dir"],
            document_id=document["id"],
            filename=f"resume-v{number}.docx",
            content=_resume_docx_bytes(["SKILLS", f"Fixture {number}"]),
        )
    conn.close()

    page.goto(server["url"] + "/application-profile")
    page.evaluate("""() => {
        const originalFetch = window.JobifyDashboard.fetch;
        window.__resumeSuggestionCalls = 0;
        window.JobifyDashboard.fetch = async (url, options) => {
            if (!url.endsWith("/profile-suggestions")) {
                return originalFetch(url, options);
            }
            const call = ++window.__resumeSuggestionCalls;
            if (call === 1) {
                await new Promise(resolve => { window.__releaseOlderResume = resolve; });
            }
            if (call === 3) {
                await new Promise(resolve => { window.__releaseResetResume = resolve; });
            }
            const skill = call === 1 ? "Older result" : "Newer result";
            return new Response(JSON.stringify({
                status: "ready",
                reason_code: null,
                suggestions: [{
                    suggestion_id: call.toString().repeat(64),
                    field_path: "skills",
                    value: skill
                }],
                warnings: []
            }), {status: 200, headers: {"Content-Type": "application/json"}});
        };
    }""")

    refill = page.get_by_role("button", name="Fill empty profile fields")
    assert refill.count() == 2
    refill.nth(0).click()
    page.wait_for_function("window.__resumeSuggestionCalls === 1")
    refill.nth(1).click()
    page.locator("#profile-feedback").get_by_text(
        "1 profile area was filled", exact=False
    ).wait_for()
    assert page.get_by_label("Skills (one per line)").input_value() == "Newer result"

    page.evaluate("window.__releaseOlderResume()")
    page.get_by_text("operation was superseded", exact=False).wait_for()
    assert page.get_by_label("Skills (one per line)").input_value() == "Newer result"
    page.get_by_role("button", name="Undo this résumé fill").click()
    assert page.get_by_label("Skills (one per line)").input_value() == ""

    refill.nth(0).click()
    for _ in range(100):
        if page.evaluate("window.__resumeSuggestionCalls === 3"):
            break
        page.wait_for_timeout(50)
    else:
        pytest.fail("Third résumé extraction did not start")
    page.get_by_role("button", name="Reset", exact=True).click()
    page.evaluate("window.__releaseResetResume()")
    page.get_by_text("operation was superseded", exact=False).wait_for()
    assert page.get_by_label("Skills (one per line)").input_value() == ""


def test_profile_reset_during_resume_upload_supersedes_later_extraction(page):
    page, server = page
    suggestion_requests: list[str] = []
    page.on("request", lambda request: (
        suggestion_requests.append(request.url)
        if request.url.endswith("/profile-suggestions") else None
    ))
    page.goto(server["url"] + "/application-profile")
    page.get_by_label("First name").fill("Unsaved")
    document_form = page.locator("#document-import-form")
    document_form.locator('input[name="label"]').fill("Reset during upload")
    document_form.locator('input[name="file"]').set_input_files({
        "name": "resume.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes(["SKILLS", "Must not appear"]),
    })
    page.evaluate("""() => {
        const originalFetch = window.JobifyDashboard.fetch;
        window.__uploadStarted = false;
        window.JobifyDashboard.fetch = async (url, options) => {
            if (url.startsWith("/api/application-documents/") &&
                url.endsWith("/versions") && !window.__uploadStarted) {
                window.__uploadStarted = true;
                await new Promise(resolve => { window.__releaseUpload = resolve; });
            }
            return originalFetch(url, options);
        };
    }""")

    document_form.get_by_role("button", name="Import immutable version").click()
    for _ in range(100):
        if page.evaluate("window.__uploadStarted === true"):
            break
        page.wait_for_timeout(50)
    else:
        pytest.fail("Résumé upload did not start")
    page.get_by_role("button", name="Reset", exact=True).click()
    page.evaluate("window.__releaseUpload()")
    page.get_by_text("draft extraction was superseded", exact=False).wait_for()

    assert "Reset during upload" in page.locator(
        "#application-document-list"
    ).inner_text()
    assert page.get_by_label("First name").input_value() == ""
    assert page.get_by_label("Skills (one per line)").input_value() == ""
    assert suggestion_requests == []
