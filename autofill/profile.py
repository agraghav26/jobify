"""Immutable, user-approved application-profile revisions."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from typing import Any, Iterator, Mapping
from urllib.parse import urlsplit

from core.ats_contracts import ATSContractError, normalize_board_id

from .countries import COUNTRY_CODES, normalize_country_code
from .contracts import (
    AutofillConflictError,
    AutofillNotFoundError,
    AutofillValidationError,
    bounded_mapping,
    canonical_hash,
    canonical_json,
    row_dict,
    utc_iso,
    validate_uuid,
)
from .field_safety import classify_field_safety


_ROOT_SECTIONS = frozenset({
    "identity", "contact", "links", "eligibility", "availability",
    "compensation", "employment", "education", "skills", "certifications",
    "screening_answers",
})
_SECTION_KEYS = {
    "identity": frozenset({"first_name", "middle_name", "last_name", "preferred_name"}),
    "contact": frozenset({
        "email", "phone", "address_line1", "address_line2", "city", "region",
        "postal_code", "country", "phone_country",
    }),
    "links": frozenset({"linkedin", "github", "portfolio", "other"}),
    "eligibility": frozenset({
        "work_authorized", "sponsorship_required", "relocation", "travel", "countries",
    }),
    "availability": frozenset({"available_from", "notice_period"}),
    "compensation": frozenset({"currency", "period", "minimum", "maximum"}),
}
_ELIGIBILITY_COUNTRY_KEYS = frozenset({
    "country", "work_authorized", "sponsorship_required",
})
_EMPLOYMENT_KEYS = frozenset({
    "id", "employer", "title", "location", "start_date", "end_date", "current",
})
_EDUCATION_KEYS = frozenset({
    "id", "institution", "degree", "field_of_study", "location", "start_date",
    "end_date", "gpa",
})
_CERTIFICATION_KEYS = frozenset({"id", "name", "issuer", "issued_date", "expires_date"})
_ANSWER_KEYS = frozenset({
    "question", "question_fingerprint", "answer_type", "value", "source", "source_scope"
})
_SENSITIVE_ROOT_KEYS = frozenset({"answers"})
_SENSITIVE_ANSWER_KEYS = frozenset({
    "question", "question_fingerprint", "answer_type", "value", "source", "source_scope", "category",
})
_ANSWER_TYPES = frozenset({"text", "boolean", "single_select", "multi_select", "number", "date"})
_SENSITIVE_CATEGORIES = frozenset({
    "demographic", "legal_declaration", "disability", "veteran",
    "criminal_history", "salary_history", "other_sensitive",
})
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_PHONE_RE = re.compile(r"^\+[1-9][0-9]{7,14}$")
_MONTH_OR_DATE_RE = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?$")
@contextmanager
def _transaction(conn: sqlite3.Connection) -> Iterator[None]:
    nested = conn.in_transaction
    if not nested:
        conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if not nested:
            conn.rollback()
        raise
    else:
        if not nested:
            conn.commit()


def _text(value: object, *, field: str, maximum: int = 2000, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise AutofillValidationError(f"{field} is required")
        return None
    if not isinstance(value, str):
        raise AutofillValidationError(f"{field} must be text")
    cleaned = " ".join(value.split())
    if _CONTROL_RE.search(value) or len(cleaned) > maximum or (required and not cleaned):
        raise AutofillValidationError(f"{field} is invalid")
    return cleaned or None


def _simple_value(value: object, *, field: str) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        if isinstance(value, float) and (value != value or value in {float("inf"), float("-inf")}):
            raise AutofillValidationError(f"{field} must be finite")
        return value
    return _text(value, field=field)


def _normalize_object(value: object, allowed: frozenset[str], section: str) -> dict[str, Any]:
    mapping = bounded_mapping(value, name=section, max_bytes=16384)
    unknown = set(mapping) - allowed
    if unknown:
        raise AutofillValidationError(f"Unsupported {section} fields: {', '.join(sorted(unknown))}")
    return {
        key: _simple_value(mapping[key], field=f"{section}.{key}")
        for key in sorted(mapping)
    }


def _country_code(value: object, *, field: str) -> str:
    cleaned = _text(value, field=field, maximum=2, required=True)
    try:
        return normalize_country_code(cleaned)
    except ValueError as exc:
        raise AutofillValidationError(
            f"{field} must be a recognized ISO alpha-2 code"
        ) from exc


def _normalize_eligibility(value: object) -> dict[str, Any]:
    mapping = bounded_mapping(value, name="eligibility", max_bytes=16384)
    unknown = set(mapping) - _SECTION_KEYS["eligibility"]
    if unknown:
        raise AutofillValidationError(
            f"Unsupported eligibility fields: {', '.join(sorted(unknown))}"
        )

    result: dict[str, Any] = {}
    for key in sorted(set(mapping) - {"countries"}):
        field = f"eligibility.{key}"
        field_value = mapping[key]
        if field_value is not None and not isinstance(field_value, bool):
            raise AutofillValidationError(f"{field} must be boolean")
        result[key] = field_value

    if "countries" not in mapping:
        return result
    raw_countries = mapping["countries"]
    if not isinstance(raw_countries, list) or len(raw_countries) > len(COUNTRY_CODES):
        raise AutofillValidationError(
            "eligibility.countries must be a list of at most "
            f"{len(COUNTRY_CODES)} entries"
        )
    countries: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    for index, raw in enumerate(raw_countries):
        field = f"eligibility.countries[{index}]"
        row = bounded_mapping(raw, name=field, max_bytes=1024)
        unknown_row_keys = set(row) - _ELIGIBILITY_COUNTRY_KEYS
        if unknown_row_keys:
            raise AutofillValidationError(
                f"Unsupported {field} fields: {', '.join(sorted(unknown_row_keys))}"
            )
        code = _country_code(row.get("country"), field=f"{field}.country")
        if code in seen_codes:
            raise AutofillValidationError(
                f"Duplicate eligibility country: {code}"
            )
        seen_codes.add(code)
        normalized_row: dict[str, Any] = {"country": code}
        has_declaration = False
        for key in ("work_authorized", "sponsorship_required"):
            if key not in row:
                continue
            if not isinstance(row[key], bool):
                raise AutofillValidationError(f"{field}.{key} must be boolean")
            normalized_row[key] = row[key]
            has_declaration = True
        if not has_declaration:
            raise AutofillValidationError(
                f"{field} must include work_authorized or sponsorship_required"
            )
        countries.append(normalized_row)
    result["countries"] = sorted(countries, key=lambda row: row["country"])
    return result


def _normalize_date(value: object, field: str) -> str | None:
    cleaned = _text(value, field=field, maximum=10)
    if cleaned is not None and not _MONTH_OR_DATE_RE.fullmatch(cleaned):
        raise AutofillValidationError(f"{field} must be YYYY-MM or YYYY-MM-DD")
    return cleaned


def _normalize_id(value: object, field: str) -> str:
    return validate_uuid(str(value or ""), field=field)


def _normalize_sequence(
    value: object,
    *,
    section: str,
    keys: frozenset[str],
    required_key: str,
) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) > 100:
        raise AutofillValidationError(f"{section} must be a list of at most 100 entries")
    result: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(value):
        mapping = bounded_mapping(raw, name=f"{section}[{index}]", max_bytes=8192)
        unknown = set(mapping) - keys
        if unknown:
            raise AutofillValidationError(
                f"Unsupported {section} fields: {', '.join(sorted(unknown))}"
            )
        entry_id = _normalize_id(mapping.get("id"), f"{section}[{index}].id")
        if entry_id in seen_ids:
            raise AutofillValidationError(f"Duplicate {section} entry ID")
        seen_ids.add(entry_id)
        entry: dict[str, Any] = {"id": entry_id}
        for key in sorted(keys - {"id"}):
            if key not in mapping:
                continue
            field = f"{section}[{index}].{key}"
            if key in {"start_date", "end_date", "issued_date", "expires_date"}:
                entry[key] = _normalize_date(mapping[key], field)
            elif key == "current":
                if not isinstance(mapping[key], bool):
                    raise AutofillValidationError(f"{field} must be boolean")
                entry[key] = mapping[key]
            else:
                entry[key] = _simple_value(mapping[key], field=field)
        if not entry.get(required_key):
            raise AutofillValidationError(f"{section}[{index}].{required_key} is required")
        if entry.get("current") and entry.get("end_date"):
            raise AutofillValidationError(f"Current {section} entries cannot have an end date")
        result.append(entry)
    return result


def _normalize_answer_value(answer_type: str, value: object, field: str) -> Any:
    if answer_type == "boolean":
        if not isinstance(value, bool):
            raise AutofillValidationError(f"{field} must be boolean")
        return value
    if answer_type == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise AutofillValidationError(f"{field} must be numeric")
        return value
    if answer_type == "multi_select":
        if not isinstance(value, list) or not (1 <= len(value) <= 50):
            raise AutofillValidationError(f"{field} must be a non-empty list")
        return [_text(item, field=field, maximum=500, required=True) for item in value]
    if answer_type == "date":
        return _normalize_date(value, field)
    return _text(value, field=field, maximum=2000, required=True)


def _normalize_answers(value: object, *, sensitive: bool) -> list[dict[str, Any]]:
    section = "sensitive_facts.answers" if sensitive else "screening_answers"
    if not isinstance(value, list) or len(value) > 200:
        raise AutofillValidationError(f"{section} must be a list of at most 200 entries")
    keys = _SENSITIVE_ANSWER_KEYS if sensitive else _ANSWER_KEYS
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, str | None, str | None]] = set()
    for index, raw in enumerate(value):
        mapping = bounded_mapping(raw, name=f"{section}[{index}]", max_bytes=8192)
        unknown = set(mapping) - keys
        if unknown:
            raise AutofillValidationError(f"Unsupported {section} fields")
        question = _text(
            mapping.get("question"), field=f"{section}[{index}].question",
            maximum=1000, required=True,
        )
        normalized_question = " ".join(question.casefold().split())
        safety = classify_field_safety(question)
        if safety == "prohibited":
            raise AutofillValidationError(
                f"{section}[{index}] is a prohibited credential, signature, attestation, or consent field"
            )
        if not sensitive and safety == "sensitive":
            raise AutofillValidationError(
                f"{section}[{index}] must be stored as an explicitly sensitive answer"
            )
        answer_type = str(mapping.get("answer_type") or "").strip().lower()
        if answer_type not in _ANSWER_TYPES:
            raise AutofillValidationError(f"{section}[{index}].answer_type is invalid")
        source = _text(mapping.get("source"), field=f"{section}[{index}].source", maximum=20)
        if source is not None and source not in {"greenhouse", "lever"}:
            raise AutofillValidationError(f"{section}[{index}].source is invalid")
        scope = _text(mapping.get("source_scope"), field=f"{section}[{index}].source_scope", maximum=100)
        if scope is not None and source is None:
            raise AutofillValidationError(f"{section}[{index}].source is required with source_scope")
        if scope is not None:
            try:
                scope = normalize_board_id(scope)
            except ATSContractError as exc:
                raise AutofillValidationError(f"{section}[{index}].source_scope is invalid") from exc
        key = (normalized_question, source, scope)
        if key in seen:
            raise AutofillValidationError(f"Duplicate {section} question")
        seen.add(key)
        answer = {
            "question": question,
            "question_fingerprint": canonical_hash(key),
            "answer_type": answer_type,
            "value": _normalize_answer_value(answer_type, mapping.get("value"), f"{section}[{index}].value"),
            "source": source,
            "source_scope": scope,
        }
        if sensitive:
            category = str(mapping.get("category") or "").strip().lower()
            if category not in _SENSITIVE_CATEGORIES:
                raise AutofillValidationError(f"{section}[{index}].category is invalid")
            answer["category"] = category
        result.append(answer)
    return result


def _validate_special_fields(facts: dict[str, Any]) -> None:
    for section in ("identity", "contact"):
        for key, value in facts.get(section, {}).items():
            if value is not None and not isinstance(value, str):
                raise AutofillValidationError(f"{section}.{key} must be text")
    contact = facts.get("contact", {})
    if contact.get("email") and not _EMAIL_RE.fullmatch(contact["email"]):
        raise AutofillValidationError("contact.email is invalid")
    if contact.get("phone") and not _PHONE_RE.fullmatch(contact["phone"]):
        raise AutofillValidationError("contact.phone must use E.164 format")
    if contact.get("country"):
        contact["country"] = _country_code(
            contact["country"], field="contact.country"
        )
    if contact.get("phone_country"):
        contact["phone_country"] = _country_code(
            contact["phone_country"], field="contact.phone_country"
        )
        if not contact.get("phone"):
            raise AutofillValidationError(
                "contact.phone_country requires an E.164 contact.phone"
            )
    for key, url in facts.get("links", {}).items():
        values = [item["url"] for item in url] if key == "other" else [url]
        for item in values:
            if item is None:
                continue
            parsed = urlsplit(item)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                raise AutofillValidationError(f"links.{key} must be a public HTTPS URL")
    availability = facts.get("availability", {})
    if availability.get("available_from") is not None:
        availability["available_from"] = _normalize_date(
            availability["available_from"], "availability.available_from"
        )
    if availability.get("notice_period") is not None and not isinstance(
        availability["notice_period"], str
    ):
        raise AutofillValidationError("availability.notice_period must be text")
    compensation = facts.get("compensation", {})
    minimum, maximum = compensation.get("minimum"), compensation.get("maximum")
    for value in (minimum, maximum):
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0):
            raise AutofillValidationError("Compensation values must be non-negative numbers")
    if minimum is not None and maximum is not None and minimum > maximum:
        raise AutofillValidationError("Compensation minimum cannot exceed maximum")
    currency = compensation.get("currency")
    if currency is not None:
        if not isinstance(currency, str) or not re.fullmatch(r"[A-Za-z]{3}", currency):
            raise AutofillValidationError("compensation.currency must be an ISO currency code")
        compensation["currency"] = currency.upper()
    period = compensation.get("period")
    if period is not None and period not in {"annual", "monthly", "weekly", "daily", "hourly"}:
        raise AutofillValidationError("compensation.period is invalid")


def validate_profile_payload(
    facts: object,
    sensitive_facts: object | None = None,
) -> dict[str, dict[str, Any]]:
    """Return canonical profile projections without persisting anything."""
    mapping = bounded_mapping(facts, name="facts")
    unknown = set(mapping) - _ROOT_SECTIONS
    if unknown:
        raise AutofillValidationError(f"Unsupported profile sections: {', '.join(sorted(unknown))}")
    normalized: dict[str, Any] = {}
    for section in sorted(mapping):
        value = mapping[section]
        if section in _SECTION_KEYS:
            if section == "eligibility":
                normalized[section] = _normalize_eligibility(value)
            elif section == "links":
                section_value = bounded_mapping(value, name=section, max_bytes=16384)
                unknown_keys = set(section_value) - _SECTION_KEYS[section]
                if unknown_keys:
                    raise AutofillValidationError(f"Unsupported links fields: {', '.join(sorted(unknown_keys))}")
                links: dict[str, Any] = {}
                for key in sorted(section_value):
                    if key == "other":
                        items = section_value[key]
                        if not isinstance(items, list) or len(items) > 20:
                            raise AutofillValidationError("links.other must be a list")
                        links[key] = []
                        seen_labels: set[str] = set()
                        for index, item in enumerate(items):
                            named_link = bounded_mapping(
                                item, name=f"links.other[{index}]", max_bytes=4096
                            )
                            if set(named_link) != {"label", "url"}:
                                raise AutofillValidationError(
                                    f"links.other[{index}] must contain exactly label and url"
                                )
                            label = _text(
                                named_link["label"], field=f"links.other[{index}].label",
                                maximum=100, required=True,
                            )
                            url = _text(
                                named_link["url"], field=f"links.other[{index}].url",
                                maximum=2000, required=True,
                            )
                            normalized_label = label.casefold()
                            if normalized_label in seen_labels:
                                raise AutofillValidationError("links.other labels must be unique")
                            seen_labels.add(normalized_label)
                            links[key].append({"label": label, "url": url})
                    else:
                        links[key] = _text(section_value[key], field=f"links.{key}", maximum=2000)
                normalized[section] = links
            else:
                normalized[section] = _normalize_object(value, _SECTION_KEYS[section], section)
        elif section == "employment":
            normalized[section] = _normalize_sequence(
                value, section=section, keys=_EMPLOYMENT_KEYS, required_key="employer"
            )
        elif section == "education":
            normalized[section] = _normalize_sequence(
                value, section=section, keys=_EDUCATION_KEYS, required_key="institution"
            )
        elif section == "certifications":
            normalized[section] = _normalize_sequence(
                value, section=section, keys=_CERTIFICATION_KEYS, required_key="name"
            )
        elif section == "skills":
            if not isinstance(value, list) or len(value) > 500:
                raise AutofillValidationError("skills must be a list")
            normalized[section] = sorted({
                _text(item, field="skills", maximum=200, required=True) for item in value
            }, key=str.casefold)
        elif section == "screening_answers":
            normalized[section] = _normalize_answers(value, sensitive=False)
    _validate_special_fields(normalized)

    sensitive_mapping = bounded_mapping(sensitive_facts or {}, name="sensitive_facts")
    sensitive_unknown = set(sensitive_mapping) - _SENSITIVE_ROOT_KEYS
    if sensitive_unknown:
        raise AutofillValidationError("Unsupported sensitive profile sections")
    sensitive = {
        "answers": _normalize_answers(sensitive_mapping.get("answers", []), sensitive=True)
    } if sensitive_mapping else {}
    # A canonical re-encode enforces the total JSON-size bound after normalization.
    if len(canonical_json(normalized).encode("utf-8")) > 65536:
        raise AutofillValidationError("Profile facts are too large")
    if len(canonical_json(sensitive).encode("utf-8")) > 65536:
        raise AutofillValidationError("Sensitive profile facts are too large")
    return {"facts": normalized, "sensitive_facts": sensitive}


def _revision_dict(conn: sqlite3.Connection, row, *, include_sensitive: bool) -> dict[str, Any]:
    result = row_dict(row)
    assert result is not None
    result["facts"] = json.loads(result.pop("facts_json"))
    sensitive_json = result.pop("sensitive_facts_json")
    sensitive_data = json.loads(sensitive_json)
    result["sensitive_present"] = bool(sensitive_data.get("answers"))
    if include_sensitive:
        result["sensitive_facts"] = sensitive_data
    else:
        result.pop("sensitive_facts_hash", None)
    defaults = conn.execute(
        """SELECT kind, document_version_id
           FROM application_profile_document_defaults WHERE profile_revision_id=?""",
        (result["id"],),
    ).fetchall()
    result["document_defaults"] = {row[0]: row[1] for row in defaults}
    return result


def get_profile_revision(
    conn: sqlite3.Connection,
    revision_id: str,
    *,
    include_sensitive: bool = False,
) -> dict[str, Any]:
    revision_id = validate_uuid(revision_id, field="Profile revision ID")
    row = conn.execute(
        "SELECT * FROM application_profile_revisions WHERE id=?", (revision_id,)
    ).fetchone()
    if row is None:
        raise AutofillNotFoundError("Profile revision not found", reason_code="profile_revision_not_found")
    return _revision_dict(conn, row, include_sensitive=include_sensitive)


def get_profile_state(
    conn: sqlite3.Connection,
    *,
    include_sensitive: bool = False,
) -> dict[str, Any]:
    state_row = conn.execute("SELECT * FROM application_profile_state WHERE singleton_id=1").fetchone()
    if state_row is None:
        raise AutofillConflictError("Application profile state is unavailable")
    state = row_dict(state_row)
    assert state is not None
    active_id = state["active_revision_id"]
    state["active_revision"] = (
        get_profile_revision(conn, active_id, include_sensitive=include_sensitive)
        if active_id else None
    )
    return state


def list_profile_revisions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM application_profile_revisions ORDER BY revision_number DESC"
    ).fetchall()
    return [_revision_dict(conn, row, include_sensitive=False) for row in rows]


def _validate_document_default(conn, kind: str, version_id: str) -> str:
    if kind not in {"resume", "cover_letter"}:
        raise AutofillValidationError("Document default kind is invalid")
    version_id = validate_uuid(version_id, field="Document version ID")
    row = conn.execute(
        """SELECT d.kind, v.import_state, d.archived_at
           FROM application_document_versions v
           JOIN application_documents d ON d.id=v.document_id
           WHERE v.id=?""",
        (version_id,),
    ).fetchone()
    if row is None:
        raise AutofillNotFoundError("Document version not found")
    if row[0] != kind or row[1] != "available" or row[2] is not None:
        raise AutofillConflictError("Document default is unavailable or has the wrong kind")
    return version_id


def create_profile_revision(
    conn: sqlite3.Connection,
    *,
    facts: object,
    sensitive_facts: object | None = None,
    expected_state_revision: int,
    document_defaults: Mapping[str, str] | None = None,
    now: object = None,
) -> dict[str, Any]:
    if not isinstance(expected_state_revision, int) or isinstance(expected_state_revision, bool) or expected_state_revision < 0:
        raise AutofillValidationError("Expected state revision must be a non-negative integer")
    normalized = validate_profile_payload(facts, sensitive_facts)
    defaults = dict(document_defaults or {})
    if set(defaults) - {"resume", "cover_letter"}:
        raise AutofillValidationError("Unsupported profile document default")
    timestamp = utc_iso(now)
    revision_id = str(uuid.uuid4())
    with _transaction(conn):
        state = conn.execute(
            "SELECT active_revision_id, revision FROM application_profile_state WHERE singleton_id=1"
        ).fetchone()
        if state is None:
            raise AutofillConflictError("Application profile state is unavailable")
        if int(state[1]) != expected_state_revision:
            raise AutofillConflictError(
                "Application profile changed; reload before saving",
                reason_code="profile_revision_conflict",
            )
        validated_defaults = {
            kind: _validate_document_default(conn, kind, version_id)
            for kind, version_id in defaults.items()
        }
        next_number = int(conn.execute(
            "SELECT COALESCE(MAX(revision_number), 0) + 1 FROM application_profile_revisions"
        ).fetchone()[0])
        facts_json = canonical_json(normalized["facts"])
        sensitive_json = canonical_json(normalized["sensitive_facts"])
        conn.execute(
            """INSERT INTO application_profile_revisions(
                   id, revision_number, parent_revision_id, contract_version,
                   facts_json, sensitive_facts_json, facts_hash, sensitive_facts_hash,
                   created_at, approved_at
               ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?)""",
            (
                revision_id, next_number, state[0], facts_json, sensitive_json,
                canonical_hash(normalized["facts"]),
                canonical_hash(normalized["sensitive_facts"]), timestamp, timestamp,
            ),
        )
        for kind, version_id in validated_defaults.items():
            conn.execute(
                """INSERT INTO application_profile_document_defaults(
                       profile_revision_id, kind, document_version_id, created_at
                   ) VALUES (?, ?, ?, ?)""",
                (revision_id, kind, version_id, timestamp),
            )
        updated = conn.execute(
            """UPDATE application_profile_state
               SET active_revision_id=?, revision=revision+1, updated_at=?
               WHERE singleton_id=1 AND revision=?""",
            (revision_id, timestamp, expected_state_revision),
        )
        if updated.rowcount != 1:
            raise AutofillConflictError("Application profile changed; reload before saving")
    return get_profile_revision(conn, revision_id, include_sensitive=False)


def activate_profile_revision(
    conn: sqlite3.Connection,
    revision_id: str,
    *,
    expected_state_revision: int,
    now: object = None,
) -> dict[str, Any]:
    revision_id = validate_uuid(revision_id, field="Profile revision ID")
    timestamp = utc_iso(now)
    with _transaction(conn):
        if conn.execute(
            "SELECT 1 FROM application_profile_revisions WHERE id=?", (revision_id,)
        ).fetchone() is None:
            raise AutofillNotFoundError("Profile revision not found")
        updated = conn.execute(
            """UPDATE application_profile_state
               SET active_revision_id=?, revision=revision+1, updated_at=?
               WHERE singleton_id=1 AND revision=?""",
            (revision_id, timestamp, expected_state_revision),
        )
        if updated.rowcount != 1:
            raise AutofillConflictError(
                "Application profile changed; reload before activating",
                reason_code="profile_revision_conflict",
            )
    return get_profile_state(conn)


def get_job_application_selection(conn: sqlite3.Connection, job_id: int) -> dict[str, Any]:
    if conn.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is None:
        raise AutofillNotFoundError("Job not found", reason_code="job_not_found")
    row = conn.execute(
        "SELECT * FROM job_application_selections WHERE job_id=?", (job_id,)
    ).fetchone()
    if row is not None:
        return row_dict(row) or {}
    state = get_profile_state(conn)
    active = state["active_revision"]
    defaults = active["document_defaults"] if active else {}
    return {
        "job_id": job_id,
        "profile_revision_id": active["id"] if active else None,
        "application_country": None,
        "resume_document_version_id": defaults.get("resume"),
        "cover_letter_document_version_id": defaults.get("cover_letter"),
        "revision": 0,
        "inherited": True,
    }


def set_job_application_selection(
    conn: sqlite3.Connection,
    job_id: int,
    *,
    profile_revision_id: str,
    application_country: str | None = None,
    resume_document_version_id: str | None = None,
    cover_letter_document_version_id: str | None = None,
    expected_revision: int,
    now: object = None,
) -> dict[str, Any]:
    if conn.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is None:
        raise AutofillNotFoundError("Job not found", reason_code="job_not_found")
    profile_revision_id = validate_uuid(profile_revision_id, field="Profile revision ID")
    if conn.execute(
        "SELECT 1 FROM application_profile_revisions WHERE id=?", (profile_revision_id,)
    ).fetchone() is None:
        raise AutofillNotFoundError("Profile revision not found")
    if application_country is not None:
        try:
            application_country = normalize_country_code(application_country)
        except ValueError as exc:
            raise AutofillValidationError(
                "Application country must be a recognized ISO alpha-2 code"
            ) from exc
    resume = _validate_document_default(conn, "resume", resume_document_version_id) if resume_document_version_id else None
    cover = _validate_document_default(conn, "cover_letter", cover_letter_document_version_id) if cover_letter_document_version_id else None
    timestamp = utc_iso(now)
    with _transaction(conn):
        current = conn.execute(
            "SELECT revision FROM job_application_selections WHERE job_id=?", (job_id,)
        ).fetchone()
        actual = int(current[0]) if current else 0
        if expected_revision != actual:
            raise AutofillConflictError("Job application selection changed")
        if current:
            conn.execute(
                """UPDATE job_application_selections SET
                       profile_revision_id=?, application_country=?,
                       resume_document_version_id=?,
                       cover_letter_document_version_id=?, revision=revision+1, updated_at=?
                   WHERE job_id=?""",
                (
                    profile_revision_id, application_country, resume, cover,
                    timestamp, job_id,
                ),
            )
        else:
            conn.execute(
                """INSERT INTO job_application_selections(
                       job_id, profile_revision_id, resume_document_version_id,
                       cover_letter_document_version_id, application_country,
                       revision, created_at, updated_at
                   ) VALUES (?, ?, ?, ?, ?, 1, ?, ?)""",
                (
                    job_id, profile_revision_id, resume, cover,
                    application_country, timestamp, timestamp,
                ),
            )
    return row_dict(conn.execute(
        "SELECT * FROM job_application_selections WHERE job_id=?", (job_id,)
    ).fetchone()) or {}
