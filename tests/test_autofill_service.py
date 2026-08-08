"""Durable preview, approval, capability, result and undo tests."""

from __future__ import annotations

import hashlib
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from autofill.contracts import (
    AutofillAuthenticationError,
    AutofillStaleError,
    canonical_hash,
)
from autofill.documents import create_document, import_document_version
from autofill.mapping import build_preview, normalize_field_text
from autofill.pairing import create_pairing_attempt, exchange_pairing_code
from autofill.profile import create_profile_revision, set_job_application_selection
from autofill.service import (
    approve_autofill_preview,
    compute_form_fingerprint,
    create_autofill_preview,
    read_preview_document,
    record_autofill_result,
    record_autofill_undo,
)
from core.migrations import migrate


NOW = "2026-08-06T10:00:00+00:00"
ORIGIN = "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
TARGET = {
    "platform": "greenhouse",
    "source_scope": "acme",
    "source_job_id": "123",
    "canonical_url": "https://boards.greenhouse.io/acme/jobs/123",
}
PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"


def test_cross_language_plan_fingerprint_contract_includes_country_and_mapping_version():
    payload = {
        "formFingerprint": "a" * 64,
        "profileRevisionId": "revision-1",
        "applicationCountry": "IN",
        "mappingContractVersion": 2,
        "documentHashes": ["b" * 64, "c" * 64],
        "actionIds": ["first", "second"],
    }
    assert canonical_hash(payload) == (
        "d59cd727e1da8ec1ac3ad20aa7f679bff69f6c93ead6d0386ec827bc87639851"
    )


def _field(
    index: int,
    semantic: str | None,
    label: str,
    *,
    control="text",
    hint="ready",
    nonblank=False,
    options=None,
    group_kind=None,
    group_index=None,
):
    options = options or []
    return {
        "field_id": hashlib.sha256(f"field-{index}".encode()).hexdigest(),
        "semantic_key": semantic,
        "classification_hint": hint,
        "control_type": control,
        "label": label,
        "required": False,
        "disabled": False,
        "readonly": False,
        "nonblank": nonblank,
        "value_digest": hashlib.sha256(f"value-{index}".encode()).hexdigest(),
        "option_digest": hashlib.sha256(f"options-{index}".encode()).hexdigest() if options else None,
        "options": options,
        "group_kind": group_kind,
        "group_index": group_index,
    }


def _option(seed: str, label: str) -> dict[str, str]:
    return {
        "value_hash": hashlib.sha256(f"option-{seed}".encode()).hexdigest(),
        "label": label,
    }


def _setup(tmp_path, *, defaults=None):
    path = tmp_path / "autofill.db"
    migrate(path)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    company = conn.execute(
        """INSERT INTO companies(name,ats_platform,ats_slug,created_at,updated_at)
           VALUES ('Acme','greenhouse','acme',?,?)""",
        (NOW, NOW),
    ).lastrowid
    job_id = conn.execute(
        """INSERT INTO jobs(
               source,source_scope,source_job_id,identity_method,title,company_id,
               job_url,discovered_date,created_at,updated_at
           ) VALUES ('greenhouse','acme','123','native_id','Engineer',?,?,?,?,?)""",
        (company, TARGET["canonical_url"], NOW, NOW, NOW),
    ).lastrowid
    employment_id = str(uuid.uuid4())
    facts = {
        "identity": {"first_name": "Asha", "last_name": "Rao"},
        "contact": {"email": "asha@example.com"},
        "screening_answers": [{
            "question": "Are you willing to travel?", "answer_type": "boolean",
            "value": True, "source": "greenhouse", "source_scope": "acme",
        }],
        "employment": [{
            "id": employment_id, "employer": "Example", "title": "Senior Engineer",
            "start_date": "2024-01", "current": True,
        }],
    }
    sensitive = {"answers": [{
        "question": "Gender", "answer_type": "text", "value": "Prefer not to say",
        "category": "demographic", "source": "greenhouse", "source_scope": "acme",
    }]}
    profile = create_profile_revision(
        conn, facts=facts, sensitive_facts=sensitive, expected_state_revision=0,
        document_defaults=defaults, now=NOW,
    )
    attempt = create_pairing_attempt(conn, now=NOW)
    exchange = exchange_pairing_code(
        conn, code=attempt["pairing_code"],
        installation_id="11111111-1111-4111-8111-111111111111",
        extension_origin=ORIGIN, extension_version="0.5.6", now=NOW,
    )
    return conn, int(job_id), profile, exchange["token"]


