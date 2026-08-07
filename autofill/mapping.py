"""Deterministic, fail-closed application-field classification.

The browser sends salted value digests, option-value hashes, and normalized
visible option labels, never current values or raw option values. This module
returns only exact, explainable fill actions understood by the Manifest V3
content script.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any, Mapping

from .contracts import AutofillValidationError, canonical_hash, canonical_json
from .field_safety import classify_field_safety


MAPPING_CONTRACT_VERSION = 1
_CLASSIFICATIONS = frozenset({"ready", "review", "missing", "sensitive", "unsupported"})
_CONTROL_TYPES = frozenset({
    "text", "email", "tel", "url", "number", "date", "month", "textarea",
    "select-one", "select-multiple", "checkbox", "radio", "file",
})
_STANDARD_PATHS: dict[str, tuple[str, ...]] = {
    "first_name": ("identity", "first_name"),
    "middle_name": ("identity", "middle_name"),
    "last_name": ("identity", "last_name"),
    "preferred_name": ("identity", "preferred_name"),
    "email": ("contact", "email"),
    "phone": ("contact", "phone"),
    "address_line_1": ("contact", "address_line1"),
    "address_line_2": ("contact", "address_line2"),
    "city": ("contact", "city"),
    "region": ("contact", "region"),
    "postal_code": ("contact", "postal_code"),
    "country": ("contact", "country"),
    "linkedin_url": ("links", "linkedin"),
    "github_url": ("links", "github"),
    "portfolio_url": ("links", "portfolio"),
    "availability": ("availability", "available_from"),
    "work_authorization": ("eligibility", "work_authorized"),
    "sponsorship": ("eligibility", "sponsorship_required"),
}
_REVIEW_KEYS = frozenset({"work_authorization", "sponsorship", "compensation"})
_FIELD_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_SEMANTIC_RE = re.compile(r"^[a-z][a-z0-9_.:-]{0,255}$")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_CONTROL_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_DYNAMIC_ALLOWED = {
    "employment": frozenset({
        "employer", "title", "location", "start_date", "end_date", "current",
    }),
    "education": frozenset({
        "institution", "degree", "field_of_study", "start_date", "end_date", "gpa",
    }),
}


def normalize_field_text(value: str) -> str:
    """Match the extension's NFKC/exact-label normalization contract."""
    if not isinstance(value, str) or len(value) > 500:
        raise AutofillValidationError("Field label is invalid")
    text = unicodedata.normalize("NFKC", value).lower()
    text = re.sub(r"[\u200b-\u200d\ufeff]", "", text)
    text = re.sub(r"\s*[\*†‡]+\s*$", "", text)
    text = re.sub(r"[?:]+$", "", text)
    # Equivalent allowlist to the browser's Unicode letters/numbers plus @+._/-.
    text = "".join(
        char if char.isalnum() or char in "@+._/-" else " " for char in text
    )
    return " ".join(text.split()).strip()


def _normalize_structural_label(value: str) -> str:
    """Match the adapter's NFKC/lowercase/whitespace-only button contract."""
    if not isinstance(value, str) or len(value) > 500:
        raise AutofillValidationError("Structural control label is invalid")
    return " ".join(unicodedata.normalize("NFKC", value).lower().split()).strip()


def _path_value(facts: Mapping[str, Any], path: tuple[str, ...]) -> Any:
    value: Any = facts
    for component in path:
        if not isinstance(value, Mapping) or component not in value:
            return None
        value = value[component]
    return value


def _current_company(facts: Mapping[str, Any]) -> Any:
    entries = facts.get("employment")
    if not isinstance(entries, list):
        return None
    current = [entry for entry in entries if isinstance(entry, Mapping) and entry.get("current") is True]
    return current[0].get("employer") if len(current) == 1 else None


def _full_name(facts: Mapping[str, Any]) -> str | None:
    identity = facts.get("identity")
    if not isinstance(identity, Mapping):
        return None
    parts = [identity.get(key) for key in ("first_name", "middle_name", "last_name")]
    if not parts[0] or not parts[2] or any(
        part is not None and not isinstance(part, str) for part in parts
    ):
        return None
    return " ".join(part for part in parts if part)


