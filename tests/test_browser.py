"""Browser-level checks for the real HTMX/form request formats."""

from __future__ import annotations

import io
import json
import re
import sqlite3
import uuid

import pytest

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
    page.get_by_role("button", name="Review & save profile").first.click()
    page.wait_for_timeout(500)
    assert "Validation passed" in page.locator("#profile-feedback").inner_text()
    create = page.get_by_role("button", name="Save approved profile revision")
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


def test_profile_document_import_preserves_draft_review_and_current_role(page):
    page, server = page
    console_errors: list[str] = []
    page.on("console", lambda message: (
        console_errors.append(message.text) if message.type == "error" else None
    ))
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(server["url"] + "/application-profile")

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

    page.get_by_role("button", name="Review & save profile").first.click()
    page.get_by_text("Review before saving").wait_for()
    preview_before = page.locator("#profile-review-json").text_content()
    assert preview_before is not None
    preview = json.loads(preview_before)
    assert preview["facts"]["employment"][0]["current"] is True
    assert "end_date" not in preview["facts"]["employment"][0]
    assert page.locator("#profile-dirty-indicator").inner_text() == (
        "Review ready — approval still required"
    )
    approval = page.get_by_label(
        "I reviewed this revision and approve these saved facts and sensitive declarations."
    )
    approval.check()
    save = page.get_by_role("button", name="Save approved profile revision")
    assert save.is_enabled()

    page.evaluate("window.__jobifyDraftMarker = 'preserved'")
    document_form = page.locator("#document-import-form")
    document_form.locator('input[name="label"]').fill("General resume")
    document_form.locator('input[name="file"]').set_input_files({
        "name": "resume.docx",
        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "buffer": _resume_docx_bytes([
            "Email: parsed@example.test",
            "SKILLS",
            "Python",
            "WORK EXPERIENCE",
            "Second Engines | Engineer | Pune | 2023-01 | 2024-12",
        ]),
    })
    document_form.get_by_role("button", name="Import immutable version").click()
    page.get_by_text(
        "Document imported. Your unsaved profile and review are unchanged."
    ).wait_for()

    assert page.evaluate("window.__jobifyDraftMarker") == "preserved"
    assert page.get_by_label("First name").input_value() == "Ada"
    assert not page.locator("#profile-review").evaluate(
        "element => element.classList.contains('hidden')"
    )
    assert page.locator("#profile-review-json").text_content() == preview_before
    assert approval.is_checked()
    assert save.is_enabled()
    assert "General resume" in page.locator("#application-document-list").inner_text()
    assert "General resume" in page.locator(
        'select[name="document_defaults.resume"]'
    ).inner_text()
    assert page.locator("#profile-dirty-indicator").inner_text() == (
        "Review ready — approval still required"
    )

    page.get_by_role("button", name="Suggest profile fields").click()
    page.get_by_text("unapproved suggestions", exact=False).wait_for()
    email_suggestion = page.get_by_label("Use Email suggestion")
    assert email_suggestion.is_disabled()
    assert page.locator('input[name="contact.email"]').input_value() == (
        "typed@example.test"
    )
    page.get_by_label("Use Skills suggestion").check()
    page.get_by_label("Use Employment entry suggestion").check()
    page.get_by_role("button", name="Apply selected suggestions").click()
    page.get_by_text("2 résumé suggestions applied", exact=False).wait_for()
    assert page.locator('input[name="contact.email"]').input_value() == (
        "typed@example.test"
    )
    assert page.get_by_label("Skills (one per line)").input_value() == "Python"
    assert page.locator(
        '[data-repeat-list="employment"] > [data-repeat-item]'
    ).count() == 2
    assert page.locator("#profile-review").evaluate(
        "element => element.classList.contains('hidden')"
    )
    assert page.locator("#profile-dirty-indicator").inner_text() == (
        "Unsaved profile changes"
    )
    conn = sqlite3.connect(server["db_path"])
    assert conn.execute(
        "SELECT COUNT(*) FROM application_profile_revisions"
    ).fetchone()[0] == 0
    conn.close()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert console_errors == []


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
    page.get_by_text("Document imported.", exact=False).wait_for()

    default_resume = page.locator('select[name="document_defaults.resume"]')
    version_id = default_resume.locator("option").nth(1).get_attribute("value")
    assert version_id
    page.get_by_label("First name").fill("Reviewed draft")
    default_resume.select_option(version_id)
    page.get_by_role("button", name="Review & save profile").first.click()
    page.get_by_text("Review before saving").wait_for()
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


def test_resume_suggestion_panel_manages_focus_and_unique_labels(page):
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
    page.get_by_text("Document imported.", exact=False).wait_for()

    trigger = page.get_by_role("button", name="Suggest profile fields")
    trigger.click()
    panel = page.locator("#resume-suggestions")
    panel.wait_for(state="visible")
    assert page.evaluate("document.activeElement.id") == "resume-suggestions"
    skill_choices = panel.locator('input[aria-label^="Use Skills suggestion"]')
    assert skill_choices.count() == 2
    labels = [skill_choices.nth(index).get_attribute("aria-label") for index in range(2)]
    assert labels[0] != labels[1]
    assert "1 of 2" in labels[0]
    assert "2 of 2" in labels[1]
    certification_choices = panel.locator(
        'input[aria-label^="Use Certification entry suggestion"]'
    )
    assert certification_choices.count() == 2
    assert certification_choices.nth(0).is_disabled()
    assert certification_choices.nth(1).is_enabled()

    panel.get_by_role("button", name="Close suggestions").click()
    panel.wait_for(state="hidden")
    assert trigger.evaluate("element => document.activeElement === element")