def _preview(conn, token, inventory, *, key="preview-key-1", now=NOW):
    fingerprint = compute_form_fingerprint(
        target=TARGET, adapter="greenhouse_v1", inventory=inventory
    )
    result = create_autofill_preview(
        conn, bearer_token=token, extension_origin=ORIGIN, target=TARGET,
        adapter="greenhouse_v1", form_fingerprint=fingerprint, captured_at=now,
        inventory=inventory, idempotency_key=key, now=now,
    )
    return result


def test_preview_is_privacy_preserving_fail_closed_and_idempotent(tmp_path):
    conn, _job_id, _profile, token = _setup(tmp_path)
    sensitive_semantic = "sensitive:" + normalize_field_text("Gender")
    inventory = {"fields": [
        _field(1, "first_name", "First name"),
        _field(2, "employment.title", "Job title", group_kind="employment", group_index=0),
        _field(3, sensitive_semantic, "Gender", hint="sensitive"),
        _field(4, "first_name", "Password", hint="ready"),
        _field(5, "screening:" + "0" * 64, "I attest this is true", hint="review"),
    ], "structural_controls": []}
    preview = _preview(conn, token, inventory)
    assert {action["kind"] for action in preview["actions"]} == {"set_text"}
    assert {action["semantic_key"] for action in preview["actions"]} == {
        "first_name", "employment.title", sensitive_semantic,
    }
    unresolved = {item["label"]: item for item in preview["unresolved"]}
    assert unresolved["Password"]["reason_code"] == "prohibited_field"
    assert unresolved["I attest this is true"]["reason_code"] == "prohibited_field"
    replay = _preview(conn, token, inventory)
    assert replay["preview_id"] == preview["preview_id"]
    assert conn.execute("SELECT COUNT(*) FROM autofill_sessions").fetchone()[0] == 1
    session_text = " ".join(
        str(value) for value in conn.execute(
            "SELECT * FROM autofill_sessions WHERE id=?", (preview["preview_id"],)
        ).fetchone()
    )
    assert "asha@example.com" not in session_text
    assert "Prefer not to say" not in session_text


def test_select_preview_exposes_exact_review_label_and_rejects_duplicate_labels(tmp_path):
    conn, _job_id, _profile, token = _setup(tmp_path)
    sensitive_semantic = "sensitive:" + normalize_field_text("Gender")
    screening_semantic = "screening:" + hashlib.sha256(
        normalize_field_text("Are you willing to travel?").encode()
    ).hexdigest()
    inventory = {"fields": [
        _field(
            1, "employment.current", "Currently employed here?", control="select-one",
            options=[_option("yes-current", "Yes"), _option("no-current", "No")],
            group_kind="employment", group_index=0,
        ),
        _field(
            2, screening_semantic, "Are you willing to travel?", control="select-one",
            hint="review", options=[_option("yes", "Yes"), _option("no", "No")],
        ),
        _field(
            3, sensitive_semantic, "Gender", control="select-one", hint="sensitive",
            options=[
                _option("woman", "Woman"),
                _option("decline", "Prefer not to say"),
            ],
        ),
        _field(
            4, "employment.current", "Current role duplicate", control="select-one",
            options=[_option("yes-a", "Yes"), _option("yes-b", " YES ")],
            group_kind="employment", group_index=0,
        ),
    ], "structural_controls": []}

    preview = _preview(conn, token, inventory, key="select-label-preview")
    actions = {action["semantic_key"]: action for action in preview["actions"]}
    # There are two current-role fields, but the duplicate-label field is
    # deliberately unresolved, leaving the unique action in this dictionary.
    assert actions["employment.current"]["option_display_label"] == "yes"
    assert actions[screening_semantic]["option_display_label"] == "yes"
    assert actions[sensitive_semantic]["option_display_label"] == "prefer not to say"
    assert actions[screening_semantic]["classification"] == "review"
    assert actions[sensitive_semantic]["classification"] == "sensitive"
    assert all("option_value" not in action for action in preview["actions"])
    duplicate = next(
        item for item in preview["unresolved"]
        if item["label"] == "Current role duplicate"
    )
    assert duplicate["reason_code"] == "saved_value_not_in_options"


