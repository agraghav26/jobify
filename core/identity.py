"""Source-scoped job identity and conservative URL canonicalization."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


TRACKING_QUERY_KEYS = {
    "fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid",
}


class IdentityError(ValueError):
    pass


@dataclass(frozen=True)
class JobIdentity:
    source: str
    source_scope: str
    source_job_id: str
    identity_method: str


def _is_tracking_key(key: str) -> bool:
    lowered = key.lower()
    return lowered.startswith("utm_") or lowered in TRACKING_QUERY_KEYS


def canonicalize_job_url(url: str) -> str:
    """Canonicalize only transport/tracking details, never job semantics."""
    raw = (url or "").strip()
    try:
        parsed = urlsplit(raw)
    except ValueError as exc:
        raise IdentityError(f"Invalid job URL: {exc}") from exc
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        raise IdentityError("A stable HTTP(S) job URL is required")

    hostname = parsed.hostname.lower().rstrip(".")
    port = parsed.port
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        hostname = f"{hostname}:{port}"
    if parsed.username or parsed.password:
        raise IdentityError("Job URLs must not contain credentials")

    # Sort retained pairs so equivalent query ordering yields one identity.
    pairs = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not _is_tracking_key(key)
    ]
    pairs.sort()
    query = urlencode(pairs, doseq=True)
    path = parsed.path or "/"
    return urlunsplit((scheme, hostname, path, query, ""))


def derive_url_identity(url: str) -> str:
    canonical = canonicalize_job_url(url)
    return "url:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def resolve_job_identity(
    *,
    source: str,
    source_scope: str,
    native_job_id: str | int | None,
    job_url: str | None,
) -> JobIdentity:
    normalized_source = (source or "").strip().lower()
    normalized_scope = (source_scope or "").strip().lower()
    if not normalized_source:
        raise IdentityError("Source is required")
    if not normalized_scope:
        raise IdentityError("Source scope is required")
    native = str(native_job_id).strip() if native_job_id is not None else ""
    if native:
        return JobIdentity(
            normalized_source, normalized_scope, native, "native_id"
        )
    if job_url:
        return JobIdentity(
            normalized_source, normalized_scope, derive_url_identity(job_url),
            "canonical_url",
        )
    raise IdentityError("Record has neither a native source ID nor a stable job URL")


def urls_structurally_related(existing: str | None, incoming: str | None) -> bool:
    """Treat domain-family changes as conflicts while allowing title/path edits."""
    if not existing or not incoming:
        return True
    try:
        first = urlsplit(canonicalize_job_url(existing)).hostname or ""
        second = urlsplit(canonicalize_job_url(incoming)).hostname or ""
    except IdentityError:
        return False
    if first == second:
        return True
    first_parts = first.split(".")
    second_parts = second.split(".")
    first_family = ".".join(first_parts[-2:]) if len(first_parts) >= 2 else first
    second_family = ".".join(second_parts[-2:]) if len(second_parts) >= 2 else second
    return first_family == second_family
