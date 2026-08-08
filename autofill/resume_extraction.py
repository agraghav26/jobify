"""Local, deterministic resume-to-profile suggestions.

This module deliberately stops at *unapproved* suggestions.  It accepts document
bytes only after the managed-document integrity boundary has verified them and it
never persists or logs extracted text.  A caller may add safe suggestions to an
unsaved browser draft, but only the ordinary whole-profile preview and explicit
approval may merge those values into an immutable profile revision.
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
from urllib.parse import urlsplit, urlunsplit

from .field_safety import classify_field_safety


PDF_MEDIA_TYPE = "application/pdf"
DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
EXTRACTOR_VERSION = 2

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
_PUBLIC_PROFILE_URL_RE = re.compile(
    r"(?<![\w@./?=&%#-])(?P<url>(?:https://)?(?:www\.)?(?:"
    r"linkedin\.com/in/[A-Z0-9][A-Z0-9._%~-]{0,99}/?"
    r"|github\.com/[A-Z0-9](?:[A-Z0-9-]{0,37}[A-Z0-9])?/?))"
    r"(?![A-Z0-9_./~-])",
    re.I,
)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SECTION_STOP_PREFIX_RE = re.compile(
    r"^(?:email|e-mail|phone|mobile|linkedin|github|portfolio|website|"
    r"eligibility|work\s+authori[sz]ation|visa|sponsorship|compensation|salary|"
    r"gender|race|ethnicity|disability|veteran|criminal|legal)\s*[:\-]",
    re.I,
)
_EXCLUDED_FACT_LABEL_RE = re.compile(
    r"\b(?:eligibility|work\s+authori[sz]ation|authori[sz]ed\s+to\s+work|"
    r"sponsorship|compensation|salary|gender|race|ethnicity|disability|veteran|"
    r"citizenship|nationality|date\s+of\s+birth|birth\s+date|criminal\s+(?:history|"
    r"record)|legal\s+(?:status|declaration))\b|"
    r"\bvisa\b\s*(?::|-|status\b|required\b|requirement\b)",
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
    r"nov(?:ember)?|dec(?:ember)?)\.?\s+(\d{4})$",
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
_MAX_IDENTITY_HEADER_UNITS = 12
_EXPLICIT_NAME_RE = re.compile(r"^(?:full\s+name|name)\s*[:\-]\s*([^|]+?)\s*$", re.I)
_NAME_DISALLOWED_WORDS = frozenset({
    "resume", "résumé", "curriculum", "vitae", "profile", "summary", "objective",
    "engineer", "engineering", "developer", "manager", "analyst", "architect",
    "scientist", "specialist", "consultant", "director", "designer", "intern",
    "lead", "senior", "junior", "principal", "software", "data", "product",
    "project", "experience", "education", "employment", "professional", "chief",
    "officer", "president", "founder", "owner", "executive", "researcher",
    "administrator", "coordinator", "supervisor", "associate", "staff", "fellow",
    "machine", "learning", "cloud", "solutions", "systems", "technology",
    "technologies", "services", "consulting", "company", "corporation", "corp",
    "inc", "llc", "ltd", "limited", "labs", "group", "partners", "holdings",
    "enterprises", "university", "institute", "bank", "foundation", "global",
})
_NAME_HONORIFICS = frozenset({"mr", "mrs", "ms", "miss", "dr", "prof", "sir", "madam"})
_NAME_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv", "v", "esq", "phd", "md"})
_GITHUB_RESERVED_PATHS = frozenset({
    "about", "apps", "collections", "contact", "enterprise", "events", "explore",
    "features", "issues", "login", "marketplace", "new", "notifications",
    "organizations", "orgs", "pricing", "pulls", "search", "security", "settings",
    "signup", "site", "sponsors", "topics",
})
_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*\u2022\u2023\u25aa\u25cf\u25e6\u2043])\s+")
_ACTION_SENTENCE_PREFIX_RE = re.compile(
    r"^(?:achieved|built|collaborated|created|delivered|designed|developed|drove|"
    r"implemented|improved|increased|led|managed|owned|reduced|responsible|worked)\b",
    re.I,
)
_JOB_TITLE_RE = re.compile(
    r"\b(?:accountant|administrator|advisor|analyst|architect|associate|attorney|"
    r"consultant|counsel|"
    r"coordinator|developer|designer|director|engineer|executive|fellow|founder|head|"
    r"intern|junior|lead|manager|member|officer|owner|partner|president|principal|"
    r"professor|programmer|recruiter|researcher|scientist|senior|specialist|staff|"
    r"strategist|supervisor|teacher|technician|vp|sde)\b|"
    r"\b(?:product\s+owner|human\s+resources)\b",
    re.I,
)
_COMPANY_MARKER_RE = re.compile(
    r"\b(?:bank|company|consulting|corp(?:oration)?|enterprises|foundation|group|"
    r"holdings|inc|institute|labs?|limited|llc|ltd|partners|pvt|services|solutions|"
    r"systems|technologies|technology|university)\.?\b",
    re.I,
)
_EMPLOYER_DISALLOWED_SINGLE_WORDS = frozenset({
    "business", "cloud", "consulting", "data", "design", "engineering", "finance",
    "management", "marketing", "operations", "platform", "product", "program",
    "project", "research", "sales", "security", "software", "strategy", "technology",
})
_STRONG_LOCATION_VALUE_RE = re.compile(
    r"^(?:remote|hybrid|on[ -]?site|india|united\s+states(?:\s+of\s+america)?|usa|"
    r"united\s+kingdom|uk|canada|australia|new\s+zealand|singapore|germany|france|"
    r"ireland|netherlands|spain|italy|japan|china|brazil|mexico|uae|"
    r"united\s+arab\s+emirates)$",
    re.I,
)
_EXCLUDED_SKILL_VALUE_RE = re.compile(
    r"^(?:(?:[\w.]+\s+)?citizen(?:ship)?(?:\s+of\s+[\w .-]+)?|"
    r"green[\s-]*card(?:\s+holder)?|gc\s+holder|permanent\s+residen(?:t|cy)|"
    r"(?:valid\s+|open\s+|u\.?s\.?\s+)?work\s+permit(?:\s+holder)?|"
    r"employment\s+authorization(?:\s+document)?|ead|(?:stem\s+)?opt|cpt|"
    r"(?:h-?1b|h-?4|l-?1|o-?1|f-?1|j-?1|b-?[12]|b-?1\s*/\s*b-?2|tn|eb-?[123])"
    r"(?:\s+visa(?:\s+holder)?)?|"
    r"(?:valid\s+)?(?:student|dependent|work|employment|residence|resident|skilled\s+worker)\s+visa|"
    r"visa|work\s+authori[sz]ed|unrestricted\s+(?:right|authorization)\s+to\s+work|"
    r"right\s+to\s+work)\.?$",
    re.I,
)
_MONTH_TOKEN_PATTERN = (
    r"(?:\d{4}-(?:0[1-9]|1[0-2])|(?:0?[1-9]|1[0-2])[/.-]\d{4}|"
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?)\.?\s+\d{4})"
)
_DATE_RANGE_AT_END_RE = re.compile(
    rf"(?<!\w)(?P<start>{_MONTH_TOKEN_PATTERN})\s*(?:[-\u2013\u2014]|to)\s*"
    rf"(?P<end>{_MONTH_TOKEN_PATTERN}|present|current|now)\s*\.?\s*$",
    re.I,
)
_MONTH_AT_END_RE = re.compile(rf"(?<!\w)(?P<month>{_MONTH_TOKEN_PATTERN})\s*$", re.I)
_DEGREE_PREFIX_RE = re.compile(
    r"^(?P<degree>(?:"
    r"(?:associate|bachelor|master)(?:'s)?(?:\s+of\s+(?:arts|science|engineering|"
    r"technology|business(?:\s+administration)?|commerce|computer\s+applications|laws?))?"
    r"|doctor(?:ate)?(?:\s+of\s+(?:philosophy|medicine|education|science))?"
    r"|ph\.?\s*d\.?|m\.?\s*b\.?\s*a\.?|b\.?\s*tech\.?|m\.?\s*tech\.?"
    r"|b\.?\s*e\.?|m\.?\s*e\.?|b\.?\s*sc\.?|m\.?\s*sc\.?"
    r"|b\.?\s*s\.?|m\.?\s*s\.?|b\.?\s*a\.?|m\.?\s*a\.?|ll\.?\s*b\.?"
    r"|diploma))"
    r"(?:\s*(?:,|\||\bin\b)\s*|\s+)(?P<field>.+)$",
    re.I,
)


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


def _is_name_token(value: str) -> bool:
    token = value.strip().strip(".")
    if not token or len(token) > 40:
        return False
    pieces = re.split(r"[-'\u2019]", token)
    return all(piece and piece.isalpha() for piece in pieces)


def _parse_name(value: str, *, strong_header: bool) -> dict[str, str] | None:
    cleaned = _safe_short(value, maximum=120)
    if (
        not cleaned
        or _EMAIL_RE.search(cleaned)
        or _PHONE_RE.search(cleaned)
        or _LOCAL_PHONE_RE.search(cleaned)
        or _URL_RE.search(cleaned)
        or _PUBLIC_PROFILE_URL_RE.search(cleaned)
        or _EXCLUDED_FACT_LABEL_RE.search(cleaned)
        or classify_field_safety(cleaned) is not None
        or any(character in cleaned for character in "|/:@()[]{}<>=+,_")
    ):
        return None
    tokens = cleaned.split()
    minimum = 2 if strong_header else 1
    if not minimum <= len(tokens) <= 4 or not all(_is_name_token(token) for token in tokens):
        return None
    normalized_words = {token.casefold().strip(".") for token in tokens}
    if normalized_words & (_NAME_DISALLOWED_WORDS | _NAME_HONORIFICS):
        return None
    if tokens[-1].casefold().strip(".") in _NAME_SUFFIXES:
        return None
    if strong_header and not all(
        token[0].isupper() or token.strip(".").isupper() for token in tokens
    ):
        return None

    result = {"identity.first_name": tokens[0]}
    if len(tokens) >= 2:
        result["identity.last_name"] = tokens[-1]
    if len(tokens) >= 3:
        result["identity.middle_name"] = " ".join(tokens[1:-1])
    return result


def _header_contact_corrobates_name(
    parsed_name: dict[str, str],
    units: list[_SourceUnit],
) -> bool:
    name_fragments = {
        re.sub(r"[^\w]", "", value, flags=re.UNICODE).casefold()
        for path, value in parsed_name.items()
        if path in {"identity.first_name", "identity.last_name"}
    }
    name_fragments = {fragment for fragment in name_fragments if len(fragment) >= 2}
    for unit in units[1:8]:
        normalized = _clean_text(unit.text).casefold().rstrip(":")
        if _heading(unit.text) or normalized in _REFERENCE_HEADINGS:
            break
        evidence: list[str] = []
        evidence.extend(
            match.group(1).split("@", 1)[0]
            for match in _EMAIL_RE.finditer(unit.text)
        )
        for match in _PUBLIC_PROFILE_URL_RE.finditer(unit.text):
            if _profile_link_match_is_nested(unit.text, match.start()):
                continue
            evidence.append(match.group("url").rstrip(".,;:!?)]}").rsplit("/", 1)[-1])
        for candidate in evidence:
            compact = re.sub(r"[^\w]", "", candidate, flags=re.UNICODE).casefold()
            if any(fragment in compact for fragment in name_fragments):
                return True
    return False


def _extract_identity(units: list[_SourceUnit], collector: _SuggestionCollector) -> None:
    explicit: list[tuple[dict[str, str], _SourceUnit]] = []
    saw_invalid_explicit = False
    for unit in units[:_MAX_IDENTITY_HEADER_UNITS]:
        normalized = _clean_text(unit.text).casefold().rstrip(":")
        if normalized in _REFERENCE_HEADINGS:
            break
        match = _EXPLICIT_NAME_RE.fullmatch(unit.text)
        if match:
            parsed = _parse_name(match.group(1), strong_header=False)
            if parsed is None:
                saw_invalid_explicit = True
            else:
                explicit.append((parsed, unit))
            continue
        if _heading(unit.text) or normalized in _KNOWN_OTHER_HEADINGS:
            break

    unique_explicit = {_canonical(value): (value, unit) for value, unit in explicit}
    if saw_invalid_explicit or len(unique_explicit) > 1:
        collector.warnings.add("identity_name_requires_manual_review")
        return
    if unique_explicit:
        parsed, unit = next(iter(unique_explicit.values()))
        for path, value in parsed.items():
            collector.add(path, value, unit, confidence="high")
        return

    first = units[0]
    parsed = _parse_name(first.text, strong_header=True)
    if parsed is None:
        return
    if not _header_contact_corrobates_name(parsed, units):
        collector.warnings.add("identity_name_requires_manual_review")
        return
    for path, value in parsed.items():
        collector.add(path, value, first, confidence="medium")


def _normalized_public_profile_link(value: str) -> tuple[str, str] | None:
    value = value.rstrip(".,;:!?)]}")
    candidate = value if value.casefold().startswith("https://") else f"https://{value}"
    try:
        parsed = urlsplit(candidate)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme.casefold() != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or port is not None
        or parsed.query
        or parsed.fragment
    ):
        return None
    hostname = parsed.hostname.casefold()
    if hostname in {"linkedin.com", "www.linkedin.com"}:
        if not re.fullmatch(r"/in/[A-Z0-9][A-Z0-9._%~-]{0,99}/?", parsed.path, re.I):
            return None
        field_path = "links.linkedin"
    elif hostname in {"github.com", "www.github.com"}:
        if not re.fullmatch(
            r"/[A-Z0-9](?:[A-Z0-9-]{0,37}[A-Z0-9])?/?", parsed.path, re.I
        ):
            return None
        if parsed.path.strip("/").casefold() in _GITHUB_RESERVED_PATHS:
            return None
        field_path = "links.github"
    else:
        return None
    normalized = urlunsplit(("https", parsed.netloc, parsed.path, "", ""))
    return field_path, normalized


def _profile_link_match_is_nested(text: str, start: int) -> bool:
    prefix = text[:start]
    if re.search(
        r"(?:[?&][^=\s|]{1,80}|\b(?:next|redirect|return|url|uri))\s*=\s*"
        r"[\[(\"']?\s*$",
        prefix[-512:],
        re.I,
    ):
        return True
    prefix_token_match = re.search(r"\S*$", prefix)
    prefix_token = prefix_token_match.group(0) if prefix_token_match else ""
    return any(marker in prefix_token.casefold() for marker in ("://", "?", "=", "&", "%"))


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

        for match in _PUBLIC_PROFILE_URL_RE.finditer(unit.text):
            if _profile_link_match_is_nested(unit.text, match.start()):
                continue
            normalized_link = _normalized_public_profile_link(
                match.group("url").rstrip(".,;:!?)]}")
            )
            if normalized_link is not None:
                field_path, url = normalized_link
                collector.add(field_path, url, unit)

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
                continue
            elif hostname in {"github.com", "www.github.com"} and parsed.path.strip("/"):
                continue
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


def _combined_evidence_unit(first: _SourceUnit, second: _SourceUnit) -> _SourceUnit:
    return _SourceUnit(
        text=f"{first.text}\n{second.text}",
        locator=f"{first.locator}+{second.locator}",
    )


def _split_date_range_at_end(
    value: str,
    *,
    allow_current: bool,
) -> tuple[str, str, str | None, bool] | None:
    cleaned = _clean_text(value)
    match = _DATE_RANGE_AT_END_RE.search(cleaned)
    if match is None:
        return None
    prefix = cleaned[:match.start()].rstrip(" ,|:-\u2013\u2014")
    start = _normalize_month(match.group("start"))
    raw_end = _clean_text(match.group("end")).casefold()
    current = raw_end in _CURRENT_MARKERS
    if not prefix or not start or (current and not allow_current):
        return None
    if current:
        return prefix, start, None, True
    end = _normalize_month(raw_end)
    if not end or end < start:
        return None
    return prefix, start, end, False


def _split_month_at_end(value: str) -> tuple[str, str] | None:
    cleaned = _clean_text(value)
    if cleaned.endswith(".") and not cleaned.endswith(".."):
        cleaned = cleaned[:-1].rstrip()
    match = _MONTH_AT_END_RE.search(cleaned)
    if match is None:
        return None
    prefix = cleaned[:match.start()].rstrip(" ,|:-\u2013\u2014")
    month = _normalize_month(match.group("month"))
    if not prefix or not month:
        return None
    return prefix, month


def _safe_repeat_line(
    value: str,
    *,
    maximum: int,
    max_words: int,
    reject_action_sentence: bool = False,
    allow_terminal_period: bool = False,
) -> str | None:
    if (
        _BULLET_PREFIX_RE.match(value)
        or _SECTION_STOP_PREFIX_RE.match(value)
        or _EXCLUDED_FACT_LABEL_RE.search(value)
        or classify_field_safety(value) is not None
        or _EMAIL_RE.search(value)
        or _PHONE_RE.search(value)
        or _URL_RE.search(value)
        or _PUBLIC_PROFILE_URL_RE.search(value)
    ):
        return None
    cleaned = _safe_short(value, maximum=maximum)
    if (
        not cleaned
        or len(cleaned.split()) > max_words
        or cleaned.endswith((";", ":"))
        or (cleaned.endswith(".") and not allow_terminal_period)
        or (reject_action_sentence and _ACTION_SENTENCE_PREFIX_RE.match(cleaned))
    ):
        return None
    return cleaned


def _looks_like_job_title(value: str) -> bool:
    cleaned = _clean_text(value)
    return bool(
        cleaned
        and len(cleaned.split()) <= 14
        and _JOB_TITLE_RE.search(cleaned)
        and not _ACTION_SENTENCE_PREFIX_RE.match(cleaned)
    )


def _looks_like_strong_employer(value: str) -> bool:
    cleaned = _clean_text(value).rstrip(".")
    if not cleaned or _looks_like_job_title(cleaned):
        return False
    if _COMPANY_MARKER_RE.search(cleaned):
        return True
    tokens = cleaned.split()
    return bool(
        len(tokens) == 1
        and cleaned.casefold() not in _EMPLOYER_DISALLOWED_SINGLE_WORDS
        and any(character.isalpha() for character in cleaned)
    )


def _strong_comma_location(parts: list[str]) -> str | None:
    if not parts or not all(parts):
        return None
    if len(parts) == 1 and _STRONG_LOCATION_VALUE_RE.fullmatch(parts[0]):
        return parts[0]
    if len(parts) == 2 and (
        _STRONG_LOCATION_VALUE_RE.fullmatch(parts[-1])
        or re.fullmatch(r"[A-Z]{2,3}", parts[-1])
    ):
        return ", ".join(parts)
    return None


def _parse_multiline_employment(
    employer_line: str,
    detail_line: str,
) -> dict[str, Any] | None:
    if "|" in employer_line or _DATE_RANGE_AT_END_RE.search(employer_line):
        return None
    employer = _safe_repeat_line(
        employer_line,
        maximum=200,
        max_words=16,
        reject_action_sentence=True,
        allow_terminal_period=True,
    )
    date_range = _split_date_range_at_end(detail_line, allow_current=True)
    if (
        not employer
        or not _looks_like_strong_employer(employer)
        or date_range is None
        or _BULLET_PREFIX_RE.match(detail_line)
    ):
        return None
    details, start, end, current = date_range

    location = ""
    if "|" in details:
        detail_parts = [_clean_text(part) for part in details.split("|")]
        if len(detail_parts) not in {1, 2} or not all(detail_parts):
            return None
        title = detail_parts[0]
        if len(detail_parts) == 2:
            location = detail_parts[1]
    else:
        dash_parts = re.split(r"\s+[\u2013\u2014]\s+", details)
        if len(dash_parts) == 2:
            title, location = map(_clean_text, dash_parts)
        elif len(dash_parts) == 1:
            comma_parts = [_clean_text(part) for part in details.split(",")]
            if len(comma_parts) == 1:
                title = comma_parts[0]
            elif 2 <= len(comma_parts) <= 3 and all(comma_parts):
                title = comma_parts[0]
                strong_location = _strong_comma_location(comma_parts[1:])
                if strong_location:
                    location = strong_location
                elif _looks_like_job_title(details):
                    # A comma qualifier such as "VP, Engineering" is title
                    # text, not reliable location evidence.
                    title = details
                else:
                    return None
            else:
                return None
        else:
            return None

    title = _safe_repeat_line(
        title, maximum=200, max_words=14, reject_action_sentence=True
    )
    location = _safe_short(location, maximum=300)
    if not title or not _looks_like_job_title(title):
        return None
    result: dict[str, Any] = {
        "employer": employer,
        "title": title,
        "start_date": start,
    }
    if location:
        result["location"] = location
    if current:
        result["current"] = True
    else:
        result.update({"end_date": end, "current": False})
    return result


def _institution_and_location(value: str) -> tuple[str, str] | None:
    if "|" in value:
        pieces = [_clean_text(part) for part in value.split("|")]
        if len(pieces) != 2 or not all(pieces):
            return None
        raw_institution, raw_location = pieces
    else:
        pieces = [_clean_text(part) for part in value.split(",")]
        if len(pieces) >= 3 and all(pieces):
            raw_institution = ", ".join(pieces[:-2])
            raw_location = ", ".join(pieces[-2:])
        else:
            # A single comma is commonly part of an institution's proper name.
            raw_institution, raw_location = _clean_text(value), ""
    institution = _safe_repeat_line(raw_institution, maximum=200, max_words=24)
    location = _safe_short(raw_location, maximum=300)
    if not institution:
        return None
    return institution, location or ""


def _degree_and_field(value: str) -> tuple[str, str] | None:
    cleaned = _clean_text(value)
    if "|" in cleaned:
        pieces = [_clean_text(part) for part in cleaned.split("|")]
        if len(pieces) != 2 or not all(pieces):
            return None
        raw_degree, raw_field = pieces
    elif "," in cleaned:
        pieces = [_clean_text(part) for part in cleaned.split(",")]
        if len(pieces) != 2 or not all(pieces):
            return None
        raw_degree, raw_field = pieces
    else:
        match = _DEGREE_PREFIX_RE.fullmatch(cleaned)
        if match is None:
            return None
        raw_degree, raw_field = match.group("degree"), match.group("field")
    degree = _safe_short(raw_degree, maximum=200)
    field = _safe_short(raw_field, maximum=200)
    if not degree or not field or classify_field_safety(cleaned) is not None:
        return None
    return degree, field


def _parse_multiline_education(
    institution_line: str,
    detail_line: str,
) -> dict[str, Any] | None:
    if _BULLET_PREFIX_RE.match(detail_line):
        return None
    institution_parts = _institution_and_location(institution_line)
    date_range = _split_date_range_at_end(detail_line, allow_current=False)
    if institution_parts is None or date_range is None:
        return None
    details, start, end, _current = date_range
    degree_parts = _degree_and_field(details)
    if degree_parts is None or end is None:
        return None
    institution, location = institution_parts
    degree, field = degree_parts
    result: dict[str, Any] = {
        "institution": institution,
        "degree": degree,
        "field_of_study": field,
        "start_date": start,
        "end_date": end,
    }
    if location:
        result["location"] = location
    return result


def _parse_multiline_certification(
    name_line: str,
    issuer_line: str,
) -> dict[str, Any] | None:
    if "|" in name_line or _DATE_RANGE_AT_END_RE.search(name_line):
        return None
    name = _safe_repeat_line(name_line, maximum=200, max_words=20)
    if not name or _BULLET_PREFIX_RE.match(issuer_line):
        return None
    if "|" in issuer_line:
        parts = [_clean_text(part) for part in issuer_line.split("|")]
        return _parse_certification([name, *parts])

    date_range = _split_date_range_at_end(issuer_line, allow_current=False)
    if date_range is not None:
        issuer, issued, expires, _current = date_range
        if expires is None:
            return None
        issuer = _safe_repeat_line(issuer, maximum=200, max_words=20)
        if not issuer:
            return None
        return {
            "name": name,
            "issuer": issuer,
            "issued_date": issued,
            "expires_date": expires,
        }

    issued_parts = _split_month_at_end(issuer_line)
    if issued_parts is None:
        return None
    issuer, issued = issued_parts
    issuer = _safe_repeat_line(issuer, maximum=200, max_words=20)
    if not issuer:
        return None
    return {"name": name, "issuer": issuer, "issued_date": issued}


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
    unit_number = 0
    successful_repeat_sections: set[str] = set()
    repeat_parsers = {
        "employment": _parse_employment,
        "education": _parse_education,
        "certifications": _parse_certification,
    }
    multiline_parsers = {
        "employment": _parse_multiline_employment,
        "education": _parse_multiline_education,
        "certifications": _parse_multiline_certification,
    }
    while unit_number < len(units):
        unit = units[unit_number]
        if (
            _SECTION_STOP_PREFIX_RE.match(unit.text)
            or classify_field_safety(unit.text) is not None
        ):
            section = None
            unit_number += 1
            continue
        detected = _heading(unit.text)
        if detected:
            section = detected
            unit_number += 1
            continue

        inline_skills = re.match(r"^(?:technical\s+|core\s+)?skills\s*:\s*(.+)$", unit.text, re.I)
        if inline_skills:
            section = "skills"
            data = inline_skills.group(1)
        else:
            normalized = _clean_text(unit.text).casefold().rstrip(":")
            if normalized in _KNOWN_OTHER_HEADINGS:
                section = None
                unit_number += 1
                continue
            data = unit.text

        if section == "skills":
            if not inline_skills and _looks_like_other_heading(unit.text):
                section = None
                unit_number += 1
                continue
            values = re.split(r"\s*(?:,|;|\||\u2022|\u00b7)\s*", data.lstrip("-\u2022 "))
            for value in values:
                skill = _safe_short(value, maximum=100)
                if (
                    skill
                    and len(skill.split()) <= 8
                    and not _EMAIL_RE.search(skill)
                    and not _URL_RE.search(skill)
                    and not _SECTION_STOP_PREFIX_RE.match(skill)
                    and not _EXCLUDED_FACT_LABEL_RE.search(skill)
                    and not _EXCLUDED_SKILL_VALUE_RE.fullmatch(skill)
                    and classify_field_safety(skill) is None
                ):
                    collector.add("skills", skill, unit, confidence="medium")
            unit_number += 1
            continue

        if section not in repeat_parsers:
            unit_number += 1
            continue

        if _EXCLUDED_FACT_LABEL_RE.search(data):
            section = None
            unit_number += 1
            continue

        if _BULLET_PREFIX_RE.match(data):
            unit_number += 1
            continue

        # The original explicit pipe contract stays the highest-confidence path.
        if "|" in data:
            parts = [_clean_text(part) for part in data.lstrip("-\u2022 ").split("|")]
            parsed = repeat_parsers[section](parts)
            if parsed is None:
                collector.warnings.add(f"{section}_entries_require_manual_review")
            else:
                collector.add(section, parsed, unit, confidence="high")
                successful_repeat_sections.add(section)
                unit_number += 1
                continue

        # Unknown short all-uppercase lines are section boundaries, never an
        # employer, institution, or certification name inferred from lookahead.
        if _looks_like_other_heading(unit.text):
            section = None
            unit_number += 1
            continue

        parsed = None
        next_unit: _SourceUnit | None = None
        candidate_looked_structured = False
        if unit_number + 1 < len(units):
            candidate = units[unit_number + 1]
            candidate_normalized = _clean_text(candidate.text).casefold().rstrip(":")
            if (
                not _heading(candidate.text)
                and candidate_normalized not in _KNOWN_OTHER_HEADINGS
                and not _looks_like_other_heading(candidate.text)
                and not _SECTION_STOP_PREFIX_RE.match(candidate.text)
                and not _EXCLUDED_FACT_LABEL_RE.search(candidate.text)
                and classify_field_safety(candidate.text) is None
            ):
                candidate_looked_structured = bool(
                    _DATE_RANGE_AT_END_RE.search(candidate.text)
                    or (section == "certifications" and _MONTH_AT_END_RE.search(candidate.text))
                )
                parsed = multiline_parsers[section](data, candidate.text)
                if parsed is not None:
                    next_unit = candidate

        if parsed is not None and next_unit is not None:
            collector.add(
                section,
                parsed,
                _combined_evidence_unit(unit, next_unit),
                confidence="medium",
            )
            successful_repeat_sections.add(section)
            unit_number += 2
            continue

        if (
            "|" in data
            or candidate_looked_structured
            or section == "certifications"
            or section not in successful_repeat_sections
        ):
            collector.warnings.add(f"{section}_entries_require_manual_review")
        unit_number += 1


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
    _extract_identity(units, collector)
    _extract_contacts_and_links(units, collector)
    _extract_sections(units, collector)
    if not collector.suggestions:
        collector.warnings.add("no_supported_facts_found")
    return _result(
        status="ready", reason_code=None, media_type=normalized_media_type,
        document_sha256=digest, suggestions=collector.suggestions,
        warnings=collector.warnings, source_unit_count=len(units),
    )