def test_server_rejects_hostile_ready_hints_for_legal_identity_and_sensitive_fields(tmp_path):
    conn, _job_id, _profile, token = _setup(tmp_path)
    labels = {
        "I agree that the information above is true": ("unsupported", "prohibited_field"),
        "Aadhaar number": ("unsupported", "prohibited_field"),
        "PAN card number": ("unsupported", "prohibited_field"),
        "Tax identification number": ("unsupported", "prohibited_field"),
        "National ID number": ("unsupported", "prohibited_field"),
        "What is your age?": ("sensitive", "sensitive_answer_missing"),
        "What is your citizenship?": ("sensitive", "sensitive_answer_missing"),
        "Nationality": ("sensitive", "sensitive_answer_missing"),
    }
    inventory = {
        "fields": [
            _field(index, "first_name", label, hint="ready")
            for index, label in enumerate(labels, start=1)
        ],
        "structural_controls": [],
    }
    preview = _preview(conn, token, inventory, key="hostile-hints-preview")
    assert preview["actions"] == []
    unresolved = {item["label"]: item for item in preview["unresolved"]}
    for label, (classification, reason) in labels.items():
        assert unresolved[label]["classification"] == classification
        assert unresolved[label]["reason_code"] == reason


def test_concurrent_identical_preview_requests_materialize_once(tmp_path):
    conn, _job_id, _profile, token = _setup(tmp_path)
    db_path = conn.execute("PRAGMA database_list").fetchone()[2]
    inventory = {"fields": [_field(1, "first_name", "First name")], "structural_controls": []}
    fingerprint = compute_form_fingerprint(
        target=TARGET, adapter="greenhouse_v1", inventory=inventory
    )

    def request_preview(_index):
        worker = sqlite3.connect(db_path, isolation_level=None, timeout=5)
        worker.row_factory = sqlite3.Row
        worker.execute("PRAGMA foreign_keys=ON")
        worker.execute("PRAGMA busy_timeout=5000")
        try:
            return create_autofill_preview(
                worker, bearer_token=token, extension_origin=ORIGIN, target=TARGET,
                adapter="greenhouse_v1", form_fingerprint=fingerprint, captured_at=NOW,
                inventory=inventory, idempotency_key="concurrent-preview-key", now=NOW,
            )["preview_id"]
        finally:
            worker.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(request_preview, range(2)))
    assert len(set(ids)) == 1
    assert conn.execute("SELECT COUNT(*) FROM autofill_sessions").fetchone()[0] == 1


def test_approval_result_validation_and_undo_are_bound_and_idempotent(tmp_path):
    conn, _job_id, _profile, token = _setup(tmp_path)
    sensitive_semantic = "sensitive:" + normalize_field_text("Gender")
    inventory = {"fields": [
        _field(1, "first_name", "First name"),
        _field(2, sensitive_semantic, "Gender", hint="sensitive"),
    ], "structural_controls": []}
    preview = _preview(conn, token, inventory)
    action_ids = [action["action_id"] for action in preview["actions"]]
    sensitive_ids = [
        action["action_id"] for action in preview["actions"]
        if action["classification"] == "sensitive"
    ]
    approval = approve_autofill_preview(
        conn, bearer_token=token, extension_origin=ORIGIN,
        session_id=preview["preview_id"], form_fingerprint=preview["form_fingerprint"],
        plan_fingerprint=preview["plan_fingerprint"], approved_action_ids=action_ids,
        sensitive_action_ids=sensitive_ids, idempotency_key="approval-key-1", now=NOW,
    )
    replay = approve_autofill_preview(
        conn, bearer_token=token, extension_origin=ORIGIN,
        session_id=preview["preview_id"], form_fingerprint=preview["form_fingerprint"],
        plan_fingerprint=preview["plan_fingerprint"], approved_action_ids=action_ids,
        sensitive_action_ids=sensitive_ids, idempotency_key="approval-key-1", now=NOW,
    )
    assert replay["approval_id"] == approval["approval_id"]
    assert replay["capability"] != approval["capability"]
    result = record_autofill_result(
        conn, bearer_token=token, extension_origin=ORIGIN,
        session_id=preview["preview_id"], approval_id=approval["approval_id"],
        capability=replay["capability"], plan_fingerprint=preview["plan_fingerprint"],
        status="filled", applied_action_ids=action_ids, validation_count=1,
        idempotency_key="result-key-1", now=NOW,
    )
    assert result["status"] == "filled"
    assert not any(key.endswith("_hash") for key in result)
    replay_result = record_autofill_result(
        conn, bearer_token=token, extension_origin=ORIGIN,
        session_id=preview["preview_id"], approval_id=approval["approval_id"],
        capability=replay["capability"], plan_fingerprint=preview["plan_fingerprint"],
        status="filled", applied_action_ids=action_ids, validation_count=1,
        idempotency_key="result-key-1", now=NOW,
    )
    assert replay_result["status"] == "filled"
    undone = record_autofill_undo(
        conn, bearer_token=token, extension_origin=ORIGIN,
        session_id=preview["preview_id"], approval_id=approval["approval_id"],
        idempotency_key="undo-key-1", restored_count=len(action_ids), failed_count=0,
        now=NOW,
    )
    assert undone["status"] == "undone"
    events = [row[0] for row in conn.execute(
        "SELECT event_kind FROM autofill_events WHERE session_id=? ORDER BY id",
        (preview["preview_id"],),
    )]
    assert events.count("validation") == 1
    assert events.count("undo") == 1