def _dynamic_value(facts: Mapping[str, Any], field: Mapping[str, Any]) -> tuple[Any, str | None]:
    semantic = field.get("semantic_key")
    group_kind = field.get("group_kind")
    group_index = field.get("group_index")
    if not isinstance(semantic, str) or "." not in semantic:
        return None, None
    prefix, key = semantic.split(".", 1)
    if prefix not in _DYNAMIC_ALLOWED:
        return None, None
    if group_kind != prefix or key not in _DYNAMIC_ALLOWED[prefix] or not isinstance(group_index, int):
        return None, "dynamic_group_mismatch"
    entries = facts.get(prefix)
    if not isinstance(entries, list) or not 0 <= group_index < len(entries):
        return None, "dynamic_entry_missing"
    entry = entries[group_index]
    if not isinstance(entry, Mapping):
        return None, "dynamic_entry_missing"
    value = entry.get(key)
    return value, "saved_dynamic_fact" if value is not None and value != "" else "dynamic_fact_missing"


def _answer_match(
    answers: object,
    *,
    normalized_label: str,
    source: str,
    source_scope: str,
) -> Mapping[str, Any] | None:
    if not isinstance(answers, list):
        return None
    matches: list[Mapping[str, Any]] = []
    for answer in answers:
        if not isinstance(answer, Mapping):
            continue
        answer_source = answer.get("source")
        answer_scope = answer.get("source_scope")
        if answer_source not in {None, source} or answer_scope not in {None, source_scope}:
            continue
        if normalize_field_text(str(answer.get("question") or "")) == normalized_label:
            matches.append(answer)
    return matches[0] if len(matches) == 1 else None


def _exact_option(
    value: Any,
    field: Mapping[str, Any],
    answer_type: str | None,
) -> tuple[str, str] | None:
    if isinstance(value, list) or field["control_type"] == "select-multiple":
        return None
    if answer_type == "boolean" or isinstance(value, bool):
        wanted = "yes" if value else "no"
    else:
        wanted = normalize_field_text(str(value))
    matches = [
        (option["value_hash"], normalize_field_text(option["label"]))
        for option in field["options"]
        if normalize_field_text(option["label"]) == wanted
    ]
    return matches[0] if len(matches) == 1 else None


