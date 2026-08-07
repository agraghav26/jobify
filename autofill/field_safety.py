"""Shared fail-closed classification for application questions.

This policy runs when reusable answers are saved and again when an extension
inventory is mapped.  The second check is intentional: a compromised or stale
adapter hint must not turn a declaration or identity-number field into an
ordinary fill action.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal


FieldSafety = Literal["prohibited", "sensitive"]


def normalize_safety_text(value: str) -> str:
    """Normalize labels for policy matching without substring shortcuts."""
    normalized = unicodedata.normalize("NFKC", str(value or "")).casefold()
    normalized = re.sub(r"[\u200b-\u200d\ufeff]", "", normalized)
    normalized = re.sub(r"[^\w]+", " ", normalized, flags=re.UNICODE)
    return " ".join(normalized.split())


_PROHIBITED_PATTERNS = tuple(re.compile(pattern) for pattern in (
    # Credentials, anti-bot controls, signatures, and high-risk identifiers.
    r"\b(?:password|passcode|captcha|recaptcha|hcaptcha)\b",
    r"\b(?:electronic|digital|typed|handwritten)?\s*signature\b",
    r"\b(?:social security(?: number)?|ssn)\b",
    r"\b(?:passport|government|national|voter)\s+(?:id|identification)(?:\s+number)?\b",
    r"\b(?:aadhaar|aadhar|uidai|आधार)(?:\s+(?:id|number|card))?\b",
    r"\bpan(?:\s+(?:id|number|card))?\b",
    r"\bpermanent account number\b",
    r"\b(?:tax|taxpayer)\s+(?:id|identification|number)\b",
    r"\b(?:tin|ein)(?:\s+number)?\b",
    r"\b(?:bank account|routing number|credit card|debit card)\b",
    # Attestations, declarations, terms, and consent must stay manual.  These
    # phrases deliberately avoid the ordinary factual question "authorized to
    # work", while catching affirmative legal acts made by the applicant.
    r"\b(?:i|we)\s+(?:hereby\s+)?(?:agree|certify|attest|acknowledge|declare|consent|authorize)\b",
    r"\b(?:legal|applicant)\s+(?:attestation|declaration|consent)\b",
    r"\b(?:attestation|consent form)\b",
    r"\b(?:agree|consent)\s+to\b",
    r"\b(?:accept|agree to)\s+(?:the\s+)?(?:terms|conditions|policy|policies)\b",
    r"\bterms\s+and\s+conditions\b",
    r"\bprivacy\s+policy\b",
    r"\bbackground\s+check\s+(?:authorization|consent)\b",
    r"\bconsent\s+(?:for|to)\s+(?:a\s+)?background\s+check\b",
    r"\bby\s+(?:checking|selecting|clicking|submitting)\b",
    r"\b(?:information|details|answers?)\s+(?:above|provided|submitted)?\s*(?:is|are)\s+(?:true|accurate|complete)\b",
    r"\b(?:confirm|certify|declare)\s+(?:that\s+)?(?:the\s+)?(?:information|details|answers?)\b",
    r"\bunder\s+penalty\s+of\s+perjury\b",
))


_SENSITIVE_PATTERNS = tuple(re.compile(pattern) for pattern in (
    r"\b(?:gender|gender identity|sex|sexual orientation)\b",
    r"\b(?:race|ethnicity|ethnic identity|national origin)\b",
    r"\b(?:disability|disabled|veteran|military status)\b",
    r"\b(?:pronouns?|marital status|religion|religious affiliation)\b",
    r"\b(?:date|day|month|year)\s+of\s+birth\b",
    r"\bbirth\s+(?:date|year)\b",
    # Word boundaries are essential here: `age` must not match `stage`,
    # `agency`, or `language`.
    r"\bage\b",
    r"\b(?:citizenship|nationality)\b",
    r"\b(?:citizen|national)\s+of\b",
    r"\b(?:criminal history|criminal record|conviction|convicted|arrest history)\b",
    r"\b(?:salary history|previous salary|prior salary|current salary)\b",
    r"\b(?:previous|prior|current)\s+compensation\b",
))


def classify_field_safety(value: str) -> FieldSafety | None:
    """Return the strongest policy class for one normalized question/label."""
    text = normalize_safety_text(value)
    if any(pattern.search(text) for pattern in _PROHIBITED_PATTERNS):
        return "prohibited"
    if any(pattern.search(text) for pattern in _SENSITIVE_PATTERNS):
        return "sensitive"
    return None