def test_manual_fallback_with_repreview_preserves_outcome_and_reason(tmp_path):
    conn, _job_id, _profile, token = _setup(tmp_path)
    inventory = {
        "fields": [
            _field(1, "first_name", "First name"),
            _field(2, "last_name", "Last name"),
        ],
        "structural_controls": [],
    }
    preview = _preview(conn, token, inventory, key="rollback-preview-key")
    action_ids = [action["action_id"] for action in preview["actions"]]
    approval = approve_autofill_preview(
        conn,
        bearer_token=token,
        extension_origin=ORIGIN,
        session_id=preview["preview_id"],
        form_fingerprint=preview["form_fingerprint"],
        plan_fingerprint=preview["plan_fingerprint"],
        approved_action_ids=action_ids,
        sensitive_action_ids=[],
        idempotency_key="rollback-approval-key",
        now=NOW,
    )

    result = record_autofill_result(
        conn,
        bearer_token=token,
        extension_origin=ORIGIN,
        session_id=preview["preview_id"],
        approval_id=approval["approval_id"],
        capability=approval["capability"],
        plan_fingerprint=preview["plan_fingerprint"],
        status="manual_fallback",
        applied_action_ids=[action_ids[0]],
        failed_action_id=action_ids[1],
        reason_code="stale_rollback_incomplete",
        requires_repreview=True,
        idempotency_key="rollback-result-key",
        now=NOW,
    )

    assert result["status"] == "manual_fallback"
    assert result["reason_code"] == "stale_rollback_incomplete"
    assert result["requires_repreview"] is True
    event = conn.execute(
        """SELECT event_kind, reason_code FROM autofill_events
           WHERE session_id=? ORDER BY id DESC LIMIT 1""",
        (preview["preview_id"],),
    ).fetchone()
    assert tuple(event) == ("manual_fallback", "stale_rollback_incomplete")


def test_structural_actions_are_separate_and_profile_change_stales_approval(tmp_path):
    conn, _job_id, _profile, token = _setup(tmp_path)
    state = conn.execute("SELECT active_revision_id FROM application_profile_state").fetchone()[0]
    private = conn.execute(
        "SELECT facts_json FROM application_profile_revisions WHERE id=?", (state,)
    ).fetchone()[0]
    import json
    facts = json.loads(private)
    facts["employment"].append({
        "id": str(uuid.uuid4()), "employer": "Second", "title": "Engineer",
        "start_date": "2022-01", "end_date": "2023-12", "current": False,
    })
    create_profile_revision(conn, facts=facts, expected_state_revision=1, now=NOW)
    inventory = {"fields": [
        _field(1, "employment.employer", "Company", group_kind="employment", group_index=0),
    ], "structural_controls": [{
        "action": "add_employment_section",
        "control_id": "add-employment",
        "label": "add another position",
    }]}
    preview = _preview(conn, token, inventory)
    assert [action["kind"] for action in preview["actions"]] == ["add_employment_section"]
    # A newer approved profile invalidates rather than silently changing this plan.
    create_profile_revision(
        conn, facts={"identity": {"first_name": "Changed", "last_name": "Name"}},
        expected_state_revision=2, now=NOW,
    )
    with pytest.raises(AutofillStaleError):
        approve_autofill_preview(
            conn, bearer_token=token, extension_origin=ORIGIN,
            session_id=preview["preview_id"], form_fingerprint=preview["form_fingerprint"],
            plan_fingerprint=preview["plan_fingerprint"],
            approved_action_ids=[preview["actions"][0]["action_id"]],
            sensitive_action_ids=[], idempotency_key="approval-key-2", now=NOW,
        )


def test_dynamic_group_mapping_and_formatted_saved_name_are_exact(tmp_path):
    conn, _job_id, _profile, token = _setup(tmp_path)
    inventory = {"fields": [
        _field(1, "full_name", "Full name"),
        _field(2, "employment.employer", "Employer", group_kind="employment", group_index=0),
        _field(3, "employment.title", "Job title", group_kind="employment", group_index=0),
        _field(4, "employment.description", "Description", hint="review", group_kind="employment", group_index=0),
        _field(5, "education.degree", "Degree", group_kind="education", group_index=0),
    ], "structural_controls": []}
    preview = _preview(conn, token, inventory)
    actions = {action["semantic_key"]: action for action in preview["actions"]}
    assert actions["full_name"]["value"] == "Asha Rao"
    assert actions["employment.employer"]["value"] == "Example"
    assert actions["employment.title"]["value"] == "Senior Engineer"
    unresolved = {item["field_id"]: item for item in preview["unresolved"]}
    assert unresolved[_field(4, "employment.description", "Description")["field_id"]]["classification"] == "missing"
    assert unresolved[_field(5, "education.degree", "Degree")["field_id"]]["reason_code"] == "dynamic_entry_missing"