def validate_inventory(inventory: object) -> dict[str, Any]:
    if not isinstance(inventory, Mapping) or set(inventory) - {"fields", "structural_controls"}:
        raise AutofillValidationError("Form inventory must be a strict contract object")
    if len(canonical_json(inventory).encode("utf-8")) > 256 * 1024:
        raise AutofillValidationError("Form inventory is too large")
    raw_fields = inventory.get("fields")
    if not isinstance(raw_fields, list) or len(raw_fields) > 300:
        raise AutofillValidationError("Form inventory must contain at most 300 fields")
    fields: list[dict[str, Any]] = []
    seen: set[str] = set()
    allowed = {
        "field_id", "semantic_key", "classification_hint", "control_type", "label",
        "required", "disabled", "readonly", "nonblank", "value_digest",
        "option_digest", "options", "group_kind", "group_index",
    }
    for position, raw in enumerate(raw_fields):
        if not isinstance(raw, Mapping) or set(raw) != allowed:
            raise AutofillValidationError("Every form field must use the exact inventory contract")
        field_id = raw["field_id"]
        semantic = raw["semantic_key"]
        classification = raw["classification_hint"]
        control = raw["control_type"]
        label = raw["label"]
        if not isinstance(field_id, str) or not _FIELD_ID_RE.fullmatch(field_id) or field_id in seen:
            raise AutofillValidationError("Form field IDs must be unique SHA-256 values")
        seen.add(field_id)
        if semantic is not None:
            if not isinstance(semantic, str) or len(semantic) > 256:
                raise AutofillValidationError("Form semantic key is invalid")
            if semantic.startswith("sensitive:"):
                if semantic != "sensitive:" + normalize_field_text(label):
                    raise AutofillValidationError("Sensitive semantic key does not match its label")
            elif not _SEMANTIC_RE.fullmatch(semantic):
                raise AutofillValidationError("Form semantic key is invalid")
        if classification not in _CLASSIFICATIONS or control not in _CONTROL_TYPES:
            raise AutofillValidationError("Form field policy is invalid")
        if not isinstance(label, str) or len(label) > 500 or "\x00" in label:
            raise AutofillValidationError("Form field label is invalid")
        for key in ("required", "disabled", "readonly", "nonblank"):
            if not isinstance(raw[key], bool):
                raise AutofillValidationError(f"Form field {key} must be boolean")
        if not isinstance(raw["value_digest"], str) or not _HASH_RE.fullmatch(raw["value_digest"]):
            raise AutofillValidationError("Form value digest is invalid")
        option_digest = raw["option_digest"]
        options = raw["options"]
        if not isinstance(options, list) or len(options) > 200:
            raise AutofillValidationError("Form options are invalid")
        validated_options: list[dict[str, str]] = []
        for option in options:
            if not isinstance(option, Mapping) or set(option) != {"value_hash", "label"}:
                raise AutofillValidationError("Form option contract is invalid")
            if not isinstance(option["value_hash"], str) or not _HASH_RE.fullmatch(option["value_hash"]):
                raise AutofillValidationError("Form option value hash is invalid")
            if not isinstance(option["label"], str) or len(option["label"]) > 500:
                raise AutofillValidationError("Form option label is invalid")
            validated_options.append(dict(option))
        if bool(options) != bool(option_digest) or (
            option_digest is not None and (not isinstance(option_digest, str) or not _HASH_RE.fullmatch(option_digest))
        ):
            raise AutofillValidationError("Form option digest is inconsistent")
        group_kind, group_index = raw["group_kind"], raw["group_index"]
        if group_kind not in {None, "employment", "education"}:
            raise AutofillValidationError("Form group kind is invalid")
        if (group_kind is None) != (group_index is None) or (
            group_index is not None and (
                not isinstance(group_index, int) or isinstance(group_index, bool) or not 0 <= group_index < 100
            )
        ):
            raise AutofillValidationError("Form group index is invalid")
        field = dict(raw)
        field["options"] = validated_options
        field["position"] = position
        fields.append(field)

    raw_controls = inventory.get("structural_controls", [])
    if not isinstance(raw_controls, list) or len(raw_controls) > 100:
        raise AutofillValidationError("Structural controls are invalid")
    structural: list[dict[str, str]] = []
    seen_controls: set[str] = set()
    for raw in raw_controls:
        if not isinstance(raw, Mapping) or set(raw) != {"action", "control_id", "label"}:
            raise AutofillValidationError("Structural control contract is invalid")
        action, control_id, label = raw["action"], raw["control_id"], raw["label"]
        if action not in {"add_employment_section", "add_education_section"}:
            raise AutofillValidationError("Structural action is invalid")
        if not isinstance(control_id, str) or not _SAFE_CONTROL_ID_RE.fullmatch(control_id) or control_id in seen_controls:
            raise AutofillValidationError("Structural control ID is invalid")
        if (
            not isinstance(label, str)
            or not 1 <= len(label) <= 500
            or label != _normalize_structural_label(label)
        ):
            raise AutofillValidationError("Structural control label is invalid")
        seen_controls.add(control_id)
        structural.append({"action": action, "control_id": control_id, "label": label})
    return {"fields": fields, "structural_controls": structural}


def _base_action(field: Mapping[str, Any], classification: str) -> dict[str, Any]:
    semantic = str(field["semantic_key"])
    action_id = canonical_hash({
        "position": field["position"], "field_id": field["field_id"],
        "semantic_key": semantic, "value_digest": field["value_digest"],
    })
    return {
        "action_id": action_id,
        "field_id": field["field_id"],
        "semantic_key": semantic,
        "classification": classification,
        "display_label": field["label"] or semantic.replace("_", " ").title(),
        "expected_value_digest": field["value_digest"],
    }


