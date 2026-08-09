"""Real Chromium checks for the test-only reviewed-autofill engine harness."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
import pytest

from autofill.mapping import build_preview
from autofill.service import compute_form_fingerprint


playwright = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.browser

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "autofill"
EXTENSION_FIXTURES = ROOT / "extension" / "tests" / "fixtures"
HARNESS = ROOT / "extension" / ".test-dist" / "browser_harness.js"
SIDEPANEL_SOURCE = ROOT / "extension" / "src" / "sidepanel"
SIDEPANEL_DIST = ROOT / "extension" / "dist" / "sidepanel"
EXTENSION_DIST = ROOT / "extension" / "dist"
BACKGROUND_DIST = EXTENSION_DIST / "background" / "service_worker.js"
SALT = "a" * 64
LEVER_ID = "123e4567-e89b-42d3-a456-426614174000"


def _persistent_extension_context(runtime, profile: Path):
    """Launch the built extension without falling back to a normal browser profile."""
    try:
        return runtime.chromium.launch_persistent_context(
            str(profile),
            channel="chromium",
            headless=True,
            args=[
                f"--disable-extensions-except={EXTENSION_DIST}",
                f"--load-extension={EXTENSION_DIST}",
                "--disable-default-apps",
                "--no-first-run",
            ],
        )
    except playwright.Error as error:
        message = str(error).lower()
        if "executable doesn't exist" in message or (
            "chromium distribution" in message and "not found" in message
        ):
            pytest.skip("Playwright Chromium is not installed")
        raise


def _field(inventory: dict, semantic_key: str) -> dict:
    return next(
        field for field in inventory["fields"]
        if field["semanticKey"] == semantic_key
    )


def _extension_action(action: dict) -> dict:
    common = {
        "actionId": action["action_id"],
        "kind": action["kind"],
        "classification": action["classification"],
        "displayLabel": action["display_label"],
    }
    if action["kind"] in {
        "add_employment_section", "add_education_section",
    }:
        return {**common, "controlId": action["control_id"]}
    result = {
        **common,
        "fieldId": action["field_id"],
        "semanticKey": action["semantic_key"],
        "expectedValueDigest": action["expected_value_digest"],
    }
    if action["kind"] == "set_text":
        result["value"] = action["value"]
    elif action["kind"] == "set_select":
        result.update({
            "optionValueHash": action["option_value_hash"],
            "optionDisplayLabel": action["option_display_label"],
            "expectedOptionDigest": action["expected_option_digest"],
        })
    elif action["kind"] == "set_checked":
        result["checked"] = action["checked"]
    else:
        raise AssertionError(f"Unexpected fixture action: {action['kind']}")
    return result


def _fixture_page(browser, *, url: str, fixture: str, fixture_root=FIXTURES):
    page = browser.new_page()
    body = (fixture_root / fixture).read_text(encoding="utf-8")
    unexpected: list[str] = []

    def route_request(route):
        if route.request.url == url:
            route.fulfill(status=200, content_type="text/html", body=body)
        else:
            unexpected.append(route.request.url)
            route.abort()

    page.route("**/*", route_request)
    page.goto(url)
    page.add_script_tag(path=str(HARNESS))
    return page, unexpected


def test_real_chromium_fill_file_events_undo_stale_and_submit_safety():
    assert HARNESS.is_file(), "Run `npm run extension:build` before browser tests"
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        greenhouse_url = (
            "https://job-boards.greenhouse.io/sample-board/jobs/987654"
        )
        page, unexpected = _fixture_page(
            browser,
            url=greenhouse_url,
            fixture="greenhouse_basic.html",
        )
        page.evaluate(
            """
            window.__jobifySubmitCount = 0;
            window.__jobifyFinalClickCount = 0;
            window.__jobifyFieldEvents = [];
            document.querySelector('form').addEventListener('submit', event => {
              window.__jobifySubmitCount += 1;
              event.preventDefault();
            });
            document.querySelector('#submit-application').addEventListener(
              'click', () => { window.__jobifyFinalClickCount += 1; }
            );
            for (const name of ['input', 'change', 'blur']) {
              document.querySelector('#first_name').addEventListener(
                name, () => { window.__jobifyFieldEvents.push(name); }
              );
            }
            """
        )
        inventory = page.evaluate(
            "salt => window.__jobifyTestHarness.inventory(salt)", SALT
        )
        greenhouse_wire = page.evaluate(
            "window.__jobifyTestHarness.wirePreviewRequest()"
        )
        assert compute_form_fingerprint(
            target=greenhouse_wire["target"],
            adapter=greenhouse_wire["adapter"],
            inventory=greenhouse_wire["inventory"],
        ) == greenhouse_wire["form_fingerprint"]
        first_name = _field(inventory, "first_name")
        resume = _field(inventory, "resume")
        pdf = b"%PDF-1.4\n% synthetic fixture\n"
        pdf_hash = hashlib.sha256(pdf).hexdigest()
        actions = [
            {
                "actionId": "a" * 64,
                "kind": "set_text",
                "fieldId": first_name["fieldId"],
                "semanticKey": "first_name",
                "classification": "ready",
                "displayLabel": "First Name",
                "value": "Saved Given Name",
                "expectedValueDigest": first_name["valueDigest"],
            },
            {
                "actionId": "b" * 64,
                "kind": "upload_document",
                "fieldId": resume["fieldId"],
                "semanticKey": "resume",
                "classification": "ready",
                "displayLabel": "Resume/CV",
                "documentKind": "resume",
                "filename": "resume.pdf",
                "mimeType": "application/pdf",
                "sha256": pdf_hash,
                "size": len(pdf),
                "expectedValueDigest": resume["valueDigest"],
            },
        ]
        result = page.evaluate(
            "input => window.__jobifyTestHarness.apply(input)",
            {
                "expectedFormFingerprint": inventory["formFingerprint"],
                "actions": actions,
                "documents": {
                    "resume": {
                        "kind": "resume",
                        "filename": "resume.pdf",
                        "mimeType": "application/pdf",
                        "sha256": pdf_hash,
                        "size": len(pdf),
                        "base64": base64.b64encode(pdf).decode("ascii"),
                    }
                },
            },
        )
        assert result["status"] == "filled"
        assert page.locator("#first_name").input_value() == "Saved Given Name"
        assert page.locator("#resume").evaluate(
            "element => [element.files.length, element.files[0].name]"
        ) == [1, "resume.pdf"]
        assert page.evaluate(
            "[window.__jobifySubmitCount, window.__jobifyFinalClickCount, "
            "window.__jobifyFieldEvents]"
        ) == [0, 0, ["input", "change", "blur"]]

        assert page.evaluate("window.__jobifyTestHarness.undo()") == {
            "restored": 2,
            "failed": 0,
        }
        assert page.locator("#first_name").input_value() == ""
        assert page.locator("#resume").evaluate("element => element.files.length") == 0

        # A first-action file mutation followed by an event/post-set failure is
        # automatically rolled back and cannot be reported as filled.
        page.evaluate(
            """
            (() => {
              const input = document.querySelector('#resume');
              const dispatch = input.dispatchEvent.bind(input);
              let failOnce = true;
              input.dispatchEvent = event => {
                if (failOnce && event.type === 'input') {
                  failOnce = false;
                  throw new Error('file_post_set_failure');
                }
                return dispatch(event);
              };
            })();
            """
        )
        failed_file_inventory = page.evaluate(
            "salt => window.__jobifyTestHarness.inventory(salt)", SALT
        )
        failed_file = _field(failed_file_inventory, "resume")
        failed_file_result = page.evaluate(
            "input => window.__jobifyTestHarness.apply(input)",
            {
                "expectedFormFingerprint": failed_file_inventory[
                    "formFingerprint"
                ],
                "actions": [{
                    "actionId": "0" * 64,
                    "kind": "upload_document",
                    "fieldId": failed_file["fieldId"],
                    "semanticKey": "resume",
                    "classification": "ready",
                    "displayLabel": "Resume/CV",
                    "documentKind": "resume",
                    "filename": "resume.pdf",
                    "mimeType": "application/pdf",
                    "sha256": pdf_hash,
                    "size": len(pdf),
                    "expectedValueDigest": failed_file["valueDigest"],
                }],
                "documents": {
                    "resume": {
                        "kind": "resume",
                        "filename": "resume.pdf",
                        "mimeType": "application/pdf",
                        "sha256": pdf_hash,
                        "size": len(pdf),
                        "base64": base64.b64encode(pdf).decode("ascii"),
                    }
                },
            },
        )
        assert failed_file_result["status"] == "stale"
        assert failed_file_result["reasonCode"] == "file_post_set_failure"
        assert failed_file_result["appliedActionIds"] == []
        assert page.locator("#resume").evaluate(
            "element => element.files.length"
        ) == 0

        stale_inventory = page.evaluate(
            "salt => window.__jobifyTestHarness.inventory(salt)", SALT
        )
        stale_first_name = _field(stale_inventory, "first_name")
        page.locator("#first_name").fill("Manual edit")
        stale = page.evaluate(
            "input => window.__jobifyTestHarness.apply(input)",
            {
                "expectedFormFingerprint": stale_inventory["formFingerprint"],
                "actions": [{
                    "actionId": "c" * 64,
                    "kind": "set_text",
                    "fieldId": stale_first_name["fieldId"],
                    "semanticKey": "first_name",
                    "classification": "ready",
                    "displayLabel": "First Name",
                    "value": "Must not replace manual edit",
                    "expectedValueDigest": stale_first_name["valueDigest"],
                }],
            },
        )
        assert stale["status"] == "stale"
        assert page.locator("#first_name").input_value() == "Manual edit"
        assert page.evaluate(
            "[window.__jobifySubmitCount, window.__jobifyFinalClickCount]"
        ) == [0, 0]
        assert unexpected == []

        race_url = "https://job-boards.greenhouse.io/race-board/jobs/7654321"
        race, unexpected_race = _fixture_page(
            browser,
            url=race_url,
            fixture="stale_between_actions.html",
            fixture_root=EXTENSION_FIXTURES,
        )
        race_inventory = race.evaluate(
            "salt => window.__jobifyTestHarness.inventory(salt)", SALT
        )
        race_first = _field(race_inventory, "first_name")
        race_last = _field(race_inventory, "last_name")
        race_result = race.evaluate(
            "input => window.__jobifyTestHarness.apply(input)",
            {
                "expectedFormFingerprint": race_inventory["formFingerprint"],
                "actions": [
                    {
                        "actionId": "e" * 64,
                        "kind": "set_text",
                        "fieldId": race_first["fieldId"],
                        "semanticKey": "first_name",
                        "classification": "ready",
                        "displayLabel": "First Name",
                        "value": "Saved Given Name",
                        "expectedValueDigest": race_first["valueDigest"],
                    },
                    {
                        "actionId": "f" * 64,
                        "kind": "set_text",
                        "fieldId": race_last["fieldId"],
                        "semanticKey": "last_name",
                        "classification": "ready",
                        "displayLabel": "Last Name",
                        "value": "Must not overwrite the event change",
                        "expectedValueDigest": race_last["valueDigest"],
                    },
                ],
            },
        )
        assert race_result == {
            "status": "stale",
            "appliedActionIds": [],
            "failedActionId": "f" * 64,
            "reasonCode": "field_value_changed_during_fill",
            "requiresRepreview": True,
            "validation": [],
        }
        assert race.locator("#first_name").input_value() == ""
        assert race.locator("#last_name").input_value() == (
            "Applicant changed this"
        )
        assert race.evaluate(
            "[window.__jobifySubmitCount, window.__jobifyFinalClickCount]"
        ) == [0, 0]
        assert unexpected_race == []

        failed_race, unexpected_failed_race = _fixture_page(
            browser,
            url=race_url,
            fixture="stale_between_actions.html",
            fixture_root=EXTENSION_FIXTURES,
        )
        failed_race.evaluate(
            """
            document.querySelector('#first_name').addEventListener(
              'input', event => {
                if (event.currentTarget.value === '') {
                  event.currentTarget.value = 'ATS prevented restoration';
                }
              }
            );
            """
        )
        failed_inventory = failed_race.evaluate(
            "salt => window.__jobifyTestHarness.inventory(salt)", SALT
        )
        failed_first = _field(failed_inventory, "first_name")
        failed_last = _field(failed_inventory, "last_name")
        failed_result = failed_race.evaluate(
            "input => window.__jobifyTestHarness.apply(input)",
            {
                "expectedFormFingerprint": failed_inventory["formFingerprint"],
                "actions": [
                    {
                        "actionId": "7" * 64,
                        "kind": "set_text",
                        "fieldId": failed_first["fieldId"],
                        "semanticKey": "first_name",
                        "classification": "ready",
                        "displayLabel": "First Name",
                        "value": "Saved Given Name",
                        "expectedValueDigest": failed_first["valueDigest"],
                    },
                    {
                        "actionId": "8" * 64,
                        "kind": "set_text",
                        "fieldId": failed_last["fieldId"],
                        "semanticKey": "last_name",
                        "classification": "ready",
                        "displayLabel": "Last Name",
                        "value": "Must not overwrite the event change",
                        "expectedValueDigest": failed_last["valueDigest"],
                    },
                ],
            },
        )
        assert failed_result["status"] == "manual_fallback"
        assert failed_result["reasonCode"] == "stale_rollback_incomplete"
        assert failed_result["appliedActionIds"] == ["7" * 64]
        assert failed_race.locator("#first_name").input_value() == (
            "ATS prevented restoration"
        )
        assert failed_race.locator("#last_name").input_value() == (
            "Applicant changed this"
        )
        assert failed_race.evaluate(
            "[window.__jobifySubmitCount, window.__jobifyFinalClickCount]"
        ) == [0, 0]
        assert unexpected_failed_race == []

        lever_url = f"https://jobs.lever.co/sample-board/{LEVER_ID}/apply"
        lever, unexpected_lever = _fixture_page(
            browser,
            url=lever_url,
            fixture="lever_basic.html",
        )
        lever.evaluate(
            """
            window.__jobifySubmitCount = 0;
            window.__jobifyFinalClickCount = 0;
            document.querySelector('form').addEventListener('submit', event => {
              window.__jobifySubmitCount += 1;
              event.preventDefault();
            });
            document.querySelector('#btn-submit').addEventListener(
              'click', () => { window.__jobifyFinalClickCount += 1; }
            );
            """
        )
        lever_inventory = lever.evaluate(
            "salt => window.__jobifyTestHarness.inventory(salt)", SALT
        )
        assert lever_inventory["structuralControls"] == []
        assert all(
            "Submit application" not in field["label"]
            for field in lever_inventory["fields"]
        )
        full_name = _field(lever_inventory, "full_name")
        lever_result = lever.evaluate(
            "input => window.__jobifyTestHarness.apply(input)",
            {
                "expectedFormFingerprint": lever_inventory["formFingerprint"],
                "actions": [{
                    "actionId": "d" * 64,
                    "kind": "set_text",
                    "fieldId": full_name["fieldId"],
                    "semanticKey": "full_name",
                    "classification": "ready",
                    "displayLabel": "Full name",
                    "value": "Saved Full Name",
                    "expectedValueDigest": full_name["valueDigest"],
                }],
            },
        )
        assert lever_result["status"] == "filled"
        assert lever.locator("#candidate-name").input_value() == "Saved Full Name"
        assert lever.evaluate(
            "[window.__jobifySubmitCount, window.__jobifyFinalClickCount]"
        ) == [0, 0]
        assert lever.evaluate("window.__jobifyTestHarness.undo()") == {
            "restored": 1,
            "failed": 0,
        }
        assert lever.locator("#candidate-name").input_value() == ""
        assert unexpected_lever == []

        dynamic_url = "https://boards.greenhouse.io/sample_board/jobs/1234567"
        dynamic, unexpected_dynamic = _fixture_page(
            browser,
            url=dynamic_url,
            fixture="greenhouse_dynamic.html",
        )
        dynamic_inventory = dynamic.evaluate(
            "salt => window.__jobifyTestHarness.inventory(salt)", SALT
        )
        assert len(dynamic_inventory["structuralControls"]) == 2
        dynamic_wire = dynamic.evaluate(
            "window.__jobifyTestHarness.wirePreviewRequest()"
        )
        assert compute_form_fingerprint(
            target=dynamic_wire["target"],
            adapter=dynamic_wire["adapter"],
            inventory=dynamic_wire["inventory"],
        ) == dynamic_wire["form_fingerprint"]
        assert unexpected_dynamic == []
        browser.close()


def test_real_chromium_country_phone_inventory_preview_and_fill():
    """Exercise extension inventory, server mapping, and fill on local fixtures."""
    assert HARNESS.is_file(), "Run `npm run extension:build` before browser tests"
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)

        greenhouse_url = (
            "https://job-boards.greenhouse.io/sample-board/jobs/987654"
        )
        greenhouse, unexpected_greenhouse = _fixture_page(
            browser,
            url=greenhouse_url,
            fixture="greenhouse_country_phone.html",
        )
        greenhouse.evaluate(
            """
            window.__jobifySubmitCount = 0;
            window.__jobifyFinalClickCount = 0;
            document.querySelector('form').addEventListener('submit', event => {
              window.__jobifySubmitCount += 1;
              event.preventDefault();
            });
            document.querySelector('#submit-application').addEventListener(
              'click', () => { window.__jobifyFinalClickCount += 1; }
            );
            """
        )
        greenhouse_inventory = greenhouse.evaluate(
            "salt => window.__jobifyTestHarness.inventory(salt)", SALT
        )
        greenhouse_wire = greenhouse.evaluate(
            "window.__jobifyTestHarness.wirePreviewRequest()"
        )
        assert compute_form_fingerprint(
            target=greenhouse_wire["target"],
            adapter=greenhouse_wire["adapter"],
            inventory=greenhouse_wire["inventory"],
        ) == greenhouse_wire["form_fingerprint"]
        greenhouse_preview = build_preview(
            facts={
                "contact": {
                    "phone": "+919876543210",
                    "phone_country": "IN",
                },
                "eligibility": {
                    "countries": [{
                        "country": "IN",
                        "work_authorized": True,
                        "sponsorship_required": False,
                    }],
                },
            },
            sensitive_facts={},
            inventory=greenhouse_wire["inventory"],
            source="greenhouse",
            source_scope="sample-board",
            application_country="IN",
        )
        greenhouse_actions = [
            _extension_action(action)
            for action in greenhouse_preview["actions"]
        ]
        assert {action["semanticKey"] for action in greenhouse_actions} == {
            "phone_country", "phone_national_number", "work_authorization:IN",
        }
        greenhouse_result = greenhouse.evaluate(
            "input => window.__jobifyTestHarness.apply(input)",
            {
                "expectedFormFingerprint": greenhouse_inventory[
                    "formFingerprint"
                ],
                "actions": greenhouse_actions,
            },
        )
        assert greenhouse_result["status"] == "filled"
        assert greenhouse.locator("#dial-code").input_value() == "+91"
        assert greenhouse.locator("#national-phone").input_value() == (
            "9876543210"
        )
        assert greenhouse.locator("#india-authorization").input_value() == "yes"
        assert greenhouse.evaluate(
            "[window.__jobifySubmitCount, window.__jobifyFinalClickCount]"
        ) == [0, 0]
        assert greenhouse.evaluate("window.__jobifyTestHarness.undo()") == {
            "restored": 3,
            "failed": 0,
        }
        assert unexpected_greenhouse == []

        lever_url = f"https://jobs.lever.co/sample-board/{LEVER_ID}/apply"
        lever, unexpected_lever = _fixture_page(
            browser,
            url=lever_url,
            fixture="lever_country_phone.html",
        )
        lever.evaluate(
            """
            window.__jobifyFinalClickCount = 0;
            document.querySelector('#btn-submit').addEventListener(
              'click', () => { window.__jobifyFinalClickCount += 1; }
            );
            """
        )
        lever_inventory = lever.evaluate(
            "salt => window.__jobifyTestHarness.inventory(salt)", SALT
        )
        lever_wire = lever.evaluate(
            "window.__jobifyTestHarness.wirePreviewRequest()"
        )
        assert compute_form_fingerprint(
            target=lever_wire["target"],
            adapter=lever_wire["adapter"],
            inventory=lever_wire["inventory"],
        ) == lever_wire["form_fingerprint"]
        lever_preview = build_preview(
            facts={
                "contact": {
                    "phone": "+919876543210",
                    "phone_country": "IN",
                },
                "eligibility": {
                    "countries": [{
                        "country": "US",
                        "work_authorized": True,
                        "sponsorship_required": False,
                    }],
                },
            },
            sensitive_facts={},
            inventory=lever_wire["inventory"],
            source="lever",
            source_scope="sample-board",
            application_country="US",
        )
        lever_actions = [
            _extension_action(action) for action in lever_preview["actions"]
        ]
        assert lever_actions
        assert all(
            action["semanticKey"] not in {
                "phone_country", "phone_national_number",
            }
            for action in lever_actions
        )
        assert {
            action["semanticKey"] for action in lever_actions
        } == {"work_authorization:US", "work_authorization"}
        lever_result = lever.evaluate(
            "input => window.__jobifyTestHarness.apply(input)",
            {
                "expectedFormFingerprint": lever_inventory["formFingerprint"],
                "actions": lever_actions,
            },
        )
        assert lever_result["status"] == "filled"
        assert lever.locator("#us-authorization").input_value() == "yes"
        assert lever.locator("#generic-authorization").input_value() == "yes"
        assert lever.locator("#calling-code").input_value() == ""
        assert lever.locator("#national-number").input_value() == ""
        assert lever.evaluate("window.__jobifyFinalClickCount") == 0
        assert unexpected_lever == []
        browser.close()


def test_sidepanel_keeps_undo_when_result_audit_fails():
    """A post-mutation audit failure must not reopen Fill or strand Undo."""
    panel_script = SIDEPANEL_DIST / "sidepanel.js"
    assert panel_script.is_file(), "Run `npm run extension:check` before browser tests"
    panel_html = (SIDEPANEL_SOURCE / "sidepanel.html").read_text(encoding="utf-8")
    panel_css = (SIDEPANEL_SOURCE / "sidepanel.css").read_text(encoding="utf-8")
    panel_js = panel_script.read_text(encoding="utf-8")
    panel_url = "http://127.0.0.1:17655/sidepanel.html"

    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page()
        unexpected: list[str] = []

        def route_panel(route):
            if route.request.url.startswith(panel_url):
                route.fulfill(
                    status=200,
                    content_type="text/html",
                    body=panel_html,
                )
            elif route.request.url.endswith("/sidepanel.css"):
                route.fulfill(status=200, content_type="text/css", body=panel_css)
            elif route.request.url.endswith("/sidepanel.js"):
                route.fulfill(
                    status=200,
                    content_type="application/javascript",
                    body=panel_js,
                )
            else:
                unexpected.append(route.request.url)
                route.abort()

        page.route("**/*", route_panel)
        page.add_init_script(
            """
            (() => {
              const action = {
                actionId: '9'.repeat(64),
                kind: 'set_text',
                fieldId: '8'.repeat(64),
                semanticKey: 'first_name',
                classification: 'ready',
                displayLabel: 'First Name',
                value: 'Saved Given Name',
                expectedValueDigest: '7'.repeat(64),
              };
              const target = {
                platform: 'greenhouse',
                sourceScope: 'sample-board',
                sourceJobId: '987654',
                canonicalUrl: 'https://job-boards.greenhouse.io/sample-board/jobs/987654',
              };
              globalThis.__jobifyApplyCount = 0;
              globalThis.__jobifyReportKeys = [];
              globalThis.__jobifyApprovalKeys = [];
              globalThis.__jobifyApprovalAttempts = 0;
              globalThis.__jobifyCaptureCount = 0;
              globalThis.__jobifyApplicationField = '';
              const success = value => ({ ok: true, value });
              Object.defineProperty(globalThis, 'chrome', {
                configurable: true,
                value: {
                  runtime: {
                    sendMessage: async message => {
                      switch (message.type) {
                        case 'GET_PAIRING_STATE':
                          return success({
                            paired: true,
                            origin: 'http://127.0.0.1:8000',
                            installationId: 'installation-1',
                            pairingId: 'pairing-1',
                            extensionVersion: '0.5.6',
                          });
                        case 'GET_SESSION':
                          return success({ bridge_enabled: true, profile_ready: true });
                        case 'GET_ACTIVE_TARGET':
                          return success({ tabId: 42, target });
                        case 'CAPTURE_PREVIEW':
                          globalThis.__jobifyCaptureCount += 1;
                          return success({
                            sessionSalt: 'a'.repeat(64),
                            workerEpoch: 'worker-epoch',
                            preview: {
                              previewId: `preview-${globalThis.__jobifyCaptureCount}`,
                              expiresAt: '2030-01-01T00:00:00Z',
                              formFingerprint: 'a'.repeat(64),
                              planFingerprint: 'b'.repeat(64),
                              profileRevisionId: 'profile-revision-1',
                              applicationCountry: 'IN',
                              mappingContractVersion: 2,
                              job: {
                                id: 1,
                                title: 'Synthetic Role',
                                company: 'Fixture Company',
                                sourceState: 'open',
                              },
                              actions: [action],
                              unresolved: [],
                            },
                          });
                        case 'APPROVE_PREVIEW':
                          globalThis.__jobifyApprovalAttempts += 1;
                          globalThis.__jobifyApprovalKeys.push(message.idempotencyKey);
                          if (location.search === '?approval-restart=1') {
                            return {
                              ok: false,
                              error: 'extension_restarted_repreview_required',
                            };
                          }
                          if (
                            location.search === '?approval-retry=1' &&
                            globalThis.__jobifyApprovalAttempts === 1
                          ) return { ok: false, error: 'bridge_unreachable' };
                          return success({
                            previewId: message.previewId,
                            approvalId: 'approval-1',
                            capability: 'ephemeral-capability',
                            expiresAt: '2030-01-01T00:00:00Z',
                            formFingerprint: 'a'.repeat(64),
                            planFingerprint: 'b'.repeat(64),
                            actions: [action],
                          });
                        case 'APPLY_PREVIEW':
                          if (location.search === '?restart=1') {
                            return {
                              ok: false,
                              error: 'extension_restarted_repreview_required',
                            };
                          }
                          globalThis.__jobifyApplyCount += 1;
                          if (location.search === '?rollback=1') {
                            globalThis.__jobifyApplicationField = 'ATS prevented restoration';
                            return success({
                              status: 'manual_fallback',
                              appliedActionIds: [action.actionId],
                              failedActionId: '6'.repeat(64),
                              reasonCode: 'stale_rollback_incomplete',
                              requiresRepreview: true,
                              validation: [],
                            });
                          }
                          globalThis.__jobifyApplicationField = action.value;
                          return success({
                            status: 'filled',
                            appliedActionIds: [action.actionId],
                            failedActionId: null,
                            reasonCode: null,
                            requiresRepreview: false,
                            validation: [],
                          });
                        case 'REPORT_RESULT':
                          globalThis.__jobifyReportKeys.push(message.idempotencyKey);
                          return { ok: false, error: 'bridge_unreachable' };
                        case 'UNDO':
                          globalThis.__jobifyApplicationField = '';
                          return success({ restored: 1, failed: 0, recorded: true });
                        default:
                          return { ok: false, error: 'unexpected_test_message' };
                      }
                    },
                  },
                  permissions: {
                    request: async () => true,
                    remove: async () => true,
                  },
                },
              });
            })();
            """
        )
        page.goto(panel_url)
        page.locator("#preview-button").click()
        page.locator("#approve-button").click()
        page.locator("#fill-button").click()

        page.locator("#audit-warning").wait_for(state="visible")
        assert page.locator("#result-summary").inner_text().startswith(
            "1 change filled."
        )
        assert "not recorded" in page.locator("#audit-warning").inner_text()
        assert "Undo remains available" in page.locator(
            "#audit-warning"
        ).inner_text()
        assert page.locator("#undo-button").is_visible()
        assert not page.locator("#fill-card").is_visible()
        assert page.evaluate("globalThis.__jobifyApplicationField") == (
            "Saved Given Name"
        )
        assert page.evaluate("globalThis.__jobifyApplyCount") == 1

        # Even a programmatic second click cannot replay APPLY after mutation.
        page.locator("#fill-button").evaluate("button => button.click()")
        assert page.evaluate("globalThis.__jobifyApplyCount") == 1
        first_keys = page.evaluate("globalThis.__jobifyReportKeys")
        assert len(first_keys) == 1
        page.locator("#retry-result-report-button").click()
        assert page.evaluate("globalThis.__jobifyReportKeys") == [
            first_keys[0],
            first_keys[0],
        ]
        page.locator("#undo-button").click()
        assert page.evaluate("globalThis.__jobifyApplicationField") == ""
        assert not page.locator("#retry-result-report-button").is_visible()
        assert "cannot be retried after Undo" in page.locator(
            "#audit-warning"
        ).inner_text()
        page.locator("#retry-result-report-button").evaluate(
            "button => button.click()"
        )
        assert page.evaluate("globalThis.__jobifyReportKeys") == [
            first_keys[0],
            first_keys[0],
        ]

        # The same reviewed metadata drives a prominent provenance warning for
        # an incomplete automatic rollback; no raw prior value is displayed.
        page.goto(f"{panel_url}?rollback=1")
        page.locator("#preview-button").click()
        page.locator("#approve-button").click()
        page.locator("#fill-button").click()
        page.locator("#rollback-warning").wait_for(state="visible")
        rollback_text = page.locator("#rollback-warning").inner_text()
        assert "Some fields may still be changed" in rollback_text
        assert "First Name" in rollback_text
        assert "Stopped safely" not in page.locator("#result-summary").inner_text()
        assert not page.locator("#undo-button").is_visible()
        assert not page.locator("#fill-card").is_visible()
        assert page.evaluate("globalThis.__jobifyApplicationField") == (
            "ATS prevented restoration"
        )

        page.goto(f"{panel_url}?restart=1")
        page.locator("#preview-button").click()
        page.locator("#approve-button").click()
        page.locator("#fill-button").click()
        page.locator("#repreview-button").wait_for(state="visible")
        assert "extension restarted" in page.locator(
            "#result-summary"
        ).inner_text().lower()
        assert not page.locator("#fill-card").is_visible()
        assert page.evaluate("globalThis.__jobifyApplyCount") == 0
        assert page.evaluate("globalThis.__jobifyApplicationField") == ""

        page.goto(f"{panel_url}?approval-restart=1")
        page.locator("#preview-button").click()
        page.locator("#approve-button").click()
        page.locator("#repreview-button").wait_for(state="visible")
        assert not page.locator("#preview-card").is_visible()
        assert not page.locator("#fill-card").is_visible()
        assert page.evaluate("globalThis.__jobifyApplyCount") == 0

        page.goto(f"{panel_url}?approval-retry=1")
        page.locator("#preview-button").click()
        page.locator("#approve-button").click()
        page.wait_for_function(
            "globalThis.__jobifyApprovalKeys.length === 1"
        )
        page.locator("#approve-button").click()
        page.locator("#fill-card").wait_for(state="visible")
        approval_keys = page.evaluate("globalThis.__jobifyApprovalKeys")
        assert approval_keys == [approval_keys[0], approval_keys[0]]
        # A definitively returned approval and a new preview release the key.
        page.locator("#preview-button").click()
        page.locator("#approve-button").click()
        page.locator("#fill-card").wait_for(state="visible")
        approval_keys = page.evaluate("globalThis.__jobifyApprovalKeys")
        assert len(approval_keys) == 3
        assert approval_keys[2] != approval_keys[0]
        assert unexpected == []
        browser.close()


def test_production_mv3_session_post_keeps_pairing_across_panel_reopen(
    tmp_path: Path,
):
    """Prove Chromium's extension-origin POST transport and durable local identity.

    Playwright cannot attach to Chromium's browser-chrome side-panel surface.
    This test therefore opens the shipped side-panel document as an extension
    page, verifies the compiled worker selects POST, and performs the identical
    authenticated fetch from that real extension origin. A unit test exercises
    the production runtime-message handler; the controlled headed canary covers
    the browser-chrome side-panel surface itself.
    """
    manifest = EXTENSION_DIST / "manifest.json"
    assert manifest.is_file(), "Run `npm run extension:build` before browser tests"
    assert BACKGROUND_DIST.is_file(), (
        "Run `npm run extension:build` before browser tests"
    )
    worker_source = BACKGROUND_DIST.read_text(encoding="utf-8")
    assert 'bridgeJson("/session", { method: "POST" })' in worker_source
    assert 'bridgeJson("/session", { method: "GET" })' not in worker_source

    mock_origin = "http://127.0.0.1:17656"
    session_url = f"{mock_origin}/api/extension/v2/session"
    installation_key = "jobify_installation_id_v1"
    pairing_key = "jobify_pairing_v1"
    access_token = "browser-canary-token"

    with playwright.sync_playwright() as runtime:
        context = _persistent_extension_context(
            runtime, tmp_path / "disposable-chromium-profile",
        )
        try:
            workers = context.service_workers
            worker = workers[0] if workers else context.wait_for_event(
                "serviceworker", timeout=10_000,
            )
            extension_id = worker.url.split("/")[2]
            extension_origin = f"chrome-extension://{extension_id}"
            panel_url = f"{extension_origin}/sidepanel/sidepanel.html"
            session_requests: list[dict[str, object]] = []
            unexpected_network: list[str] = []

            def route_extension_network(route):
                request = route.request
                if request.url.startswith(f"{extension_origin}/"):
                    route.continue_()
                    return
                if request.url == session_url:
                    session_requests.append({
                        "method": request.method,
                        "headers": request.all_headers(),
                    })
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=(
                            '{"bridge_enabled":true,"profile_ready":false}'
                        ),
                        headers={
                            "Access-Control-Allow-Origin": extension_origin,
                            "Access-Control-Allow-Headers": (
                                "authorization,content-type,x-jobify-protocol,"
                                "x-jobify-installation"
                            ),
                            "Access-Control-Allow-Methods": "POST,OPTIONS",
                            "Vary": "Origin",
                        },
                    )
                    return
                unexpected_network.append(request.url)
                route.abort()

            context.route("**/*", route_extension_network)

            first_panel = context.new_page()
            first_panel.goto(panel_url)
            installation_id = "11111111-1111-4111-8111-111111111111"
            pairing = {
                "origin": mock_origin,
                "installationId": installation_id,
                "pairingId": "browser-canary-pairing",
                "accessToken": access_token,
            }
            first_panel.evaluate(
                """
                ([installationKey, pairingKey, installationId, pairing]) =>
                  chrome.storage.local.set({
                    [installationKey]: installationId,
                    [pairingKey]: pairing,
                  })
                """,
                [installation_key, pairing_key, installation_id, pairing],
            )
            first_panel.close()

            second_panel = context.new_page()
            second_panel.goto(panel_url)
            stored_after_reopen = second_panel.evaluate(
                """
                ([installationKey, pairingKey]) =>
                  chrome.storage.local.get([installationKey, pairingKey])
                """,
                [installation_key, pairing_key],
            )
            assert stored_after_reopen[installation_key] == installation_id
            assert stored_after_reopen[pairing_key] == pairing

            session = second_panel.evaluate(
                """
                async ({ origin, pairingKey }) => {
                  const stored = await chrome.storage.local.get(pairingKey);
                  const pairing = stored[pairingKey];
                  const response = await fetch(
                    `${origin}/api/extension/v2/session`,
                    {
                      method: 'POST',
                      headers: {
                        Authorization: `Bearer ${pairing.accessToken}`,
                        'Content-Type': 'application/json',
                        'X-Jobify-Protocol': '2',
                        'X-Jobify-Installation': pairing.installationId,
                      },
                      credentials: 'omit',
                      cache: 'no-store',
                      redirect: 'error',
                      referrerPolicy: 'no-referrer',
                    },
                  );
                  return { status: response.status, body: await response.json() };
                }
                """,
                {"origin": mock_origin, "pairingKey": pairing_key},
            )
            assert session == {
                "status": 200,
                "body": {"bridge_enabled": True, "profile_ready": False},
            }
            assert len(session_requests) == 1
            request = session_requests[0]
            assert request["method"] == "POST"
            headers = request["headers"]
            assert isinstance(headers, dict)
            assert headers["origin"] == extension_origin
            assert headers["authorization"] == f"Bearer {access_token}"
            assert headers["x-jobify-installation"] == installation_id
            assert headers["x-jobify-protocol"] == "2"
            assert unexpected_network == []
        finally:
            context.close()


def test_real_chromium_sidepanel_recovers_active_tab_without_repairing():
    """Render the built panel through a transient active-tab loss and retry."""
    panel_script = SIDEPANEL_DIST / "sidepanel.js"
    assert panel_script.is_file(), "Run `npm run extension:build` before tests"
    panel_html = (SIDEPANEL_SOURCE / "sidepanel.html").read_text(
        encoding="utf-8",
    )
    panel_css = (SIDEPANEL_SOURCE / "sidepanel.css").read_text(
        encoding="utf-8",
    )
    panel_js = panel_script.read_text(encoding="utf-8")
    panel_url = "http://127.0.0.1:17657/sidepanel.html"

    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        page = browser.new_page()
        unexpected: list[str] = []

        def route_panel(route):
            if route.request.url.startswith(panel_url):
                route.fulfill(
                    status=200,
                    content_type="text/html",
                    body=panel_html,
                )
            elif route.request.url.endswith("/sidepanel.css"):
                route.fulfill(
                    status=200,
                    content_type="text/css",
                    body=panel_css,
                )
            elif route.request.url.endswith("/sidepanel.js"):
                route.fulfill(
                    status=200,
                    content_type="application/javascript",
                    body=panel_js,
                )
            else:
                unexpected.append(route.request.url)
                route.abort()

        page.route("**/*", route_panel)
        page.add_init_script(
            """
            (() => {
              const success = value => ({ ok: true, value });
              const target = {
                platform: 'greenhouse',
                sourceScope: 'fixture-board',
                sourceJobId: '12345',
                canonicalUrl:
                  'https://job-boards.greenhouse.io/fixture-board/jobs/12345',
              };
              globalThis.__jobifyPairingStateCalls = 0;
              globalThis.__jobifySessionCalls = 0;
              globalThis.__jobifyActiveTargetCalls = 0;
              Object.defineProperty(globalThis, 'chrome', {
                configurable: true,
                value: {
                  runtime: {
                    sendMessage: async message => {
                      if (message.type === 'GET_PAIRING_STATE') {
                        globalThis.__jobifyPairingStateCalls += 1;
                        return success({
                          paired: true,
                          origin: 'http://127.0.0.1:8000',
                          installationId: 'installation-1',
                          pairingId: 'pairing-1',
                          extensionVersion: '0.5.6',
                        });
                      }
                      if (message.type === 'GET_SESSION') {
                        globalThis.__jobifySessionCalls += 1;
                        return success({
                          bridge_enabled: true,
                          profile_ready: true,
                        });
                      }
                      if (message.type === 'GET_ACTIVE_TARGET') {
                        globalThis.__jobifyActiveTargetCalls += 1;
                        if (globalThis.__jobifyActiveTargetCalls <= 4) {
                          return { ok: false, error: 'active_tab_unavailable' };
                        }
                        return success({ tabId: 42, target });
                      }
                      return {
                        ok: false,
                        error: 'unexpected_test_message',
                      };
                    },
                  },
                  permissions: {
                    request: async () => true,
                    remove: async () => true,
                  },
                },
              });
            })();
            """
        )
        page.goto(panel_url)

        retry = page.locator("#refresh-target-button")
        retry.wait_for(state="visible")
        assert page.locator("#preview-button").is_disabled()
        assert "pairing is still saved" in page.locator(
            "#target-status",
        ).inner_text().lower()
        assert page.locator("#pairing-card").is_hidden()
        assert page.locator("#forget-button").is_visible()
        assert page.evaluate(
            "[__jobifyPairingStateCalls, __jobifySessionCalls, "
            "__jobifyActiveTargetCalls]",
        ) == [1, 1, 4]

        retry.click()
        page.wait_for_function(
            "globalThis.__jobifyActiveTargetCalls === 5 && "
            "document.querySelector('#preview-button').disabled === false"
        )
        assert not page.locator("#preview-button").is_disabled()
        assert retry.is_hidden()
        assert page.locator("#target-status").inner_text() == (
            "Greenhouse · fixture-board · job 12345"
        )
        assert page.evaluate(
            "[__jobifyPairingStateCalls, __jobifySessionCalls, "
            "__jobifyActiveTargetCalls]",
        ) == [1, 1, 5]
        assert unexpected == []
        browser.close()