def test_document_capability_serves_only_an_approved_upload_action(tmp_path):
    path = tmp_path / "docs-preview.db"
    migrate(path)
    seed = sqlite3.connect(path, isolation_level=None)
    seed.row_factory = sqlite3.Row
    storage = tmp_path / "private"
    resume = create_document(seed, kind="resume", label="Resume", now=NOW)
    resume_v = import_document_version(
        seed, storage_dir=storage, document_id=resume["id"], filename="resume.pdf",
        content=PDF, now=NOW,
    )
    cover = create_document(seed, kind="cover_letter", label="Cover", now=NOW)
    cover_v = import_document_version(
        seed, storage_dir=storage, document_id=cover["id"], filename="cover.pdf",
        content=PDF, now=NOW,
    )
    seed.close()
    # Reuse setup against a separately created database is intentionally avoided;
    # seed the standard fixture inline after the managed documents exist.
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    company = conn.execute(
        "INSERT INTO companies(name,created_at,updated_at) VALUES ('Acme',?,?)", (NOW, NOW)
    ).lastrowid
    conn.execute(
        """INSERT INTO jobs(source,source_scope,source_job_id,identity_method,title,company_id,
                            job_url,discovered_date,created_at,updated_at)
           VALUES ('greenhouse','acme','123','native_id','Engineer',?,?,?,?,?)""",
        (company, TARGET["canonical_url"], NOW, NOW, NOW),
    )
    create_profile_revision(
        conn, facts={"identity": {"first_name": "Asha", "last_name": "Rao"}},
        expected_state_revision=0,
        document_defaults={"resume": resume_v["id"], "cover_letter": cover_v["id"]},
        now=NOW,
    )
    attempt = create_pairing_attempt(conn, now=NOW)
    token = exchange_pairing_code(
        conn, code=attempt["pairing_code"],
        installation_id="11111111-1111-4111-8111-111111111111",
        extension_origin=ORIGIN, extension_version="0.5.6", now=NOW,
    )["token"]
    inventory = {"fields": [
        _field(1, "resume", "Resume", control="file"),
        _field(2, "cover_letter", "Cover letter", control="file"),
    ], "structural_controls": []}
    preview = _preview(conn, token, inventory)
    resume_action = next(action for action in preview["actions"] if action["document_kind"] == "resume")
    approval = approve_autofill_preview(
        conn, bearer_token=token, extension_origin=ORIGIN,
        session_id=preview["preview_id"], form_fingerprint=preview["form_fingerprint"],
        plan_fingerprint=preview["plan_fingerprint"],
        approved_action_ids=[resume_action["action_id"]], sensitive_action_ids=[],
        idempotency_key="approval-doc-1", now=NOW,
    )
    metadata, content = read_preview_document(
        conn, storage_dir=storage, session_id=preview["preview_id"], kind="resume",
        capability=approval["capability"],
        bearer_token=token, extension_origin=ORIGIN,
        now=NOW,
    )
    assert metadata["id"] == resume_v["id"] and content == PDF
    with pytest.raises(AutofillAuthenticationError, match="not approved"):
        read_preview_document(
            conn, storage_dir=storage, session_id=preview["preview_id"], kind="cover_letter",
            capability=approval["capability"],
            bearer_token=token, extension_origin=ORIGIN,
            now=NOW,
        )