def _fill_action(
    field: Mapping[str, Any],
    *,
    classification: str,
    value: Any,
    answer_type: str | None,
    document: Mapping[str, Any] | None,
) -> tuple[dict[str, Any] | None, str | None]:
    base = _base_action(field, classification)
    control = field["control_type"]
    if control == "file":
        if document is None:
            return None, "document_not_selected"
        return {
            **base,
            "kind": "upload_document",
            "document_kind": field["semantic_key"],
            "filename": document["original_filename"],
            "mime_type": document["media_type"],
            "sha256": document["sha256"],
            "size": document["byte_size"],
        }, None
    if control in {"select-one", "select-multiple"}:
        option = _exact_option(value, field, answer_type)
        if option is None:
            return None, "saved_value_not_in_options"
        option_hash, option_display_label = option
        action = {
            **base, "kind": "set_select", "option_value_hash": option_hash,
            "option_display_label": option_display_label,
            "expected_option_digest": field["option_digest"],
        }
        # The plan fingerprint is derived from action IDs. Include the exact
        # normalized label the user reviews as well as the opaque value hash so
        # neither can change without invalidating approval.
        action["action_id"] = canonical_hash({
            "base_action_id": base["action_id"],
            "kind": "set_select",
            "option_value_hash": option_hash,
            "option_display_label": option_display_label,
            "expected_option_digest": field["option_digest"],
        })
        return action, None
    if control == "checkbox":
        if not isinstance(value, bool):
            return None, "saved_value_type_mismatch"
        return {**base, "kind": "set_checked", "checked": value}, None
    if control == "radio":
        # Current inventory intentionally omits raw radio values and provides no
        # canonical option hash, so choosing one would be ambiguous.
        return None, "radio_option_unresolved"
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return {**base, "kind": "set_text", "value": str(value)}, None
    return None, "saved_value_type_mismatch"


