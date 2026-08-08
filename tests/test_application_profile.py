"""Phase 5.5 immutable application-profile tests."""

from __future__ import annotations

import sqlite3
import uuid

import pytest

from autofill.contracts import AutofillConflictError, AutofillValidationError
from autofill.countries import COUNTRIES, COUNTRY_CHOICES, COUNTRY_NAMES
from autofill.profile import (
    activate_profile_revision,
    create_profile_revision,
    get_profile_revision,
    get_profile_state,
    validate_profile_payload,
)
from core.migrations import migrate


NOW = "2026-08-06T10:00:00+00:00"


def _connection(tmp_path):
    path = tmp_path / "profile.db"
    migrate(path)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _facts(*, email="person@example.com"):
    return {
        "identity": {"first_name": "Asha", "last_name": "Rao"},
        "contact": {"email": email, "phone": "+919876543210", "country": "IN"},
        "links": {
            "linkedin": "https://www.linkedin.com/in/asha",
            "other": [{"label": "Writing", "url": "https://example.com/writing"}],
        },
        "employment": [{
            "id": str(uuid.uuid4()), "employer": "Example", "title": "Engineer",
            "start_date": "2024-01", "current": True,
        }],
    }


def _sensitive():
    return {"answers": [{
        "question": "Voluntary gender identity", "answer_type": "single_select",
        "value": "Prefer not to say", "category": "demographic",
        "source": "greenhouse", "source_scope": "example",
    }]}


def test_fresh_v6_has_empty_profile_state_and_no_fabricated_history(tmp_path):
    conn = _connection(tmp_path)
    state = get_profile_state(conn)
    assert state["revision"] == 0
    assert state["active_revision"] is None
    for table in (
        "application_profile_revisions", "application_documents", "autofill_sessions",
        "autofill_events", "application_submissions", "job_workflow_events",
    ):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_profile_revisions_are_canonical_immutable_and_sensitive_isolated(tmp_path):
    conn = _connection(tmp_path)
    created = create_profile_revision(
        conn, facts=_facts(), sensitive_facts=_sensitive(),
        expected_state_revision=0, now=NOW,
    )
    assert created["revision_number"] == 1
    assert created["sensitive_present"] is True
    assert "sensitive_facts" not in created
    active = get_profile_state(conn)
    assert active["revision"] == 1
    assert active["active_revision"]["id"] == created["id"]
    private = get_profile_revision(conn, created["id"], include_sensitive=True)
    assert private["sensitive_facts"]["answers"][0]["value"] == "Prefer not to say"
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute(
            "UPDATE application_profile_revisions SET facts_json='{}' WHERE id=?",
            (created["id"],),
        )


def test_normalized_profile_can_be_resubmitted_and_optimistic_revision_is_fenced(tmp_path):
    conn = _connection(tmp_path)
    first = create_profile_revision(
        conn, facts=_facts(), sensitive_facts=_sensitive(),
        expected_state_revision=0, now=NOW,
    )
    private = get_profile_revision(conn, first["id"], include_sensitive=True)
    normalized = validate_profile_payload(private["facts"], private["sensitive_facts"])
    second = create_profile_revision(
        conn, facts=normalized["facts"], sensitive_facts=normalized["sensitive_facts"],
        expected_state_revision=1, now="2026-08-06T10:01:00+00:00",
    )
    assert second["parent_revision_id"] == first["id"]
    with pytest.raises(AutofillConflictError, match="changed"):
        create_profile_revision(
            conn, facts=_facts(email="new@example.com"), expected_state_revision=1, now=NOW,
        )
    state = activate_profile_revision(
        conn, first["id"], expected_state_revision=2,
        now="2026-08-06T10:02:00+00:00",
    )
    assert state["active_revision_id"] == first["id"]
    assert state["revision"] == 3