def test_country_scoped_eligibility_requires_exact_job_country_and_stales_on_change(
    tmp_path,
):
    conn, job_id, _profile, token = _setup(tmp_path)
    profile = create_profile_revision(
        conn,
        expected_state_revision=1,
        facts={
            "identity": {"first_name": "Asha", "last_name": "Rao"},
            "eligibility": {
                "countries": [{
                    "country": "IN",
                    "work_authorized": True,
                    "sponsorship_required": False,
                }],
                # Retained legacy values are deliberately the opposite. They
                # must never cross the explicit application-country fence.
                "work_authorized": False,
                "sponsorship_required": True,
            },
        },
        now=NOW,
    )
    yes_no = [_option("yes", "Yes"), _option("no", "No")]
    protected_label = "Please describe your authorization to work in France"
    inventory = {
        "fields": [
            _field(
                50, "work_authorization",
                "Are you legally authorized to work in this country?",
                control="select-one", hint="review", options=yes_no,
            ),
            _field(
                51, "sponsorship:IN",
                "Will you require visa sponsorship to work in India?",
                control="select-one", hint="review", options=yes_no,
            ),
            _field(
                52, "work_authorization:US",
                "Are you authorized to work in the United States?",
                control="select-one", hint="review", options=yes_no,
            ),
            _field(
                53,
                "screening:" + hashlib.sha256(
                    normalize_field_text(protected_label).encode()
                ).hexdigest(),
                protected_label,
                hint="review",
            ),
            _field(
                54,
                "work_authorization",
                "Are you authorized to work in the U.S.?",
                control="select-one", hint="review", options=yes_no,
            ),
            _field(
                55,
                "work_authorization",
                "Are you authorized to work in the US?",
                control="select-one", hint="review", options=yes_no,
            ),
            _field(
                56,
                "work_authorization",
                "Explain your authorization to work in France",
                hint="review",
            ),
            _field(
                57,
                "work_authorization",
                "Please specify your India work authorization",
                control="select-one", hint="review", options=yes_no,
            ),
            _field(
                58,
                "sponsorship",
                "Please describe your India visa sponsorship",
                control="select-one", hint="review", options=yes_no,
            ),
        ],
        "structural_controls": [],
    }

    missing_country = _preview(
        conn, token, inventory, key="country-required-preview"
    )
    assert missing_country["actions"] == []
    assert {
        item["reason_code"] for item in missing_country["unresolved"]
    } >= {
        "application_country_required",
        "eligibility_question_requires_country_scope",
    }

    selection = set_job_application_selection(
        conn,
        job_id,
        profile_revision_id=profile["id"],
        application_country="in",
        expected_revision=0,
        now=NOW,
    )
    assert selection["application_country"] == "IN"

    preview = _preview(conn, token, inventory, key="country-preview")

    actions = {action["semantic_key"]: action for action in preview["actions"]}
    assert actions["work_authorization"]["option_display_label"] == "yes"
    assert actions["sponsorship:IN"]["option_display_label"] == "no"
    assert all(action["classification"] == "review" for action in actions.values())
    unresolved = {item["label"]: item for item in preview["unresolved"]}
    assert unresolved["Are you authorized to work in the United States?"][
        "reason_code"
    ] == "application_country_mismatch"
    assert unresolved["Are you authorized to work in the U.S.?"][
        "reason_code"
    ] == "application_country_mismatch"
    assert unresolved["Are you authorized to work in the US?"][
        "reason_code"
    ] == "eligibility_question_requires_country_scope"
    assert unresolved["Explain your authorization to work in France"][
        "reason_code"
    ] == "eligibility_control_unsupported"
    assert unresolved["Please specify your India work authorization"][
        "reason_code"
    ] == "eligibility_question_requires_country_scope"
    assert unresolved["Please describe your India visa sponsorship"][
        "reason_code"
    ] == "eligibility_question_requires_country_scope"
    assert unresolved[protected_label]["reason_code"] == (
        "eligibility_question_requires_country_scope"
    )
    session = conn.execute(
        """SELECT application_country, default_action_ids_json
           FROM autofill_sessions WHERE id=?""",
        (preview["preview_id"],),
    ).fetchone()
    assert session[0] == "IN"
    assert session[1] == "[]"

    changed = set_job_application_selection(
        conn,
        job_id,
        profile_revision_id=profile["id"],
        application_country="US",
        expected_revision=selection["revision"],
        now=NOW,
    )
    assert changed["application_country"] == "US"
    with pytest.raises(AutofillStaleError):
        approve_autofill_preview(
            conn,
            bearer_token=token,
            extension_origin=ORIGIN,
            session_id=preview["preview_id"],
            form_fingerprint=preview["form_fingerprint"],
            plan_fingerprint=preview["plan_fingerprint"],
            approved_action_ids=[],
            sensitive_action_ids=[],
            idempotency_key="stale-country-approval",
            now=NOW,
        )