def build_preview(
    *,
    facts: Mapping[str, Any],
    sensitive_facts: Mapping[str, Any],
    inventory: object,
    source: str,
    source_scope: str,
    selected_documents: Mapping[str, Mapping[str, Any] | None] | None = None,
) -> dict[str, Any]:
    validated = validate_inventory(inventory)
    documents = dict(selected_documents or {})
    actions: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    counts = {classification: 0 for classification in _CLASSIFICATIONS}
    for field in validated["fields"]:
        semantic = field["semantic_key"]
        hint = field["classification_hint"]
        classification = "unsupported"
        reason = "unknown_field"
        value: Any = None
        answer_type: str | None = None
        document = None

        normalized_label = normalize_field_text(field["label"])
        safety = classify_field_safety(field["label"])
        prohibited = safety == "prohibited"
        independently_sensitive = safety == "sensitive"
        if field["disabled"] or field["readonly"]:
            reason = "field_not_editable"
        elif prohibited:
            classification, reason = "unsupported", "prohibited_field"
        elif hint == "unsupported":
            classification, reason = "unsupported", "adapter_marked_unsupported"
        elif independently_sensitive or hint == "sensitive" or (
            isinstance(semantic, str) and semantic.startswith("sensitive:")
        ):
            classification = "sensitive"
            answer = _answer_match(
                sensitive_facts.get("answers"), normalized_label=normalized_label,
                source=source, source_scope=source_scope,
            )
            if answer is None:
                reason = "sensitive_answer_missing"
            else:
                value, answer_type = answer.get("value"), str(answer.get("answer_type"))
                reason = "saved_sensitive_answer_requires_confirmation"
        elif semantic in {"resume", "cover_letter"} and field["control_type"] == "file":
            document = documents.get(semantic)
            if document is None:
                classification, reason = "missing", "document_not_selected"
            elif field["nonblank"]:
                classification, reason = "unsupported", "existing_file_cannot_be_overwritten"
            else:
                classification = "review" if hint == "review" else "ready"
                reason = "saved_document"
                value = document.get("id")
        elif isinstance(semantic, str) and semantic.startswith("screening:"):
            expected_semantic = "screening:" + hashlib.sha256(normalized_label.encode("utf-8")).hexdigest()
            if semantic != expected_semantic:
                classification, reason = "unsupported", "screening_fingerprint_mismatch"
            else:
                answer = _answer_match(
                    facts.get("screening_answers"), normalized_label=normalized_label,
                    source=source, source_scope=source_scope,
                )
                if answer is None:
                    classification, reason = "missing", "screening_answer_missing"
                else:
                    classification, reason = "review", "exact_saved_screening_answer"
                    value, answer_type = answer.get("value"), str(answer.get("answer_type"))
        elif semantic == "current_company":
            value = _current_company(facts)
            classification = "missing" if value is None else ("review" if field["nonblank"] else "ready")
            reason = "current_employer_ambiguous" if value is None else "saved_current_employer"
        elif semantic == "compensation":
            classification, reason = "missing", "compensation_format_ambiguous"
        elif semantic == "full_name":
            value = _full_name(facts)
            classification = "missing" if value is None else ("review" if field["nonblank"] else "ready")
            reason = "saved_name_incomplete" if value is None else "formatted_saved_name"
        elif semantic == "website_url":
            value = _path_value(facts, ("links", "portfolio"))
            classification = "missing" if not value else ("review" if field["nonblank"] else "ready")
            reason = "portfolio_url_missing" if not value else "saved_portfolio_url"
        elif isinstance(semantic, str) and semantic.startswith(("employment.", "education.")):
            value, dynamic_reason = _dynamic_value(facts, field)
            if value is None or value == "":
                classification, reason = "missing", dynamic_reason or "dynamic_field_unsupported"
            else:
                classification = "review" if field["nonblank"] or hint == "review" else "ready"
                reason = dynamic_reason or "saved_dynamic_fact"
        elif semantic in _STANDARD_PATHS:
            value = _path_value(facts, _STANDARD_PATHS[semantic])
            if value is None or value == "":
                classification, reason = "missing", "saved_fact_missing"
            else:
                classification = "review" if field["nonblank"] or semantic in _REVIEW_KEYS else "ready"
                reason = "saved_fact"

        action = None
        if classification in {"ready", "review", "sensitive"} and value is not None:
            action, action_error = _fill_action(
                field, classification=classification, value=value,
                answer_type=answer_type, document=document,
            )
            if action is None:
                classification = "sensitive" if classification == "sensitive" else "missing"
                reason = action_error or "field_mapping_unresolved"
        if action is not None:
            actions.append(action)
        else:
            unresolved.append({
                "field_id": field["field_id"],
                "label": field["label"],
                "classification": classification,
                "reason_code": reason,
            })
        counts[classification] += 1

    # Structural controls are previewed only when the saved repeat count exceeds
    # the form's observed group count. They are separate-fill actions and always
    # require a new preview after changing the DOM.
    for kind in ("employment", "education"):
        desired = len(facts.get(kind, [])) if isinstance(facts.get(kind), list) else 0
        observed_indexes = {
            field["group_index"] for field in validated["fields"] if field["group_kind"] == kind
        }
        observed = max(observed_indexes) + 1 if observed_indexes else 0
        missing_groups = max(0, desired - observed)
        controls = [
            item for item in validated["structural_controls"]
            if item["action"] == f"add_{kind}_section"
        ]
        if missing_groups and len(controls) == 1:
            for index in range(missing_groups):
                action_kind = f"add_{kind}_section"
                actions.append({
                    "action_id": canonical_hash({
                        "kind": action_kind,
                        "control_id": controls[0]["control_id"],
                        "control_label": controls[0]["label"],
                        "index": index,
                    }),
                    "kind": action_kind,
                    "control_id": controls[0]["control_id"],
                    "classification": "review",
                    "display_label": f"Add {kind} section {observed + index + 1}",
                })
                counts["review"] += 1
    structural_actions = [action for action in actions if action["kind"].startswith("add_")]
    if structural_actions:
        # The content engine intentionally applies structural mutations alone,
        # then requires a fresh inventory before any field value is written.
        actions = structural_actions
    return {
        "mapping_contract_version": MAPPING_CONTRACT_VERSION,
        "actions": actions,
        "unresolved": unresolved,
        "counts": counts,
        "validated_inventory": validated,
    }