@pytest.mark.parametrize("category", ["criminal_history", "salary_history", "other_sensitive"])
def test_explicit_sensitive_categories_are_accepted_without_inference(tmp_path, category):
    conn = _connection(tmp_path)
    sensitive = {"answers": [{
        "question": "User-entered sensitive question", "answer_type": "text",
        "value": "User-entered answer", "category": category,
    }]}
    revision = create_profile_revision(
        conn, facts={}, sensitive_facts=sensitive,
        expected_state_revision=0, now=NOW,
    )
    stored = get_profile_revision(conn, revision["id"], include_sensitive=True)
    assert stored["sensitive_facts"]["answers"][0]["category"] == category


def test_sensitive_answers_cannot_leak_into_ordinary_projection_and_attestations_are_rejected(tmp_path):
    conn = _connection(tmp_path)
    with pytest.raises(AutofillValidationError, match="explicitly sensitive"):
        create_profile_revision(
            conn,
            facts={"screening_answers": [{
                "question": "What is your gender?", "answer_type": "text", "value": "value",
            }]},
            expected_state_revision=0, now=NOW,
        )
    with pytest.raises(AutofillValidationError, match="prohibited"):
        create_profile_revision(
            conn, facts={}, sensitive_facts={"answers": [{
                "question": "I attest this is correct", "answer_type": "boolean",
                "value": True, "category": "legal_declaration",
            }]},
            expected_state_revision=0, now=NOW,
        )
    assert get_profile_state(conn)["revision"] == 0


@pytest.mark.parametrize(
    "question",
    [
        "I agree that the information above is true",
        "Applicant declaration",
        "Aadhaar number",
        "PAN card number",
        "Tax identification number",
        "National ID number",
    ],
)
def test_declarations_consents_and_identity_numbers_cannot_be_saved(tmp_path, question):
    conn = _connection(tmp_path)
    for projection in ("ordinary", "sensitive"):
        facts = {}
        sensitive_facts = None
        answer = {"question": question, "answer_type": "text", "value": "saved value"}
        if projection == "ordinary":
            facts = {"screening_answers": [answer]}
        else:
            sensitive_facts = {
                "answers": [{**answer, "category": "legal_declaration"}]
            }
        with pytest.raises(AutofillValidationError, match="prohibited"):
            create_profile_revision(
                conn, facts=facts, sensitive_facts=sensitive_facts,
                expected_state_revision=0, now=NOW,
            )


@pytest.mark.parametrize(
    "question",
    ["What is your age?", "What is your citizenship?", "Nationality"],
)
def test_age_citizenship_and_nationality_require_sensitive_storage(tmp_path, question):
    conn = _connection(tmp_path)
    with pytest.raises(AutofillValidationError, match="explicitly sensitive"):
        create_profile_revision(
            conn, facts={"screening_answers": [{
                "question": question, "answer_type": "text", "value": "saved value",
            }]}, expected_state_revision=0, now=NOW,
        )


@pytest.mark.parametrize(
    "question",
    [
        "What stage is your application?",
        "Which programming language do you prefer?",
        "Are you legally authorized to work in India?",
    ],
)
def test_sensitive_word_boundaries_do_not_reject_ordinary_factual_questions(tmp_path, question):
    conn = _connection(tmp_path)
    revision = create_profile_revision(
        conn, facts={"screening_answers": [{
            "question": question, "answer_type": "text", "value": "saved value",
        }]}, expected_state_revision=0, now=NOW,
    )
    assert revision["facts"]["screening_answers"][0]["question"] == question


def test_other_links_require_explicit_unique_names_and_public_https_urls(tmp_path):
    conn = _connection(tmp_path)
    revision = create_profile_revision(
        conn, facts=_facts(), expected_state_revision=0, now=NOW,
    )
    assert revision["facts"]["links"]["other"] == [
        {"label": "Writing", "url": "https://example.com/writing"}
    ]

    for invalid in (
        ["https://example.com"],
        [{"label": "Writing", "url": "http://example.com"}],
        [
            {"label": "Writing", "url": "https://example.com/one"},
            {"label": "writing", "url": "https://example.com/two"},
        ],
    ):
        facts = _facts()
        facts["links"]["other"] = invalid
        with pytest.raises(AutofillValidationError):
            create_profile_revision(
                conn, facts=facts, expected_state_revision=1, now=NOW,
            )