def test_mapping_contract_fences_pre_v6_preview_and_capability(tmp_path):
    conn, _job_id, _profile, token = _setup(tmp_path)
    inventory = {
        "fields": [_field(49, "email", "Email", control="email")],
        "structural_controls": [],
    }
    preview = _preview(conn, token, inventory, key="mapping-preview")
    action = preview["actions"][0]
    conn.execute(
        "UPDATE autofill_sessions SET mapping_contract_version=NULL WHERE id=?",
        (preview["preview_id"],),
    )
    with pytest.raises(AutofillStaleError, match="mapping contract changed"):
        approve_autofill_preview(
            conn,
            bearer_token=token,
            extension_origin=ORIGIN,
            session_id=preview["preview_id"],
            form_fingerprint=preview["form_fingerprint"],
            plan_fingerprint=preview["plan_fingerprint"],
            approved_action_ids=[action["action_id"]],
            sensitive_action_ids=[],
            idempotency_key="mapping-approval",
            now=NOW,
        )

    current = _preview(conn, token, inventory, key="mapping-capability")
    current_action = current["actions"][0]
    approval = approve_autofill_preview(
        conn,
        bearer_token=token,
        extension_origin=ORIGIN,
        session_id=current["preview_id"],
        form_fingerprint=current["form_fingerprint"],
        plan_fingerprint=current["plan_fingerprint"],
        approved_action_ids=[current_action["action_id"]],
        sensitive_action_ids=[],
        idempotency_key="mapping-current-approval",
        now=NOW,
    )
    conn.execute(
        "UPDATE autofill_sessions SET mapping_contract_version=NULL WHERE id=?",
        (current["preview_id"],),
    )
    with pytest.raises(AutofillStaleError, match="capability is invalid"):
        record_autofill_result(
            conn,
            bearer_token=token,
            extension_origin=ORIGIN,
            session_id=current["preview_id"],
            approval_id=approval["approval_id"],
            capability=approval["capability"],
            plan_fingerprint=current["plan_fingerprint"],
            status="filled",
            applied_action_ids=[current_action["action_id"]],
            idempotency_key="mapping-current-result",
            now=NOW,
        )


def test_phone_split_uses_saved_region_and_exact_form_calling_code_options(tmp_path):
    conn, _job_id, _profile, token = _setup(tmp_path)
    create_profile_revision(
        conn,
        expected_state_revision=1,
        facts={
            "identity": {"first_name": "Asha", "last_name": "Rao"},
            "contact": {
                "phone": "+919876543210",
                "phone_country": "IN",
                "country": "IN",
            },
        },
        now=NOW,
    )
    inventory = {
        "fields": [
            _field(60, "phone", "Phone", control="tel"),
            _field(
                61, "phone_country", "Phone country code",
                control="select-one",
                options=[
                    _option("us-code", "United States (+1)"),
                    _option("in-code", "India (+91)"),
                ],
            ),
            _field(62, "phone_national_number", "National phone number", control="tel"),
            _field(
                63, "country", "Country of residence", control="select-one",
                options=[_option("us-country", "United States"), _option("in-country", "India")],
            ),
        ],
        "structural_controls": [],
    }

    preview = _preview(conn, token, inventory, key="phone-split-preview")

    actions = {action["semantic_key"]: action for action in preview["actions"]}
    assert actions["phone"]["value"] == "+919876543210"
    assert actions["phone_country"]["option_display_label"] == "india +91"
    assert actions["phone_national_number"]["value"] == "9876543210"
    assert actions["country"]["option_display_label"] == "india"


def test_phone_split_rejects_a_differently_named_country_with_shared_prefix(tmp_path):
    conn, _job_id, _profile, token = _setup(tmp_path)
    create_profile_revision(
        conn,
        expected_state_revision=1,
        facts={
            "contact": {
                "phone": "+14165551234",
                "phone_country": "CA",
            },
        },
        now=NOW,
    )
    inventory = {
        "fields": [
            _field(
                70,
                "phone_country",
                "Phone country code",
                control="select-one",
                options=[_option("us-code", "United States (+1)")],
            ),
            _field(
                71,
                "phone_national_number",
                "National phone number",
                control="tel",
            ),
        ],
        "structural_controls": [],
    }

    preview = _preview(conn, token, inventory, key="shared-prefix-preview")

    assert preview["actions"] == []
    unresolved = {item["label"]: item for item in preview["unresolved"]}
    assert unresolved["Phone country code"]["reason_code"] == (
        "saved_value_not_in_options"
    )
    assert unresolved["National phone number"]["reason_code"] == (
        "phone_split_unresolved"
    )


