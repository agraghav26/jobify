"""End-to-end API contract tests for the local reviewed-autofill bridge."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
import re
import threading
import time
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from autofill.service import compute_form_fingerprint
from core.config import reset_settings_cache
from core.db import add_company, add_job, get_connection, init_db
from dashboard.deps import get_db


EXTENSION_ORIGIN = "chrome-extension://" + ("a" * 32)


@pytest.fixture
def autofill_client(tmp_path, monkeypatch):
    database = tmp_path / "autofill-api.db"
    documents = tmp_path / "private-documents"
    monkeypatch.setenv("AUTOFILL_BRIDGE_ENABLED", "true")
    monkeypatch.setenv("AUTOFILL_DASHBOARD_ORIGIN", "http://127.0.0.1:8000")
    monkeypatch.setenv("APPLICATION_DOCUMENTS_DIR", str(documents))
    reset_settings_cache()
    init_db(database)
    conn = get_connection(database)
    company_id = add_company(
        conn, name="API Contract Co", ats_platform="greenhouse",
        ats_slug="api-contract", is_watchlist=True,
    )
    job_id = add_job(
        conn,
        source="greenhouse",
        source_scope="api-contract",
        source_job_id="12345",
        title="API Engineer",
        company_id=company_id,
        job_url="https://boards.greenhouse.io/api-contract/jobs/12345",
        location="Remote",
    )
    conn.close()

    from dashboard.app import app

    def override_db():
        connection = get_connection(database)
        try:
            yield connection
        finally:
            connection.close()

    app.dependency_overrides[get_db] = override_db
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        yield client, database, documents, job_id
    app.dependency_overrides.clear()
    reset_settings_cache()


def _profile_payload(*, expected_revision: int, first_name: str = "Ada") -> dict:
    return {
        "expected_state_revision": expected_revision,
        "facts": {
            "identity": {"first_name": first_name, "last_name": "Lovelace"},
            "contact": {
                "email": "ada@example.test",
                "phone": "+919876543210",
                "phone_country": "IN",
                "city": "Bengaluru",
                "country": "IN",
            },
            "links": {
                "github": "https://github.com/ada",
                "other": [{
                    "label": "Writing",
                    "url": "https://ada.example.test/writing",
                }],
            },
            "eligibility": {
                "countries": [{
                    "country": "IN",
                    "work_authorized": True,
                    "sponsorship_required": False,
                }],
            },
            "availability": {"available_from": "2026-09-01"},
            "employment": [],
            "education": [],
            "skills": ["Python"],
            "certifications": [],
            "screening_answers": [{
                "question": "Are you willing to work remotely?",
                "answer_type": "boolean",
                "value": True,
                "source": "greenhouse",
                "source_scope": "api-contract",
            }],
        },
        "sensitive_facts": {
            "answers": [{
                "question": "Voluntary demographic declaration",
                "answer_type": "single_select",
                "value": "Decline to self-identify",
                "category": "demographic",
                "source": "greenhouse",
                "source_scope": "api-contract",
            }]
        },
        "document_defaults": {},
    }


def _resume_docx_bytes(lines: list[str]) -> bytes:
    import docx

    document = docx.Document()
    for line in lines:
        document.add_paragraph(line)
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


def _pair(client: TestClient) -> tuple[str, str, str]:
    attempt = client.post("/api/autofill/pairing-attempts")
    assert attempt.status_code == 201
    assert attempt.json()["code"].count(".") == 1
    installation_id = str(uuid.uuid4())
    exchange = client.post(
        "/api/extension/v2/pairings/exchange",
        headers={"Origin": EXTENSION_ORIGIN, "X-Jobify-Protocol": "2"},
        json={
            "code": attempt.json()["code"],
            "installation_id": installation_id,
            "extension_version": "0.5.6",
            "protocol_version": 2,
        },
    )
    assert exchange.status_code == 201, exchange.text
    body = exchange.json()
    assert body["origin"] == "http://127.0.0.1:8000"
    assert body["protocol_version"] == 2
    return body["pairing_id"], body["access_token"], installation_id


def _extension_headers(token: str, installation_id: str, **extra: str) -> dict[str, str]:
    return {
        "Origin": EXTENSION_ORIGIN,
        "Authorization": f"Bearer {token}",
        "X-Jobify-Protocol": "2",
        "X-Jobify-Installation": installation_id,
        **extra,
    }


def test_profile_sensitive_projection_and_second_revision(autofill_client):
    client, _database, _documents, _job_id = autofill_client
    first = client.post(
        "/api/application-profile/revisions", json=_profile_payload(expected_revision=0)
    )
    assert first.status_code == 201, first.text
    assert first.json()["revision_number"] == 1
    assert first.json()["sensitive_present"] is True
    assert "sensitive_facts" not in first.json()

    normal = client.get("/api/application-profile")
    assert normal.status_code == 200
    assert normal.json()["revision"] == 1
    assert "sensitive_facts" not in normal.json()["active_revision"]
    assert normal.json()["active_revision"]["facts"]["links"]["other"] == [{
        "label": "Writing", "url": "https://ada.example.test/writing"
    }]
    private = client.get("/api/application-profile?include_sensitive=true")
    assert private.json()["active_revision"]["sensitive_facts"]["answers"][0][
        "category"
    ] == "demographic"

    second_payload = _profile_payload(expected_revision=1, first_name="Augusta Ada")
    # A normalized revision contains derived question fingerprints; submitting
    # another approved revision must remain a valid round trip.
    second_payload["facts"]["screening_answers"] = normal.json()["active_revision"][
        "facts"
    ]["screening_answers"]
    second = client.post("/api/application-profile/revisions", json=second_payload)
    assert second.status_code == 201, second.text
    assert second.json()["revision_number"] == 2
    assert client.get("/api/application-profile").json()["revision"] == 2

    page = client.get("/application-profile", headers={"Accept": "text/html"})
    assert page.status_code == 200
    assert "Your application details" in page.text
    assert "Add employment" in page.text
    assert "Add education" in page.text
    assert "Optional details" in page.text
    assert "Compensation" in page.text
    assert "Writing | https://ada.example.test/writing" in page.text
    assert 'value="annual"' in page.text
    assert page.text.count("Save profile") == 1
    assert "Review changes" not in page.text
    assert "Start year and month" in page.text
    assert "existing YYYY-MM-DD values remain supported" in page.text
    assert "Approve &amp; save profile" not in page.text
    assert "Phone country/region" in page.text
    assert "Work eligibility" in page.text
    assert "Saved answers for employer questions (optional)" in page.text
    assert "Sensitive answers (optional)" in page.text
    assert "stay private on this computer" in page.text
    assert "Previous versions" in page.text
    for collapsed_label in (
        "Optional details", "Advanced", "Browser autofill", "Previous versions",
    ):
        assert re.search(
            rf"<details(?![^>]*\bopen\b)[^>]*>"
            rf"(?:(?!</details>).)*?{re.escape(collapsed_label)}",
            page.text,
            re.DOTALL,
        )
    assert "Contract v1" not in page.text
    assert "facts hash" not in page.text.lower()
    assert "AUTOFILL_BRIDGE_ENABLED" not in page.text
    assert "environment variable" not in page.text.lower()
    assert '"includeIndicatorStyles":false' in page.text


def test_managed_document_import_and_job_selection(autofill_client):
    client, database, documents, job_id = autofill_client
    profile = client.post(
        "/api/application-profile/revisions", json=_profile_payload(expected_revision=0)
    ).json()
    document = client.post(
        "/api/application-documents", json={"kind": "resume", "label": "General"}
    )
    assert document.status_code == 201
    pdf = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
    version = client.post(
        f"/api/application-documents/{document.json()['id']}/versions",
        files={"file": ("resume.pdf", pdf, "application/pdf")},
    )
    assert version.status_code == 201, version.text
    assert version.json()["sha256"]
    assert "storage_key" not in version.json()
    stored = list(Path(documents).iterdir())
    assert len(stored) == 1
    assert stored[0].name != "resume.pdf"

    inherited = client.get(f"/api/jobs/{job_id}/application-selection").json()
    selected = client.put(
        f"/api/jobs/{job_id}/application-selection",
        json={
            "profile_revision_id": profile["id"],
            "application_country": "in",
            "resume_document_version_id": version.json()["id"],
            "cover_letter_document_version_id": None,
            "expected_revision": inherited["revision"],
        },
    )
    assert selected.status_code == 200, selected.text
    assert selected.json()["resume_document_version_id"] == version.json()["id"]
    assert selected.json()["application_country"] == "IN"

    invalid_country = client.put(
        f"/api/jobs/{job_id}/application-selection",
        json={
            "profile_revision_id": profile["id"],
            "application_country": "ZZ",
            "resume_document_version_id": version.json()["id"],
            "cover_letter_document_version_id": None,
            "expected_revision": selected.json()["revision"],
        },
    )
    assert invalid_country.status_code == 422
    assert "recognized ISO alpha-2" in invalid_country.json()["detail"]

    compatible_update = client.put(
        f"/api/jobs/{job_id}/application-selection",
        json={
            "profile_revision_id": profile["id"],
            "resume_document_version_id": version.json()["id"],
            "cover_letter_document_version_id": None,
            "expected_revision": selected.json()["revision"],
        },
    )
    assert compatible_update.status_code == 200, compatible_update.text
    assert compatible_update.json()["application_country"] == "IN"

    cleared = client.put(
        f"/api/jobs/{job_id}/application-selection",
        json={
            "profile_revision_id": profile["id"],
            "application_country": None,
            "resume_document_version_id": version.json()["id"],
            "cover_letter_document_version_id": None,
            "expected_revision": compatible_update.json()["revision"],
        },
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["application_country"] is None
    assert cleared.json()["revision"] == compatible_update.json()["revision"] + 1
    conn = get_connection(database)
    assert conn.execute(
        "SELECT application_country FROM job_application_selections WHERE job_id=?",
        (job_id,),
    ).fetchone()[0] is None
    conn.close()

    restored = client.put(
        f"/api/jobs/{job_id}/application-selection",
        json={
            "profile_revision_id": profile["id"],
            "application_country": "IN",
            "resume_document_version_id": version.json()["id"],
            "cover_letter_document_version_id": None,
            "expected_revision": cleared.json()["revision"],
        },
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["application_country"] == "IN"

    second_pdf = b"%PDF-1.4\n1 0 obj\n<</Type/Catalog>>\nendobj\n%%EOF\n"
    second = client.post(
        f"/api/application-documents/{document.json()['id']}/versions",
        files={"file": ("resume-v2.pdf", second_pdf, "application/pdf")},
    )
    assert second.status_code == 201, second.text
    history = client.get(
        f"/api/application-documents/{document.json()['id']}/versions"
    )
    assert history.status_code == 200
    assert [item["version_number"] for item in history.json()["versions"]] == [2, 1]
    assert [item["id"] for item in history.json()["versions"]] == [
        second.json()["id"], version.json()["id"]
    ]
    listed = client.get("/api/application-documents").json()["documents"]
    assert [item["version_number"] for item in listed[0]["versions"]] == [2, 1]
    assert all("storage_key" not in item for item in listed[0]["versions"])

    # A new immutable version does not silently move a job's pinned selection.
    unchanged = client.get(f"/api/jobs/{job_id}/application-selection").json()
    assert unchanged["resume_document_version_id"] == version.json()["id"]
    assert unchanged["application_country"] == "IN"
    job_page = client.get(f"/jobs/{job_id}", headers={"Accept": "text/html"})
    assert job_page.status_code == 200
    assert f'value="{version.json()["id"]}" selected' in job_page.text
    assert f'value="{second.json()["id"]}"' in job_page.text
    assert '<option value="IN" selected>India (IN)</option>' in job_page.text
    profile_page = client.get("/application-profile", headers={"Accept": "text/html"})
    assert "2 versions" in profile_page.text
    assert "Upload update" in profile_page.text


def test_managed_resume_produces_transient_local_unapproved_suggestions(
    autofill_client,
):
    client, database, _documents, _job_id = autofill_client
    resume = client.post(
        "/api/application-documents", json={"kind": "resume", "label": "Parser"}
    ).json()
    content = _resume_docx_bytes([
        "Email: resume@example.test",
        "Phone: +91 98765 43210",
        "SKILLS",
        "Python, SQLite",
        "PRIVATE SUMMARY SENTENCE MUST NOT LEAK",
        "WORK EXPERIENCE",
        "Example Labs | Engineer | Bengaluru | 2022-01 | Present",
        "Eligibility: authorised; sponsorship not required",
    ])
    version = client.post(
        f"/api/application-documents/{resume['id']}/versions",
        files={
            "file": (
                "resume.docx",
                content,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert version.status_code == 201, version.text

    response = client.post(
        f"/api/application-documents/{resume['id']}/versions/"
        f"{version.json()['id']}/profile-suggestions"
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "ready"
    assert result["document_id"] == resume["id"]
    assert result["document_version_id"] == version.json()["id"]
    assert result["document_sha256"] == version.json()["sha256"]
    assert all(item["review_state"] == "unapproved" for item in result["suggestions"])
    paths = {item["field_path"] for item in result["suggestions"]}
    assert {"contact.email", "contact.phone", "skills", "employment"} <= paths
    assert not paths.intersection({
        "eligibility", "compensation", "screening_answers", "sensitive_facts"
    })
    assert "PRIVATE SUMMARY SENTENCE MUST NOT LEAK" not in response.text

    other = client.post(
        "/api/application-documents", json={"kind": "resume", "label": "Other"}
    ).json()
    mismatch = client.post(
        f"/api/application-documents/{other['id']}/versions/"
        f"{version.json()['id']}/profile-suggestions"
    )
    assert mismatch.status_code == 404

    conn = get_connection(database)
    assert conn.execute("SELECT COUNT(*) FROM application_profile_revisions").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM autofill_events").fetchone()[0] == 0
    conn.close()


def test_slow_document_import_does_not_block_asgi_event_loop(
    autofill_client, monkeypatch
):
    client, _database, _documents, _job_id = autofill_client
    document = client.post(
        "/api/application-documents", json={"kind": "resume", "label": "Slow"}
    ).json()
    pdf = b"%PDF-1.4\n1 0 obj\n<</Type/Catalog>>\nendobj\n%%EOF\n"

    import dashboard.api.application_profile as profile_api
    from dashboard.app import app

    real_import = profile_api.import_document_version
    import_started = threading.Event()

    def slow_import(*args, **kwargs):
        # Represent expensive inspection/hash/fsync/SQLite work.  A mistakenly
        # async route would hold the ASGI event loop for this whole interval.
        import_started.set()
        time.sleep(0.75)
        return real_import(*args, **kwargs)

    monkeypatch.setattr(profile_api, "import_document_version", slow_import)

    async def exercise():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000"
        ) as async_client:
            started = time.monotonic()
            upload = asyncio.create_task(async_client.post(
                f"/api/application-documents/{document['id']}/versions",
                files={"file": ("slow.pdf", pdf, "application/pdf")},
            ))
            observed = await asyncio.to_thread(import_started.wait, 1.0)
            assert observed, "Slow import did not start"
            profile = await async_client.get("/api/application-profile")
            responsive_in = time.monotonic() - started
            uploaded = await upload
            return profile, uploaded, responsive_in

    profile, uploaded, responsive_in = asyncio.run(exercise())
    assert profile.status_code == 200
    assert responsive_in < 0.5
    assert uploaded.status_code == 201, uploaded.text


def test_oversized_document_is_rejected_before_import(
    autofill_client, monkeypatch
):
    client, _database, _documents, _job_id = autofill_client
    monkeypatch.setenv("APPLICATION_DOCUMENT_MAX_BYTES", "1024")
    reset_settings_cache()
    document = client.post(
        "/api/application-documents", json={"kind": "resume", "label": "Too large"}
    ).json()
    response = client.post(
        f"/api/application-documents/{document['id']}/versions",
        files={"file": ("oversized.pdf", b"%PDF-" + (b"x" * 1024), "application/pdf")},
    )
    assert response.status_code == 413
    versions = client.get(
        f"/api/application-documents/{document['id']}/versions"
    ).json()["versions"]
    assert versions == []


def test_document_download_is_scoped_to_approved_action_and_pairing(autofill_client):
    client, _database, _documents, _job_id = autofill_client
    document = client.post(
        "/api/application-documents", json={"kind": "resume", "label": "Scoped"}
    ).json()
    pdf = b"%PDF-1.4\n1 0 obj\n<</Type/Catalog>>\nendobj\n%%EOF\n"
    version = client.post(
        f"/api/application-documents/{document['id']}/versions",
        files={"file": ("private-resume.pdf", pdf, "application/pdf")},
    ).json()
    profile_payload = _profile_payload(expected_revision=0)
    profile_payload["document_defaults"] = {"resume": version["id"]}
    assert client.post(
        "/api/application-profile/revisions", json=profile_payload
    ).status_code == 201
    _pairing_id, token, installation_id = _pair(client)
    headers = _extension_headers(token, installation_id)
    target = {
        "platform": "greenhouse",
        "source_scope": "api-contract",
        "source_job_id": "12345",
        "canonical_url": "https://boards.greenhouse.io/api-contract/jobs/12345",
    }
    inventory = {
        "fields": [{
            "field_id": "3" * 64,
            "semantic_key": "resume",
            "classification_hint": "ready",
            "control_type": "file",
            "label": "Resume",
            "required": True,
            "disabled": False,
            "readonly": False,
            "nonblank": False,
            "value_digest": "4" * 64,
            "option_digest": None,
            "options": [],
            "group_kind": None,
            "group_index": None,
        }],
        "structural_controls": [],
    }
    fingerprint = compute_form_fingerprint(
        target=target, adapter="greenhouse_v1", inventory=inventory
    )
    preview = client.post(
        "/api/extension/v2/previews",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "target": target,
            "adapter": "greenhouse_v1",
            "form_fingerprint": fingerprint,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "inventory": inventory,
        },
    ).json()
    action = preview["actions"][0]
    assert action["kind"] == "upload_document"

    document_url = (
        f"/api/extension/v2/previews/{preview['preview_id']}/document/resume"
    )
    assert client.post(document_url, headers=headers).status_code == 412
    approved = client.post(
        f"/api/extension/v2/previews/{preview['preview_id']}/approve",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "form_fingerprint": fingerprint,
            "plan_fingerprint": preview["plan_fingerprint"],
            "approved_action_ids": [action["action_id"]],
            "sensitive_action_ids": [],
        },
    ).json()
    download_headers = {
        **headers, "X-Jobify-Capability": approved["capability"]
    }
    missing_download_origin = dict(download_headers)
    missing_download_origin.pop("Origin")
    assert client.post(
        document_url, headers=missing_download_origin
    ).status_code == 403
    downloaded = client.post(document_url, headers=download_headers)
    assert downloaded.status_code == 200
    assert downloaded.content == pdf
    assert downloaded.headers["content-disposition"] == (
        'attachment; filename="jobify-resume.pdf"'
    )
    assert downloaded.headers["x-content-sha256"] == version["sha256"]
    assert "private-resume.pdf" not in downloaded.headers["content-disposition"]
    assert client.get(document_url, headers=download_headers).status_code == 200
    assert client.post(
        document_url.replace("/resume", "/cover_letter"),
        headers=download_headers,
    ).status_code == 404

    # A second authenticated installation cannot replay another pairing's
    # otherwise-valid capability against the preview ID.
    _other_id, other_token, other_installation = _pair(client)
    assert client.post(
        document_url,
        headers={
            **_extension_headers(other_token, other_installation),
            "X-Jobify-Capability": approved["capability"],
        },
    ).status_code == 404


def test_pair_preview_approve_result_confirm_and_revoke(autofill_client):
    client, database, _documents, job_id = autofill_client
    profile = client.post(
        "/api/application-profile/revisions", json=_profile_payload(expected_revision=0)
    )
    assert profile.status_code == 201
    manual_status = client.patch(
        f"/api/jobs/{job_id}/status", json={"status": "applied"}
    )
    assert manual_status.status_code == 409
    assert "personally submitted" in manual_status.json()["detail"]
    pairing_id, token, installation_id = _pair(client)
    headers = _extension_headers(token, installation_id)

    missing_protocol = dict(headers)
    missing_protocol.pop("X-Jobify-Protocol")
    assert client.post(
        "/api/extension/v2/session", headers=missing_protocol
    ).status_code == 426
    wrong_installation = dict(headers)
    wrong_installation["X-Jobify-Installation"] = str(uuid.uuid4())
    assert client.post(
        "/api/extension/v2/session", headers=wrong_installation
    ).status_code == 403

    session = client.post("/api/extension/v2/session", headers=headers)
    assert session.status_code == 200
    assert session.json() == {
        "pairing_id": pairing_id,
        "bridge_enabled": True,
        "profile_ready": True,
        "protocol_version": 2,
    }

    target = {
        "platform": "greenhouse",
        "source_scope": "api-contract",
        "source_job_id": "12345",
        "canonical_url": "https://boards.greenhouse.io/api-contract/jobs/12345",
    }
    inventory = {
        "fields": [{
            "field_id": "1" * 64,
            "semantic_key": "email",
            "classification_hint": "ready",
            "control_type": "email",
            "label": "Email",
            "required": True,
            "disabled": False,
            "readonly": False,
            "nonblank": False,
            "value_digest": "2" * 64,
            "option_digest": None,
            "options": [],
            "group_kind": None,
            "group_index": None,
        }],
        "structural_controls": [],
    }
    fingerprint = compute_form_fingerprint(
        target=target, adapter="greenhouse_v1", inventory=inventory
    )
    preview_key = str(uuid.uuid4())
    preview_request = {
        "target": target,
        "adapter": "greenhouse_v1",
        "form_fingerprint": fingerprint,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "inventory": inventory,
    }
    preview = client.post(
        "/api/extension/v2/previews",
        headers={**headers, "Idempotency-Key": preview_key},
        json=preview_request,
    )
    assert preview.status_code == 201, preview.text
    preview_body = preview.json()
    assert set(preview_body) == {
        "preview_id", "expires_at", "form_fingerprint", "plan_fingerprint",
        "profile_revision_id", "application_country", "mapping_contract_version",
        "job", "actions", "unresolved",
    }
    assert preview_body["application_country"] is None
    assert preview_body["mapping_contract_version"] == 2
    assert preview_body["job"]["id"] == job_id
    assert len(preview_body["actions"]) == 1
    action = preview_body["actions"][0]
    assert action["kind"] == "set_text"
    assert action["value"] == "ada@example.test"
    assert not any(key in action for key in ("selector", "click", "submit", "html"))
    rejected_extra = dict(preview_request)
    rejected_extra["raw_form_body"] = "must never be accepted"
    assert client.post(
        "/api/extension/v2/previews",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json=rejected_extra,
    ).status_code == 422
    replayed_preview = client.post(
        "/api/extension/v2/previews",
        headers={**headers, "Idempotency-Key": preview_key},
        json=preview_request,
    )
    assert replayed_preview.status_code == 201
    assert replayed_preview.json()["preview_id"] == preview_body["preview_id"]
    changed_preview = dict(preview_request)
    changed_preview["captured_at"] = (
        datetime.now(timezone.utc) + timedelta(seconds=1)
    ).isoformat()
    assert client.post(
        "/api/extension/v2/previews",
        headers={**headers, "Idempotency-Key": preview_key},
        json=changed_preview,
    ).status_code == 409

    approval_key = str(uuid.uuid4())
    approval_request = {
        "form_fingerprint": fingerprint,
        "plan_fingerprint": preview_body["plan_fingerprint"],
        "approved_action_ids": [action["action_id"]],
        "sensitive_action_ids": [],
    }
    approve = client.post(
        f"/api/extension/v2/previews/{preview_body['preview_id']}/approve",
        headers={**headers, "Idempotency-Key": approval_key},
        json=approval_request,
    )
    assert approve.status_code == 200, approve.text
    approved = approve.json()
    assert approved["approved_action_ids"] == [action["action_id"]]
    assert "actions" not in approved
    approval_replay = client.post(
        f"/api/extension/v2/previews/{preview_body['preview_id']}/approve",
        headers={**headers, "Idempotency-Key": approval_key},
        json=approval_request,
    )
    assert approval_replay.status_code == 200
    assert approval_replay.json()["approval_id"] == approved["approval_id"]
    approved = approval_replay.json()

    result_key = str(uuid.uuid4())
    result_request = {
        "approval_id": approved["approval_id"],
        "plan_fingerprint": preview_body["plan_fingerprint"],
        "status": "filled",
        "applied_action_ids": [action["action_id"]],
        "failed_action_id": None,
        "reason_code": None,
        "requires_repreview": False,
        "validation_count": 0,
    }
    result = client.post(
        f"/api/extension/v2/previews/{preview_body['preview_id']}/result",
        headers={
            **headers,
            "Idempotency-Key": result_key,
            "X-Jobify-Capability": approved["capability"],
        },
        json=result_request,
    )
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "filled"
    replayed_result = client.post(
        f"/api/extension/v2/previews/{preview_body['preview_id']}/result",
        headers={
            **headers,
            "Idempotency-Key": result_key,
            "X-Jobify-Capability": approved["capability"],
        },
        json=result_request,
    )
    assert replayed_result.status_code == 200
    assert replayed_result.json()["id"] == preview_body["preview_id"]

    undo_key = str(uuid.uuid4())
    undo_body = {
        "approval_id": approved["approval_id"],
        "restored_count": 0,
        "failed_count": 1,
    }
    undo = client.post(
        f"/api/extension/v2/previews/{preview_body['preview_id']}/undo",
        headers={**headers, "Idempotency-Key": undo_key},
        json=undo_body,
    )
    assert undo.status_code == 200, undo.text
    assert undo.json()["status"] == "manual_fallback"
    undo_replay = client.post(
        f"/api/extension/v2/previews/{preview_body['preview_id']}/undo",
        headers={**headers, "Idempotency-Key": undo_key},
        json=undo_body,
    )
    assert undo_replay.status_code == 200
    conflicting_undo = dict(undo_body)
    conflicting_undo["restored_count"] = 1
    conflicting_undo["failed_count"] = 0
    assert client.post(
        f"/api/extension/v2/previews/{preview_body['preview_id']}/undo",
        headers={**headers, "Idempotency-Key": undo_key},
        json=conflicting_undo,
    ).status_code == 409

    key = str(uuid.uuid4())
    confirm_body = {
        "job_id": job_id,
        "preview_id": preview_body["preview_id"],
        "approval_id": approved["approval_id"],
        "confirmed": True,
        "idempotency_key": key,
    }
    confirmed = client.post(
        "/api/extension/v2/applications/confirm",
        headers={**headers, "Idempotency-Key": key},
        json=confirm_body,
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["job_status"] == "applied"
    repeated = client.post(
        "/api/extension/v2/applications/confirm",
        headers={**headers, "Idempotency-Key": key},
        json=confirm_body,
    )
    assert repeated.status_code == 200
    assert repeated.json()["id"] == confirmed.json()["id"]
    assert repeated.json()["idempotent"] is True

    conn = get_connection(database)
    assert conn.execute("SELECT COUNT(*) FROM application_submissions").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM job_workflow_events").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM autofill_events").fetchone()[0] == 5
    conn.close()

    revoked = client.post(f"/api/autofill/pairings/{pairing_id}/revoke")
    assert revoked.status_code == 200
    assert client.post("/api/extension/v2/session", headers=headers).status_code == 401


def test_session_post_requires_exact_authentication_bindings(autofill_client):
    client, _database, _documents, _job_id = autofill_client
    pairing_id, token, installation_id = _pair(client)
    headers = _extension_headers(token, installation_id)
    path = "/api/extension/v2/session"

    accepted = client.post(path, headers=headers)
    assert accepted.status_code == 200
    assert accepted.json()["pairing_id"] == pairing_id
    assert accepted.headers["access-control-allow-origin"] == EXTENSION_ORIGIN

    missing_origin = dict(headers)
    missing_origin.pop("Origin")
    assert client.post(path, headers=missing_origin).status_code == 403

    null_origin = {**headers, "Origin": "null"}
    assert client.post(path, headers=null_origin).status_code == 403

    wrong_origin = {
        **headers,
        "Origin": "chrome-extension://" + ("b" * 32),
    }
    assert client.post(path, headers=wrong_origin).status_code == 401

    wrong_installation = {
        **headers,
        "X-Jobify-Installation": str(uuid.uuid4()),
    }
    assert client.post(path, headers=wrong_installation).status_code == 403

    missing_bearer = dict(headers)
    missing_bearer.pop("Authorization")
    assert client.post(path, headers=missing_bearer).status_code == 401

    wrong_protocol = {**headers, "X-Jobify-Protocol": "1"}
    assert client.post(path, headers=wrong_protocol).status_code == 426

    assert (
        client.post(path, headers={**headers, "Host": "evil.example"}).status_code
        == 400
    )

    # GET remains a strict compatibility probe; it never gains a missing-origin
    # exception for Chromium's request behavior.
    assert client.get(path, headers=headers).status_code == 200
    assert client.get(path, headers=missing_origin).status_code == 403


def test_bridge_preserves_incomplete_rollback_manual_fallback(autofill_client):
    client, database, _documents, _job_id = autofill_client
    assert client.post(
        "/api/application-profile/revisions",
        json=_profile_payload(expected_revision=0),
    ).status_code == 201
    _pairing_id, token, installation_id = _pair(client)
    headers = _extension_headers(token, installation_id)
    target = {
        "platform": "greenhouse",
        "source_scope": "api-contract",
        "source_job_id": "12345",
        "canonical_url": "https://boards.greenhouse.io/api-contract/jobs/12345",
    }
    fields = []
    for index, (semantic_key, label) in enumerate(
        (("first_name", "First name"), ("last_name", "Last name")), start=1
    ):
        fields.append({
            "field_id": str(index) * 64,
            "semantic_key": semantic_key,
            "classification_hint": "ready",
            "control_type": "text",
            "label": label,
            "required": True,
            "disabled": False,
            "readonly": False,
            "nonblank": False,
            "value_digest": str(index + 2) * 64,
            "option_digest": None,
            "options": [],
            "group_kind": None,
            "group_index": None,
        })
    inventory = {"fields": fields, "structural_controls": []}
    fingerprint = compute_form_fingerprint(
        target=target, adapter="greenhouse_v1", inventory=inventory
    )
    preview = client.post(
        "/api/extension/v2/previews",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "target": target,
            "adapter": "greenhouse_v1",
            "form_fingerprint": fingerprint,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "inventory": inventory,
        },
    )
    assert preview.status_code == 201, preview.text
    preview_body = preview.json()
    action_ids = [action["action_id"] for action in preview_body["actions"]]
    assert len(action_ids) == 2
    approval = client.post(
        f"/api/extension/v2/previews/{preview_body['preview_id']}/approve",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "form_fingerprint": fingerprint,
            "plan_fingerprint": preview_body["plan_fingerprint"],
            "approved_action_ids": action_ids,
            "sensitive_action_ids": [],
        },
    )
    assert approval.status_code == 200, approval.text
    approved = approval.json()
    result = client.post(
        f"/api/extension/v2/previews/{preview_body['preview_id']}/result",
        headers={
            **headers,
            "Idempotency-Key": str(uuid.uuid4()),
            "X-Jobify-Capability": approved["capability"],
        },
        json={
            "approval_id": approved["approval_id"],
            "plan_fingerprint": preview_body["plan_fingerprint"],
            "status": "manual_fallback",
            "applied_action_ids": [action_ids[0]],
            "failed_action_id": action_ids[1],
            "reason_code": "stale_rollback_incomplete",
            "requires_repreview": True,
            "validation_count": 0,
        },
    )
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "manual_fallback"
    assert result.json()["reason_code"] == "stale_rollback_incomplete"
    assert result.json()["requires_repreview"] is True
    conn = get_connection(database)
    stored = conn.execute(
        "SELECT status, reason_code, requires_repreview FROM autofill_sessions"
    ).fetchone()
    assert tuple(stored) == ("manual_fallback", "stale_rollback_incomplete", 1)
    conn.close()


def test_bridge_disabled_and_wrong_origin_fail_closed(tmp_path, monkeypatch):
    database = tmp_path / "disabled.db"
    monkeypatch.setenv("AUTOFILL_BRIDGE_ENABLED", "false")
    reset_settings_cache()
    init_db(database)
    from dashboard.app import app

    def override_db():
        conn = get_connection(database)
        try:
            yield conn
        finally:
            conn.close()

    app.dependency_overrides[get_db] = override_db
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        assert client.post("/api/autofill/pairing-attempts").status_code == 503
        assert client.post(
            "/api/extension/v2/pairings/exchange",
            headers={"Origin": "https://evil.example"},
            json={
                "code": "not-a-code",
                "installation_id": str(uuid.uuid4()),
                "extension_version": "0.5.6",
                "protocol_version": 2,
            },
        ).status_code == 403
    app.dependency_overrides.clear()