def test_country_catalog_is_complete_deterministic_and_independent_of_the_host():
    assert len(COUNTRIES) == 249
    assert tuple(code for code, _name in COUNTRIES) == tuple(sorted(COUNTRY_NAMES))
    assert COUNTRY_NAMES["IN"] == "India"
    assert COUNTRY_NAMES["US"] == "United States"
    assert COUNTRY_CHOICES == tuple(
        sorted(COUNTRIES, key=lambda item: (item[1].casefold(), item[0]))
    )


@pytest.mark.parametrize("field", ["country", "phone_country"])
@pytest.mark.parametrize("code", ["ZZ", "USA", "1N"])
def test_contact_country_fields_require_real_iso_alpha_2_codes(field, code):
    contact = {field: code}
    if field == "phone_country":
        contact["phone"] = "+919876543210"
    with pytest.raises(AutofillValidationError, match=rf"contact\.{field}"):
        validate_profile_payload({"contact": contact})


def test_phone_country_is_canonical_and_only_allowed_with_an_e164_phone():
    normalized = validate_profile_payload({
        "contact": {
            "phone": "+919876543210",
            "phone_country": "in",
        }
    })
    assert normalized["facts"]["contact"] == {
        "phone": "+919876543210",
        "phone_country": "IN",
    }

    with pytest.raises(AutofillValidationError, match="requires an E.164"):
        validate_profile_payload({"contact": {"phone_country": "IN"}})
    with pytest.raises(AutofillValidationError, match="E.164 format"):
        validate_profile_payload({
            "contact": {"phone": "9876543210", "phone_country": "IN"}
        })


def test_country_scoped_eligibility_is_canonical_and_country_sorted():
    normalized = validate_profile_payload({
        "contact": {"country": "in"},
        "eligibility": {
            "countries": [
                {"country": "us", "work_authorized": False},
                {
                    "country": "IN",
                    "work_authorized": True,
                    "sponsorship_required": False,
                },
            ]
        },
    })
    assert normalized["facts"]["contact"]["country"] == "IN"
    assert normalized["facts"]["eligibility"]["countries"] == [
        {
            "country": "IN",
            "work_authorized": True,
            "sponsorship_required": False,
        },
        {"country": "US", "work_authorized": False},
    ]


def test_country_scoped_eligibility_rejects_duplicates_and_incomplete_rows():
    with pytest.raises(AutofillValidationError, match="recognized ISO alpha-2"):
        validate_profile_payload({
            "eligibility": {"countries": [
                {"country": "ZZ", "work_authorized": True},
            ]}
        })
    with pytest.raises(AutofillValidationError, match="Duplicate eligibility country"):
        validate_profile_payload({
            "eligibility": {"countries": [
                {"country": "IN", "work_authorized": True},
                {"country": "in", "sponsorship_required": False},
            ]}
        })
    with pytest.raises(AutofillValidationError, match="must include"):
        validate_profile_payload({
            "eligibility": {"countries": [{"country": "IN"}]}
        })
    with pytest.raises(AutofillValidationError, match="must be boolean"):
        validate_profile_payload({
            "eligibility": {"countries": [
                {"country": "IN", "work_authorized": "yes"},
            ]}
        })


def test_legacy_global_eligibility_and_phone_round_trip_under_contract_v1(tmp_path):
    conn = _connection(tmp_path)
    legacy_facts = _facts()
    legacy_facts["eligibility"] = {
        "work_authorized": True,
        "sponsorship_required": False,
        "relocation": True,
        "travel": False,
    }
    revision = create_profile_revision(
        conn, facts=legacy_facts, expected_state_revision=0, now=NOW,
    )
    stored = get_profile_revision(conn, revision["id"], include_sensitive=True)
    assert stored["contract_version"] == 1
    assert stored["facts"]["contact"]["phone"] == "+919876543210"
    assert "phone_country" not in stored["facts"]["contact"]
    assert stored["facts"]["eligibility"] == legacy_facts["eligibility"]
    assert validate_profile_payload(
        stored["facts"], stored["sensitive_facts"]
    )["facts"] == stored["facts"]