@pytest.mark.parametrize(
    ("country_field_changes", "national_field_changes", "extra_country", "option_label"),
    [
        ({}, {}, False, "+91"),
        ({"nonblank": True}, {}, False, "India (+91)"),
        ({"disabled": True}, {}, False, "India (+91)"),
        ({"readonly": True}, {}, False, "India (+91)"),
        ({}, {"nonblank": True}, False, "India (+91)"),
        ({}, {"disabled": True}, False, "India (+91)"),
        ({}, {}, True, "India (+91)"),
        ({}, {}, False, "India (+9198)"),
    ],
)
def test_phone_split_requires_one_blank_editable_named_pair(
    country_field_changes, national_field_changes, extra_country, option_label,
):
    country_field = _field(
        80,
        "phone_country",
        "Phone country code",
        control="select-one",
        options=[_option("country-code", option_label)],
    )
    country_field.update(country_field_changes)
    national_field = _field(
        81, "phone_national_number", "National phone number", control="tel",
    )
    national_field.update(national_field_changes)
    fields = [country_field, national_field]
    if extra_country:
        fields.append(_field(
            82,
            "phone_country",
            "Alternate phone country code",
            control="select-one",
            options=[_option("alternate-code", "India (+91)")],
        ))

    result = build_preview(
        facts={"contact": {"phone": "+919876543210", "phone_country": "IN"}},
        sensitive_facts={},
        inventory={"fields": fields, "structural_controls": []},
        source="greenhouse",
        source_scope="acme",
    )

    assert result["actions"] == []


def test_country_controls_require_exact_identity_and_preserve_representation():
    result = build_preview(
        facts={"contact": {"country": "GE"}},
        sensitive_facts={},
        inventory={
            "fields": [
                _field(
                    90,
                    "country_name",
                    "Country of residence",
                    control="select-one",
                    options=[_option(
                        "south-georgia", "South Georgia & the South Sandwich Islands",
                    )],
                ),
                _field(91, "country", "Country code"),
                _field(92, "country_name", "Country name"),
            ],
            "structural_controls": [],
        },
        source="greenhouse",
        source_scope="acme",
    )

    actions = {action["semantic_key"]: action for action in result["actions"]}
    assert actions["country"]["value"] == "GE"
    assert actions["country_name"]["value"] == "Georgia"
    unresolved = {item["label"]: item for item in result["unresolved"]}
    assert unresolved["Country of residence"]["reason_code"] == (
        "saved_value_not_in_options"
    )

    territory_result = build_preview(
        facts={"contact": {"country": "US"}},
        sensitive_facts={},
        inventory={
            "fields": [
                _field(
                    95,
                    "country",
                    "Country of residence",
                    control="select-one",
                    options=[_option(
                        "minor-outlying",
                        "United States Minor Outlying Islands",
                    )],
                ),
            ],
            "structural_controls": [],
        },
        source="greenhouse",
        source_scope="acme",
    )
    assert territory_result["actions"] == []
    assert territory_result["unresolved"][0]["reason_code"] == (
        "saved_value_not_in_options"
    )


def test_phone_country_option_rejects_overlapping_country_names():
    result = build_preview(
        facts={"contact": {"phone": "+447700900123", "phone_country": "GB"}},
        sensitive_facts={},
        inventory={
            "fields": [
                _field(
                    93,
                    "phone_country",
                    "Phone country code",
                    control="select-one",
                    options=[_option(
                        "virgin-islands", "Virgin Islands (UK) (+44)",
                    )],
                ),
                _field(
                    94, "phone_national_number", "National phone number", control="tel",
                ),
            ],
            "structural_controls": [],
        },
        source="greenhouse",
        source_scope="acme",
    )
    assert result["actions"] == []

    territory_result = build_preview(
        facts={"contact": {"phone": "+12025550123", "phone_country": "US"}},
        sensitive_facts={},
        inventory={
            "fields": [
                _field(
                    96,
                    "phone_country",
                    "Phone country code",
                    control="select-one",
                    options=[_option(
                        "minor-outlying-code",
                        "United States Minor Outlying Islands (+1)",
                    )],
                ),
                _field(
                    97, "phone_national_number", "National phone number", control="tel",
                ),
            ],
            "structural_controls": [],
        },
        source="greenhouse",
        source_scope="acme",
    )
    assert territory_result["actions"] == []


def test_eligibility_country_names_must_match_the_entire_country_slot():
    yes_no = [_option("yes", "Yes"), _option("no", "No")]
    result = build_preview(
        facts={
            "eligibility": {
                "countries": [{
                    "country": "US",
                    "work_authorized": True,
                    "sponsorship_required": False,
                }],
            },
        },
        sensitive_facts={},
        inventory={
            "fields": [
                _field(
                    98,
                    "work_authorization",
                    "Are you authorized to work in the United States Minor "
                    "Outlying Islands?",
                    control="select-one",
                    hint="review",
                    options=yes_no,
                ),
            ],
            "structural_controls": [],
        },
        source="greenhouse",
        source_scope="acme",
        application_country="US",
    )
    assert result["actions"] == []
    assert result["unresolved"][0]["reason_code"] == (
        "application_country_mismatch"
    )
