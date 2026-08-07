"""Strict shared contracts for local reviewed autofill."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.parse import unquote, urlsplit

from core.ats_contracts import ATSContractError, normalize_board_id


_GREENHOUSE_HOSTS = frozenset({"boards.greenhouse.io", "job-boards.greenhouse.io"})
_LEVER_HOST = "jobs.lever.co"
_GREENHOUSE_JOB_ID_RE = re.compile(r"^[1-9][0-9]{0,29}$")
_LEVER_JOB_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
_EXTENSION_ORIGIN_RE = re.compile(r"^chrome-extension://[a-p]{32}$")
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


class AutofillError(ValueError):
    """Base class with a stable, non-sensitive reason code."""

    reason_code = "autofill_error"

    def __init__(self, message: str, *, reason_code: str | None = None) -> None:
        super().__init__(message)
        if reason_code is not None:
            self.reason_code = reason_code


class AutofillValidationError(AutofillError):
    reason_code = "invalid_input"


class AutofillAuthenticationError(AutofillError):
    reason_code = "authentication_failed"


class AutofillConflictError(AutofillError):
    reason_code = "state_conflict"


class AutofillNotFoundError(AutofillError):
    reason_code = "not_found"


class AutofillStaleError(AutofillError):
    reason_code = "stale_preview"


@dataclass(frozen=True)
class ApplicationTarget:
    source: str
    source_scope: str
    source_job_id: str
    origin: str
    path: str
    canonical_url: str

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(value: datetime | str | None = None) -> str:
    if value is None:
        instant = utc_now()
    elif isinstance(value, datetime):
        instant = value
    else:
        try:
            instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (TypeError, ValueError) as exc:
            raise AutofillValidationError("A valid timestamp is required") from exc
    if instant.tzinfo is None:
        raise AutofillValidationError("Timestamps must include a timezone")
    return instant.astimezone(timezone.utc).isoformat()


def parse_utc(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise AutofillValidationError("Stored UTC timestamp is invalid") from exc
    if parsed.tzinfo is None:
        raise AutofillValidationError("Stored timestamp has no timezone")
    return parsed.astimezone(timezone.utc)


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def canonical_hash(value: object) -> str:
    return sha256_text(canonical_json(value))


def row_dict(row: Any, description: Any = None) -> dict[str, Any] | None:
    if row is None:
        return None
    if hasattr(row, "keys"):
        return {key: row[key] for key in row.keys()}
    if description is None:
        raise TypeError("A cursor description is required for tuple rows")
    return {column[0]: value for column, value in zip(description, row)}


def validate_uuid(value: str, *, field: str = "ID") -> str:
    normalized = str(value or "").strip().lower()
    if not _UUID_RE.fullmatch(normalized):
        raise AutofillValidationError(f"{field} must be a UUID")
    return normalized


def validate_extension_origin(origin: str) -> str:
    normalized = str(origin or "").strip().lower().rstrip("/")
    if not _EXTENSION_ORIGIN_RE.fullmatch(normalized):
        raise AutofillValidationError(
            "Extension origin must be an exact Chromium extension origin",
            reason_code="invalid_extension_origin",
        )
    return normalized


def _safe_segment(value: str, label: str, pattern: re.Pattern[str]) -> str:
    try:
        decoded = unquote(value, errors="strict")
    except (UnicodeDecodeError, ValueError) as exc:
        raise AutofillValidationError(f"Invalid {label}") from exc
    if decoded != value or not pattern.fullmatch(decoded):
        raise AutofillValidationError(f"Unsupported {label}")
    return decoded


def parse_application_target(url: str) -> ApplicationTarget:
    """Parse only direct official Greenhouse and Lever application URLs.

    Query strings and fragments are rejected instead of silently discarded so
    an approval can be bound to one stable page identity.
    """
    raw = str(url or "").strip()
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except (ValueError, UnicodeError) as exc:
        raise AutofillValidationError("Invalid application URL") from exc
    raw_host = parsed.hostname or ""
    host = raw_host.lower()
    if (
        parsed.scheme.lower() != "https"
        or not host
        or raw_host != host
        or host.endswith(".")
        or parsed.username is not None
        or parsed.password is not None
        or port is not None
        or parsed.query
        or parsed.fragment
    ):
        raise AutofillValidationError(
            "Application URL must be a direct HTTPS ATS page without credentials, ports, query, or fragment",
            reason_code="unsupported_application_url",
        )
    if "//" in parsed.path or parsed.path.endswith("/"):
        raise AutofillValidationError(
            "Application URL path is not canonical",
            reason_code="unsupported_application_url",
        )
    parts = parsed.path.split("/")[1:]
    source: str
    scope_raw: str
    job_raw: str
    canonical_path: str
    if host in _GREENHOUSE_HOSTS and len(parts) == 3 and parts[1] == "jobs":
        source = "greenhouse"
        scope_raw, job_raw = parts[0], parts[2]
        canonical_path = f"/{scope_raw}/jobs/{job_raw}"
    elif host == _LEVER_HOST and len(parts) in {2, 3}:
        if len(parts) == 3 and parts[2] != "apply":
            raise AutofillValidationError(
                "Unsupported Lever application URL", reason_code="unsupported_application_url"
            )
        source = "lever"
        scope_raw, job_raw = parts[0], parts[1]
        canonical_path = f"/{scope_raw}/{job_raw}" + ("/apply" if len(parts) == 3 else "")
    else:
        raise AutofillValidationError(
            "Only direct official Greenhouse and Lever pages are supported",
            reason_code="unsupported_application_url",
        )
    try:
        scope = normalize_board_id(unquote(scope_raw))
    except (ATSContractError, UnicodeDecodeError, ValueError) as exc:
        raise AutofillValidationError("Invalid ATS board ID") from exc
    if scope_raw != scope:
        raise AutofillValidationError(
            "Application URL path is not canonical",
            reason_code="unsupported_application_url",
        )
    job_id = _safe_segment(
        job_raw, "source job ID",
        _GREENHOUSE_JOB_ID_RE if source == "greenhouse" else _LEVER_JOB_ID_RE,
    )
    origin = f"https://{host}"
    return ApplicationTarget(
        source=source,
        source_scope=scope,
        source_job_id=job_id,
        origin=origin,
        path=canonical_path,
        canonical_url=origin + canonical_path,
    )


def resolve_job_application_target(conn, job_id: int, url: str) -> ApplicationTarget:
    if not isinstance(job_id, int) or isinstance(job_id, bool) or job_id <= 0:
        raise AutofillValidationError("Job ID must be positive")
    cursor = conn.execute(
        "SELECT id, source, source_scope, source_job_id FROM jobs WHERE id=?", (job_id,)
    )
    row = row_dict(cursor.fetchone(), cursor.description)
    if row is None:
        raise AutofillNotFoundError("Job not found", reason_code="job_not_found")
    target = parse_application_target(url)
    expected = (
        str(row["source"]).strip().lower(),
        str(row["source_scope"]).strip().lower(),
        str(row["source_job_id"]).strip(),
    )
    actual = (target.source, target.source_scope, target.source_job_id)
    if actual != expected:
        raise AutofillConflictError(
            "Application page does not match the retained job occurrence",
            reason_code="job_target_mismatch",
        )
    return target


def bounded_mapping(value: object, *, name: str, max_bytes: int = 65536) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise AutofillValidationError(f"{name} must be an object")
    try:
        encoded = canonical_json(value).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise AutofillValidationError(f"{name} must contain JSON values") from exc
    if len(encoded) > max_bytes:
        raise AutofillValidationError(f"{name} is too large")
    return value
