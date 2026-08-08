"""Local, deterministic resume-to-profile suggestions.

This module deliberately stops at *unapproved* suggestions.  It accepts document
bytes only after the managed-document integrity boundary has verified them and it
never persists or logs extracted text.  Callers must preview every suggestion and
obtain an explicit user approval before merging any value into a profile revision.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import selectors
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .field_safety import classify_field_safety


PDF_MEDIA_TYPE = "application/pdf"
DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
EXTRACTOR_VERSION = 1

MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
MAX_EXTRACTED_CHARS = 250_000
MAX_SOURCE_UNITS = 5_000
MAX_SOURCE_UNIT_CHARS = 2_000
MAX_SUGGESTIONS = 250
MAX_WORKER_OUTPUT_BYTES = 2 * 1024 * 1024
EXTRACTION_TIMEOUT_SECONDS = 6
MAX_CONCURRENT_EXTRACTIONS = 1

_EXTRACTION_SLOT = threading.BoundedSemaphore(MAX_CONCURRENT_EXTRACTIONS)

_EMAIL_RE = re.compile(r"(?<![\w.+-])([A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,63})(?![\w.-])", re.I)
_PHONE_RE = re.compile(r"(?<!\w)(\+[1-9][0-9() .-]{6,24}[0-9])(?!\d)")
_LOCAL_PHONE_RE = re.compile(r"(?<!\d)(?:[0-9][ -]?){9,14}[0-9](?!\d)")
_URL_RE = re.compile(r"https://[^\s<>\[\]{}\"']+", re.I)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SECTION_STOP_PREFIX_RE = re.compile(
    r"^(?:email|e-mail|phone|mobile|linkedin|github|portfolio|website|"
    r"eligibility|work\s+authori[sz]ation|visa|sponsorship|compensation|salary|"
    r"gender|race|ethnicity|disability|veteran|criminal|legal)\s*[:\-]",
    re.I,
)
_WORKER_LOCATOR_RE = re.compile(
    r"^(?:page:\d+\.line:\d+|paragraph:\d+\.line:\d+|table:\d+\.row:\d+)$"
)
_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_NUMERIC_MONTH_RE = re.compile(r"^(0?[1-9]|1[0-2])[/.-](\d{4})$")
_MONTH_NAME_RE = re.compile(
    r"^(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?)\s+(\d{4})$",
    re.I,
)
_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_CURRENT_MARKERS = frozenset({"present", "current", "now"})
_SECTION_NAMES = {
    "skills": "skills",
    "technical skills": "skills",
    "core skills": "skills",
    "experience": "employment",
    "work experience": "employment",
    "employment": "employment",
    "employment history": "employment",
    "education": "education",
    "academic background": "education",
    "certifications": "certifications",
    "certificates": "certifications",
}
_KNOWN_OTHER_HEADINGS = frozenset({
    "summary", "profile", "objective", "projects", "publications", "awards",
    "languages", "interests", "volunteering", "references", "contact",
})
_CONTACT_HEADINGS = frozenset({"contact", "contact details", "contact information"})
_REFERENCE_HEADINGS = frozenset({"references", "professional references", "referees"})
_REFERENCE_CONTEXT_RE = re.compile(r"\b(?:reference|references|referee|referees)\b", re.I)
_MAX_HEADER_CONTACT_UNITS = 25


@dataclass(frozen=True)
class _SourceUnit:
    text: str
    locator: str


class _ExtractionBoundExceeded(ValueError):
    def __init__(self, reason_code: str) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code


def _result(
    *,
    status: str,
    reason_code: str | None,
    media_type: str,
    document_sha256: str,
    suggestions: list[dict[str, Any]] | None = None,
    warnings: set[str] | None = None,
    source_unit_count: int = 0,
) -> dict[str, Any]:
    items = suggestions or []
    return {
        "status": status,
        "reason_code": reason_code,
        "extractor_version": EXTRACTOR_VERSION,
        "media_type": media_type,
        "document_sha256": document_sha256,
        "suggestions": items,
        "warnings": sorted(warnings or set()),
        "stats": {
            "source_unit_count": source_unit_count,
            "suggestion_count": len(items),
        },
    }


def _clean_text(value: object) -> str:
    text = str(value or "").strip()
    if _CONTROL_RE.search(text):
        text = _CONTROL_RE.sub(" ", text)
    return " ".join(text.split())


def _bounded_units(raw_units: list[tuple[str, str]]) -> list[_SourceUnit]:
    units: list[_SourceUnit] = []
    total_chars = 0
    for raw_text, locator in raw_units:
        for line_number, raw_line in enumerate(str(raw_text or "").splitlines() or [raw_text], 1):
            text = _clean_text(raw_line)
            if not text:
                continue
            if len(text) > MAX_SOURCE_UNIT_CHARS:
                raise _ExtractionBoundExceeded("resume_source_unit_too_large")
            total_chars += len(text)
            if total_chars > MAX_EXTRACTED_CHARS:
                raise _ExtractionBoundExceeded("resume_extracted_text_too_large")
            if len(units) >= MAX_SOURCE_UNITS:
                raise _ExtractionBoundExceeded("resume_source_unit_limit_exceeded")
            suffix = f".line:{line_number}" if "\n" in str(raw_text or "") else ""
            units.append(_SourceUnit(text=text, locator=f"{locator}{suffix}"))
    return units


_WORKER_REASON_CODES = frozenset({
    "resume_bytes_invalid",
    "resume_source_unit_too_large",
    "resume_extracted_text_too_large",
    "resume_source_unit_limit_exceeded",
    "pdf_parser_unavailable",
    "pdf_encrypted",
    "pdf_page_limit_exceeded",
    "pdf_page_stream_too_large",
    "pdf_total_stream_too_large",
    "pdf_stream_limit_exceeded",
    "pdf_resource_limit_exceeded",
    "pdf_parse_failed",
    "docx_parser_unavailable",
    "docx_container_invalid",
    "docx_entry_limit_exceeded",
    "docx_expanded_content_too_large",
    "docx_resource_limit_exceeded",
    "docx_parse_failed",
    "resume_isolation_unavailable",
    "resume_worker_output_too_large",
})


def _stop_worker_group(process: subprocess.Popen[bytes]) -> None:
    """Kill the worker session, including any unexpected descendants, and reap it."""
    try:
        # Do not poll/reap first: while the direct child is still waitable, its
        # PID cannot be reused for an unrelated process group.
        os.killpg(process.pid, signal.SIGKILL)
    except (AttributeError, PermissionError, ProcessLookupError):
        if process.poll() is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        process.wait()


def _run_bounded_worker(
    command: list[str],
    content: bytes,
    *,
    cwd: str,
    env: dict[str, str],
    timeout: float,
) -> tuple[bytes, int | None, str | None]:
    """Exchange bytes with one worker without unbounded pipe buffering."""
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
            close_fds=True,
            cwd=cwd,
            env=env,
            start_new_session=True,
        )
    except OSError:
        return b"", None, "unavailable"

    assert process.stdin is not None
    assert process.stdout is not None
    selector = selectors.DefaultSelector()
    stdin_open = True
    stdout_open = True
    input_offset = 0
    output = bytearray()
    try:
        os.set_blocking(process.stdin.fileno(), False)
        os.set_blocking(process.stdout.fileno(), False)
        selector.register(process.stdin, selectors.EVENT_WRITE, "stdin")
        selector.register(process.stdout, selectors.EVENT_READ, "stdout")
        while stdout_open:
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                _stop_worker_group(process)
                return bytes(output), process.returncode, "timeout"
            try:
                events = selector.select(min(remaining, 0.1))
            except InterruptedError:
                continue
            for key, _mask in events:
                if key.data == "stdin":
                    try:
                        written = os.write(
                            process.stdin.fileno(),
                            memoryview(content)[input_offset:input_offset + 65_536],
                        )
                        input_offset += written
                    except (BlockingIOError, InterruptedError):
                        continue
                    except BrokenPipeError:
                        input_offset = len(content)
                    if input_offset >= len(content):
                        selector.unregister(process.stdin)
                        process.stdin.close()
                        stdin_open = False
                else:
                    try:
                        read_size = min(
                            65_536,
                            MAX_WORKER_OUTPUT_BYTES + 1 - len(output),
                        )
                        chunk = os.read(process.stdout.fileno(), read_size)
                    except (BlockingIOError, InterruptedError):
                        continue
                    if chunk:
                        output.extend(chunk)
                        if len(output) > MAX_WORKER_OUTPUT_BYTES:
                            _stop_worker_group(process)
                            return bytes(output), process.returncode, "output_too_large"
                    else:
                        selector.unregister(process.stdout)
                        process.stdout.close()
                        stdout_open = False
        # stdout EOF is the worker's terminal protocol boundary.  Kill the
        # still-reserved session before reaping the leader so an unexpected
        # descendant cannot survive even on an otherwise successful result.
        _stop_worker_group(process)
        return bytes(output), process.returncode, None
    except OSError:
        _stop_worker_group(process)
        return bytes(output), process.returncode, "io_failed"
    finally:
        selector.close()
        if stdin_open:
            process.stdin.close()
        if stdout_open:
            process.stdout.close()


def _extract_isolated_units(
    content: bytes,
    *,
    media_type: str,
) -> tuple[list[_SourceUnit] | None, str | None]:
    """Parse an untrusted document outside the dashboard process.

    PDF decompression and DOCX XML/object construction happen only after the
    child applies CPU, address-space, file-descriptor, and output bounds.  The
    child receives neither the parent environment nor a filesystem path.
    """
    worker_path = Path(__file__).with_name("_resume_document_worker.py")
    safe_environment = {
        "PATH": str(worker_path.parent / ".jobify-no-external-decoders")
    }
    stdout, returncode, failure = _run_bounded_worker(
        [sys.executable, "-I", "-u", str(worker_path), media_type],
        content,
        cwd=str(worker_path.parent),
        env=safe_environment,
        timeout=EXTRACTION_TIMEOUT_SECONDS,
    )
    if failure == "timeout":
        prefix = "pdf" if media_type == PDF_MEDIA_TYPE else "docx"
        return None, f"{prefix}_extraction_timeout"
    if failure == "output_too_large":
        return None, "resume_worker_output_too_large"
    if failure is not None:
        return None, "resume_isolation_unavailable"

    prefix = "pdf" if media_type == PDF_MEDIA_TYPE else "docx"
    if returncode != 0:
        return None, f"{prefix}_resource_limit_exceeded"
    try:
        payload = json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "resume_worker_protocol_invalid"
    if not isinstance(payload, dict) or not isinstance(payload.get("ok"), bool):
        return None, "resume_worker_protocol_invalid"
    if not payload["ok"]:
        reason = payload.get("reason_code")
        if reason not in _WORKER_REASON_CODES:
            return None, "resume_worker_protocol_invalid"
        return None, str(reason)

    raw_units = payload.get("units")
    if not isinstance(raw_units, list) or len(raw_units) > MAX_SOURCE_UNITS:
        return None, "resume_worker_protocol_invalid"
    validated: list[tuple[str, str]] = []
    for item in raw_units:
        if (
            not isinstance(item, list)
            or len(item) != 2
            or not isinstance(item[0], str)
            or not isinstance(item[1], str)
            or len(item[0]) > MAX_SOURCE_UNIT_CHARS
            or not _WORKER_LOCATOR_RE.fullmatch(item[1])
        ):
            return None, "resume_worker_protocol_invalid"
        validated.append((item[0], item[1]))
    try:
        return _bounded_units(validated), None
    except _ExtractionBoundExceeded as exc:
        return None, exc.reason_code


def _extract_docx_units(content: bytes) -> tuple[list[_SourceUnit] | None, str | None]:
    return _extract_isolated_units(content, media_type=DOCX_MEDIA_TYPE)


def _extract_pdf_units(content: bytes) -> tuple[list[_SourceUnit] | None, str | None]:
    return _extract_isolated_units(content, media_type=PDF_MEDIA_TYPE)


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class _SuggestionCollector:
    def __init__(self, document_sha256: str) -> None:
        self.document_sha256 = document_sha256
        self.suggestions: list[dict[str, Any]] = []
        self.warnings: set[str] = set()
        self._seen: set[tuple[str, str]] = set()

    def add(
        self,
        field_path: str,
        value: Any,
        unit: _SourceUnit,
        *,
        confidence: str = "high",
    ) -> None:
        encoded_value = _canonical(value)
        key = (field_path, encoded_value)
        if key in self._seen:
            return
        if len(self.suggestions) >= MAX_SUGGESTIONS:
            self.warnings.add("suggestion_limit_reached")
            return
        self._seen.add(key)
        suggestion_seed = f"{self.document_sha256}\0{field_path}\0{encoded_value}"
        self.suggestions.append({
            "suggestion_id": hashlib.sha256(suggestion_seed.encode("utf-8")).hexdigest(),
            "field_path": field_path,
            "value": value,
            "confidence": confidence,
            "review_state": "unapproved",
            "provenance": {
                "source": "resume_document",
                "locator": unit.locator,
                "evidence_sha256": hashlib.sha256(unit.text.encode("utf-8")).hexdigest(),
                "extractor_version": EXTRACTOR_VERSION,
            },
        })


def _extract_contacts_and_links(units: list[_SourceUnit], collector: _SuggestionCollector) -> None:
    contact_region = True
    explicit_contact_section = False
    for unit_number, unit in enumerate(units, 1):
        normalized = _clean_text(unit.text).casefold().rstrip(":")
        if normalized in _CONTACT_HEADINGS:
            contact_region = True
            explicit_contact_section = True
            continue
        if normalized in _REFERENCE_HEADINGS:
            contact_region = False
            explicit_contact_section = False
            continue
        if _heading(unit.text) or normalized in _KNOWN_OTHER_HEADINGS:
            contact_region = False
            explicit_contact_section = False
            continue
        if not explicit_contact_section and unit_number > _MAX_HEADER_CONTACT_UNITS:
            contact_region = False
        if not contact_region or _REFERENCE_CONTEXT_RE.search(unit.text):
            continue

        for match in _EMAIL_RE.finditer(unit.text):
            collector.add("contact.email", match.group(1), unit)

        found_international_phone = False
        for match in _PHONE_RE.finditer(unit.text):
            digits = re.sub(r"\D", "", match.group(1))
            if 8 <= len(digits) <= 15:
                collector.add("contact.phone", "+" + digits, unit)
                found_international_phone = True
        if not found_international_phone and _LOCAL_PHONE_RE.search(unit.text):
            collector.warnings.add("local_phone_requires_manual_country_code")

        for match in _URL_RE.finditer(unit.text):
            url = match.group(0).rstrip(".,;:!?)")
            try:
                parsed = urlsplit(url)
            except ValueError:
                continue
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                continue
            hostname = parsed.hostname.casefold()
            prefix = unit.text[:match.start()].casefold()
            if hostname in {"linkedin.com", "www.linkedin.com"} and parsed.path.startswith("/in/"):
                collector.add("links.linkedin", url, unit)
            elif hostname in {"github.com", "www.github.com"} and parsed.path.strip("/"):
                collector.add("links.github", url, unit)
            elif re.search(r"(?:portfolio|personal\s+(?:site|website)|website)\s*[:\-]?\s*$", prefix):
                collector.add("links.portfolio", url, unit)
            else:
                label_match = re.search(r"(blog|writing|publication)\s*[:\-]?\s*$", prefix)
                if label_match:
                    collector.add(
                        "links.other",
                        {"label": label_match.group(1).title(), "url": url},
                        unit,
                    )


def _heading(text: str) -> str | None:
    normalized = _clean_text(text).casefold().rstrip(":")
    return _SECTION_NAMES.get(normalized)


def _looks_like_other_heading(text: str) -> bool:
    cleaned = _clean_text(text)
    normalized = cleaned.casefold().rstrip(":")
    if normalized in _KNOWN_OTHER_HEADINGS:
        return True
    return len(cleaned) <= 50 and len(cleaned.split()) <= 6 and cleaned.isupper()


def _normalize_month(value: str) -> str | None:
    cleaned = _clean_text(value).casefold()
    match = _MONTH_RE.fullmatch(cleaned)
    if match:
        return f"{match.group(1)}-{match.group(2)}"
    match = _NUMERIC_MONTH_RE.fullmatch(cleaned)
    if match:
        return f"{match.group(2)}-{int(match.group(1)):02d}"
    match = _MONTH_NAME_RE.fullmatch(cleaned)
    if match:
        return f"{match.group(2)}-{_MONTHS[match.group(1)[:3]]:02d}"
    return None


def _safe_short(value: str, *, maximum: int = 300) -> str | None:
    cleaned = _clean_text(value)
    return cleaned if 1 <= len(cleaned) <= maximum else None


def _parse_employment(parts: list[str]) -> dict[str, Any] | None:
    if len(parts) == 5:
        employer, title, location, raw_start, raw_end = parts
    elif len(parts) == 4 and _normalize_month(parts[2]):
        employer, title, raw_start, raw_end = parts
        location = ""
    else:
        return None
    employer = _safe_short(employer, maximum=200)
    title = _safe_short(title, maximum=200)
    location = _safe_short(location, maximum=300)
    start = _normalize_month(raw_start)
    if not employer or not title or not start:
        return None
    result: dict[str, Any] = {"employer": employer, "title": title, "start_date": start}
    if location:
        result["location"] = location
    if _clean_text(raw_end).casefold() in _CURRENT_MARKERS:
        result["current"] = True
    else:
        end = _normalize_month(raw_end)
        if not end:
            return None
        result.update({"end_date": end, "current": False})
    return result


def _parse_education(parts: list[str]) -> dict[str, Any] | None:
    if len(parts) == 6:
        institution, degree, field, location, raw_start, raw_end = parts
    elif len(parts) == 5 and _normalize_month(parts[3]):
        institution, degree, field, raw_start, raw_end = parts
        location = ""
    else:
        return None
    institution = _safe_short(institution, maximum=200)
    degree = _safe_short(degree, maximum=200)
    field = _safe_short(field, maximum=200)
    location = _safe_short(location, maximum=300)
    start, end = _normalize_month(raw_start), _normalize_month(raw_end)
    if not institution or not degree or not start or not end:
        return None
    result: dict[str, Any] = {
        "institution": institution,
        "degree": degree,
        "start_date": start,
        "end_date": end,
    }
    if field:
        result["field_of_study"] = field
    if location:
        result["location"] = location
    return result


def _parse_certification(parts: list[str]) -> dict[str, Any] | None:
    if len(parts) not in {3, 4}:
        return None
    name, issuer, raw_issued = parts[:3]
    name = _safe_short(name, maximum=200)
    issuer = _safe_short(issuer, maximum=200)
    issued = _normalize_month(raw_issued)
    if not name or not issuer or not issued:
        return None
    result: dict[str, Any] = {"name": name, "issuer": issuer, "issued_date": issued}
    if len(parts) == 4 and _clean_text(parts[3]):
        expires = _normalize_month(parts[3])
        if not expires:
            return None
        result["expires_date"] = expires
    return result


def _extract_sections(units: list[_SourceUnit], collector: _SuggestionCollector) -> None:
    section: str | None = None
    for unit in units:
        if (
            _SECTION_STOP_PREFIX_RE.match(unit.text)
            or classify_field_safety(unit.text) is not None
        ):
            section = None
            continue
        detected = _heading(unit.text)
        if detected:
            section = detected
            continue

        inline_skills = re.match(r"^(?:technical\s+|core\s+)?skills\s*:\s*(.+)$", unit.text, re.I)
        if inline_skills:
            section = "skills"
            data = inline_skills.group(1)
        else:
            if _looks_like_other_heading(unit.text):
                section = None
                continue
            data = unit.text

        if section == "skills":
            values = re.split(r"\s*(?:,|;|\||\u2022|\u00b7)\s*", data.lstrip("-\u2022 "))
            for value in values:
                skill = _safe_short(value, maximum=100)
                if (
                    skill
                    and len(skill.split()) <= 8
                    and not _EMAIL_RE.search(skill)
                    and not _URL_RE.search(skill)
                    and not _SECTION_STOP_PREFIX_RE.match(skill)
                    and classify_field_safety(skill) is None
                ):
                    collector.add("skills", skill, unit, confidence="medium")
            continue

        if section not in {"employment", "education", "certifications"}:
            continue
        parts = [_clean_text(part) for part in data.lstrip("-\u2022 ").split("|")]
        parser = {
            "employment": _parse_employment,
            "education": _parse_education,
            "certifications": _parse_certification,
        }[section]
        parsed = parser(parts)
        if parsed is None:
            collector.warnings.add(f"{section}_entries_require_manual_review")
            continue
        collector.add(section, parsed, unit, confidence="high")


def extract_resume_suggestions(content: bytes, media_type: str) -> dict[str, Any]:
    """Extract bounded, local-only, unapproved profile suggestions.

    ``content`` must come from the verified managed-document read boundary.  The
    return value contains candidate values for preview, not an approved profile
    payload.  Unsupported or unsafe-to-parse documents return a stable reason
    instead of raising parser details that might disclose document contents.
    """
    normalized_media_type = str(media_type or "").split(";", 1)[0].strip().casefold()
    content_bytes = content if isinstance(content, bytes) else b""
    digest = hashlib.sha256(content_bytes).hexdigest()
    if not isinstance(content, bytes) or not content:
        return _result(
            status="failed", reason_code="resume_bytes_invalid",
            media_type=normalized_media_type, document_sha256=digest,
        )
    if len(content) > MAX_DOCUMENT_BYTES:
        return _result(
            status="failed", reason_code="resume_bytes_too_large",
            media_type=normalized_media_type, document_sha256=digest,
        )

    if normalized_media_type not in {DOCX_MEDIA_TYPE, PDF_MEDIA_TYPE}:
        return _result(
            status="unsupported", reason_code="resume_media_type_unsupported",
            media_type=normalized_media_type, document_sha256=digest,
        )
    if not _EXTRACTION_SLOT.acquire(blocking=False):
        return _result(
            status="failed", reason_code="resume_extraction_busy",
            media_type=normalized_media_type, document_sha256=digest,
        )
    try:
        try:
            if normalized_media_type == DOCX_MEDIA_TYPE:
                units, reason = _extract_docx_units(content)
            else:
                units, reason = _extract_pdf_units(content)
        except _ExtractionBoundExceeded as exc:
            return _result(
                status="failed", reason_code=exc.reason_code,
                media_type=normalized_media_type, document_sha256=digest,
            )
    finally:
        _EXTRACTION_SLOT.release()

    if reason is not None:
        status = "unsupported" if reason in {
            "pdf_parser_unavailable", "pdf_encrypted", "docx_parser_unavailable",
            "docx_no_extractable_text", "pdf_no_extractable_text",
        } else "failed"
        return _result(
            status=status, reason_code=reason,
            media_type=normalized_media_type, document_sha256=digest,
        )
    assert units is not None
    if not units:
        reason = (
            "pdf_no_extractable_text"
            if normalized_media_type == PDF_MEDIA_TYPE
            else "docx_no_extractable_text"
        )
        return _result(
            status="unsupported", reason_code=reason,
            media_type=normalized_media_type, document_sha256=digest,
        )

    collector = _SuggestionCollector(digest)
    _extract_contacts_and_links(units, collector)
    _extract_sections(units, collector)
    if not collector.suggestions:
        collector.warnings.add("no_supported_facts_found")
    return _result(
        status="ready", reason_code=None, media_type=normalized_media_type,
        document_sha256=digest, suggestions=collector.suggestions,
        warnings=collector.warnings, source_unit_count=len(units),
    )
