"""Persistent company discovery domain, engine, and shared service boundary."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Awaitable, Callable
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from core.ats_contracts import (
    ATSContractError,
    SUPPORTED_ATS_PLATFORMS,
    endpoint_url,
    normalize_board_id,
    target_from_url,
    validate_endpoint_envelope,
)
from core.db import (
    _now,
    add_company,
    get_company_by_id,
    get_company_by_name,
    transaction,
    update_company,
)
from core.config import get_settings
from core.http_safety import (
    NetworkPolicyError,
    SafeHTTPClient,
    TransientHTTPError,
    UnsafeURLError,
    validate_url_syntax,
)
from core.logger import get_logger
from core.registry_sync import enqueue_registry_change, registry_sync_status


logger = get_logger(__name__)

DISCOVERY_STATES = frozenset(
    {"discovering", "ready_to_scrape", "unsupported", "needs_input", "failed"}
)
RUN_ACTIVE_STATES = frozenset({"queued", "running", "retry_wait"})
UNSUPPORTED_PLATFORMS = frozenset({"workday", "ashby", "custom", "other"})
MAX_BOARD_CANDIDATES = 5
MAX_CAREER_URLS = 4
MAX_NETWORK_TARGETS = 24
MAX_COMPANY_CONCURRENCY = 6


class DiscoveryConflictError(RuntimeError):
    pass


class ScrapeEligibilityError(RuntimeError):
    pass


@dataclass(frozen=True)
class DiscoveryEvidence:
    confidence: str
    evidence_kind: str
    origin: str
    result: str
    candidate_platform: str | None = None
    candidate_board_id: str | None = None
    candidate_url: str | None = None
    http_status: int | None = None
    payload_hash: str | None = None
    metadata: dict = field(default_factory=dict)
    observed_at: str = field(default_factory=_now)


@dataclass(frozen=True)
class DiscoveryOutcome:
    state: str
    reason_code: str
    message: str
    evidence: tuple[DiscoveryEvidence, ...]
    planned_probe_count: int
    completed_probe_count: int
    accepted_platform: str | None = None
    accepted_board_id: str | None = None
    accepted_career_page_url: str | None = None
    verification_kind: str | None = None
    proposed_platform: str | None = None
    proposed_board_id: str | None = None
    proposed_career_page_url: str | None = None
    selected_evidence_index: int | None = None
    infrastructure_exhausted: bool = False
    definitive_invalidation: bool = False


def normalize_company_name(name: str) -> str:
    clean = " ".join((name or "").split())
    if not clean:
        raise ValueError("Company name cannot be empty")
    if len(clean) > 200:
        raise ValueError("Company name must be 200 characters or fewer")
    return clean


def _safe_stored_url(url: str | None) -> str | None:
    if not url:
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    # Query values can carry tokens. Evidence records only origin/path.
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path or "/", "", ""))[:2048]


def normalize_career_url(url: str) -> str:
    """Validate a career URL and remove query values before persistence."""
    return _safe_stored_url(validate_url_syntax(url)) or ""


def _metadata_json(metadata: dict) -> str:
    encoded = json.dumps(metadata, sort_keys=True, separators=(",", ":"), default=str)
    if len(encoded) <= 8192:
        return encoded
    return json.dumps(
        {"truncated": True, "keys": sorted(str(key) for key in metadata)[:100]},
        separators=(",", ":"),
    )


def _legal_name_base(name: str) -> str:
    words = re.findall(r"[a-z0-9]+", name.casefold())
    suffixes = {"inc", "incorporated", "ltd", "limited", "llc", "plc", "corp", "corporation"}
    while words and words[-1] in suffixes:
        words.pop()
    return " ".join(words) or "company"


def generate_board_ids(company_name: str) -> list[str]:
    base = _legal_name_base(company_name)
    words = base.split()
    values = ["".join(words), "-".join(words), "_".join(words)]
    raw_words = re.findall(r"[a-z0-9]+", company_name.casefold())
    values.extend(["".join(raw_words), "-".join(raw_words)])
    result: list[str] = []
    for value in values:
        try:
            normalized = normalize_board_id(value)
        except ATSContractError:
            continue
        if normalized not in result:
            result.append(normalized)
    return result[:MAX_BOARD_CANDIDATES]


def generate_career_urls(company_name: str) -> list[str]:
    base = _legal_name_base(company_name)
    compact = "".join(base.split())
    hyphen = "-".join(base.split())
    values = [
        f"https://{compact}.com/careers",
        f"https://careers.{compact}.com/",
        f"https://jobs.{compact}.com/",
        f"https://{hyphen}.com/careers",
    ]
    result: list[str] = []
    for value in values:
        try:
            normalized = validate_url_syntax(value)
        except UnsafeURLError:
            continue
        if normalized not in result:
            result.append(normalized)
    return result[:MAX_CAREER_URLS]


def _unsupported_platform(url: str, text: str = "") -> str | None:
    host = (urlsplit(url).hostname or "").casefold()
    haystack = f"{host} {urlsplit(url).path} {text[:10000]}".casefold()
    if "ashbyhq.com" in haystack or "jobs.ashby" in haystack:
        return "ashby"
    if "myworkdayjobs.com" in haystack or "workday.com" in haystack or "workdaycdn.com" in haystack:
        return "workday"
    if "rippling.com" in haystack and ("jobs" in haystack or "careers" in haystack):
        return "custom"
    return None


def _extract_page_links(base_url: str, html: str) -> tuple[list[str], list[tuple[str, str]], list[str]]:
    soup = BeautifulSoup(html, "html.parser")
    links: list[str] = []
    attrs = (("a", "href"), ("form", "action"), ("iframe", "src"), ("script", "src"))
    for tag, attr in attrs:
        for node in soup.find_all(tag):
            value = node.get(attr)
            if isinstance(value, str) and value.strip():
                links.append(urljoin(base_url, value.strip()))
    for node in soup.find_all("link"):
        rel = node.get("rel") or []
        if "canonical" in [str(item).lower() for item in rel] and node.get("href"):
            links.append(urljoin(base_url, str(node["href"])))
    for node in soup.find_all("script", attrs={"type": "application/ld+json"}):
        if node.string:
            links.extend(re.findall(r'https?://[^"\s<>]+', node.string))
    targets: list[tuple[str, str]] = []
    unsupported: list[str] = []
    deduped: list[str] = []
    for link in links:
        if link not in deduped:
            deduped.append(link)
        target = target_from_url(link)
        if target and target not in targets:
            targets.append(target)
        platform = _unsupported_platform(link)
        if platform and platform not in unsupported:
            unsupported.append(platform)
    return deduped, targets, unsupported


async def _call_callback(callback, evidence: DiscoveryEvidence) -> None:
    if callback is None:
        return
    result = callback(evidence)
    if inspect.isawaitable(result):
        await result


async def discover_company(
    company_name: str,
    *,
    career_page_url: str | None = None,
    platform_hint: str | None = None,
    board_id: str | None = None,
    accepted_platform: str | None = None,
    accepted_board_id: str | None = None,
    resolution_accept: bool = False,
    http_client: SafeHTTPClient | None = None,
    evidence_callback: Callable[[DiscoveryEvidence], object | Awaitable[object]] | None = None,
    cancellation_check: Callable[[], bool | Awaitable[bool]] | None = None,
) -> DiscoveryOutcome:
    """Probe a deterministic bounded candidate set and return a pure outcome."""
    name = normalize_company_name(company_name)
    manual_url = normalize_career_url(career_page_url) if career_page_url else None
    hint = (platform_hint or "").strip().lower() or None
    if hint and hint not in SUPPORTED_ATS_PLATFORMS | UNSUPPORTED_PLATFORMS:
        raise ValueError("Unsupported platform hint")
    manual_board = normalize_board_id(board_id) if board_id else None
    if manual_board and hint not in SUPPORTED_ATS_PLATFORMS:
        raise ValueError("A Board ID hint requires greenhouse or lever")

    evidences: list[DiscoveryEvidence] = []
    completed = 0
    transient_failures = 0
    successful_responses = 0
    endpoint_candidates: dict[tuple[str, str], str] = {}
    if manual_board and hint:
        endpoint_candidates[(hint, manual_board)] = "manual_hint"
    if manual_url:
        extracted = target_from_url(manual_url)
        if extracted:
            endpoint_candidates.setdefault(extracted, "manual_url")
    for platform in ("greenhouse", "lever"):
        for candidate in generate_board_ids(name):
            platform_count = sum(1 for key in endpoint_candidates if key[0] == platform)
            if platform_count >= MAX_BOARD_CANDIDATES:
                break
            endpoint_candidates.setdefault((platform, candidate), "name_derived")

    page_candidates: list[tuple[str, str]] = []
    if manual_url:
        page_candidates.append((manual_url, "manual_url"))
    for value in generate_career_urls(name):
        if value not in {item[0] for item in page_candidates}:
            page_candidates.append((value, "generated_career_url"))
    page_candidates = page_candidates[: MAX_CAREER_URLS + (1 if manual_url else 0)]

    for (platform, candidate), origin in endpoint_candidates.items():
        evidence = DiscoveryEvidence(
            "guessed" if origin == "name_derived" else "manual_confirmed",
            "board_id_candidate", origin, "candidate",
            platform, candidate,
        )
        evidences.append(evidence)
        await _call_callback(evidence_callback, evidence)

    owns_client = http_client is None
    client = http_client or SafeHTTPClient()
    semaphore = asyncio.Semaphore(MAX_COMPANY_CONCURRENCY)

    async def cancelled() -> bool:
        if cancellation_check is None:
            return False
        value = cancellation_check()
        return bool(await value) if inspect.isawaitable(value) else bool(value)

    async def probe_endpoint(platform: str, candidate: str, origin: str) -> DiscoveryEvidence:
        nonlocal completed, transient_failures, successful_responses
        async with semaphore:
            if await cancelled():
                raise asyncio.CancelledError
            url = endpoint_url(platform, candidate)
            try:
                response = await client.get(url)
                completed += 1
                successful_responses += 1
                if response.status_code == 200:
                    try:
                        payload = json.loads(response.body)
                        jobs = validate_endpoint_envelope(platform, payload)
                    except (json.JSONDecodeError, UnicodeDecodeError, ATSContractError) as exc:
                        evidence = DiscoveryEvidence(
                            "guessed", "ats_endpoint", origin, "invalid_envelope",
                            platform, candidate, _safe_stored_url(url), response.status_code,
                            response.payload_hash, {"error": type(exc).__name__},
                        )
                    else:
                        confidence = "manual_confirmed" if origin.startswith("manual") else "endpoint_verified"
                        evidence = DiscoveryEvidence(
                            confidence, "ats_endpoint", origin, "verified",
                            platform, candidate, _safe_stored_url(url), response.status_code,
                            response.payload_hash, {"job_count": len(jobs)},
                        )
                else:
                    if response.status_code == 429 or response.status_code >= 500:
                        transient_failures += 1
                    evidence = DiscoveryEvidence(
                        "guessed", "ats_endpoint", origin,
                        "not_found" if response.status_code in {404, 410} else (
                            "transient_http" if response.status_code == 429 or response.status_code >= 500
                            else "http_rejected"
                        ),
                        platform, candidate, _safe_stored_url(url), response.status_code,
                        response.payload_hash,
                    )
            except (TransientHTTPError, TimeoutError) as exc:
                completed += 1
                transient_failures += 1
                evidence = DiscoveryEvidence(
                    "guessed", "ats_endpoint", origin, "network_error",
                    platform, candidate, _safe_stored_url(url),
                    metadata={"error": type(exc).__name__},
                )
            except (UnsafeURLError, NetworkPolicyError) as exc:
                completed += 1
                evidence = DiscoveryEvidence(
                    "guessed", "network_policy", origin, "blocked",
                    platform, candidate, _safe_stored_url(url),
                    metadata={"error": type(exc).__name__},
                )
            await _call_callback(evidence_callback, evidence)
            return evidence

    async def probe_page(url: str, origin: str) -> tuple[DiscoveryEvidence, list[tuple[str, str]], list[str]]:
        nonlocal completed, transient_failures, successful_responses
        async with semaphore:
            if await cancelled():
                raise asyncio.CancelledError
            try:
                response = await client.get(url)
                completed += 1
                successful_responses += 1
                if response.status_code == 200:
                    text = response.body.decode("utf-8", errors="replace")
                    _links, targets, unsupported = _extract_page_links(response.url, text)
                    direct_unsupported = _unsupported_platform(response.url, text)
                    if direct_unsupported and direct_unsupported not in unsupported:
                        unsupported.append(direct_unsupported)
                    result = "ats_links_detected" if targets else (
                        "unsupported_detected" if unsupported else "career_page_detected"
                    )
                    evidence = DiscoveryEvidence(
                        "detected", "career_page", origin, result,
                        candidate_url=_safe_stored_url(response.url),
                        http_status=response.status_code, payload_hash=response.payload_hash,
                        metadata={"supported_targets": len(targets), "unsupported": unsupported[:4]},
                    )
                else:
                    targets, unsupported = [], []
                    if response.status_code == 429 or response.status_code >= 500:
                        transient_failures += 1
                    evidence = DiscoveryEvidence(
                        "guessed", "career_page", origin,
                        "transient_http" if response.status_code == 429 or response.status_code >= 500
                        else "http_rejected",
                        candidate_url=_safe_stored_url(url), http_status=response.status_code,
                        payload_hash=response.payload_hash,
                    )
            except (TransientHTTPError, TimeoutError) as exc:
                completed += 1
                transient_failures += 1
                targets, unsupported = [], []
                evidence = DiscoveryEvidence(
                    "guessed", "career_page", origin, "network_error",
                    candidate_url=_safe_stored_url(url),
                    metadata={"error": type(exc).__name__},
                )
            except (UnsafeURLError, NetworkPolicyError) as exc:
                completed += 1
                targets, unsupported = [], []
                evidence = DiscoveryEvidence(
                    "guessed", "network_policy", origin, "blocked",
                    candidate_url=_safe_stored_url(url),
                    metadata={"error": type(exc).__name__},
                )
            await _call_callback(evidence_callback, evidence)
            return evidence, targets, unsupported

    initial_endpoints = list(endpoint_candidates.items())
    max_initial_endpoints = max(0, MAX_NETWORK_TARGETS - len(page_candidates))
    initial_endpoints = initial_endpoints[:max_initial_endpoints]
    planned = len(initial_endpoints) + len(page_candidates)
    try:
        page_results, endpoint_results = await asyncio.gather(
            asyncio.gather(*(probe_page(url, origin) for url, origin in page_candidates)),
            asyncio.gather(*(
                probe_endpoint(platform, candidate, origin)
                for (platform, candidate), origin in initial_endpoints
            )),
        )
        evidences.extend(endpoint_results)
        discovered_targets: dict[tuple[str, str], str] = {}
        unsupported_hits: list[tuple[str, str | None]] = []
        for page_evidence, targets, unsupported in page_results:
            evidences.append(page_evidence)
            for target in targets:
                if target not in endpoint_candidates:
                    discovered_targets[target] = "career_page_link"
            for platform in unsupported:
                unsupported_hits.append((platform, page_evidence.candidate_url))
        remaining = MAX_NETWORK_TARGETS - planned
        discovered_items = list(discovered_targets.items())[:remaining]
        planned += len(discovered_items)
        if discovered_items:
            extra = await asyncio.gather(*(
                probe_endpoint(platform, candidate, origin)
                for (platform, candidate), origin in discovered_items
            ))
            evidences.extend(extra)
    finally:
        if owns_client:
            await client.__aexit__(None, None, None)

    verified = [
        (index, item) for index, item in enumerate(evidences)
        if item.evidence_kind == "ats_endpoint" and item.result == "verified"
    ]
    unique_targets = {
        (item.candidate_platform, item.candidate_board_id) for _, item in verified
    }
    accepted = (
        (accepted_platform.lower(), accepted_board_id.lower())
        if accepted_platform and accepted_board_id else None
    )
    accepted_not_found = any(
        accepted == (item.candidate_platform, item.candidate_board_id)
        and item.result == "not_found" and item.http_status in {404, 410}
        for item in evidences
    )
    retained_url = manual_url or next(
        (item.candidate_url for item in evidences if item.evidence_kind == "career_page" and item.http_status == 200),
        None,
    )
    career_page_verified = any(
        item.evidence_kind == "career_page" and item.http_status == 200
        for item in evidences
    )
    if len(unique_targets) > 1:
        return DiscoveryOutcome(
            "needs_input", "multiple_verified_targets",
            "Multiple verified Board IDs were found. Choose the correct source.",
            tuple(evidences), planned, completed,
            accepted_career_page_url=retained_url,
        )
    if len(unique_targets) == 1:
        platform, candidate = next(iter(unique_targets))
        selected = next(index for index, item in verified if (
            item.candidate_platform, item.candidate_board_id
        ) == (platform, candidate))
        if unsupported_hits:
            return DiscoveryOutcome(
                "needs_input", "contradictory_platform_evidence",
                "A verified Board ID conflicts with an official unsupported career source.",
                tuple(evidences), planned, completed,
                accepted_career_page_url=retained_url,
                proposed_platform=platform, proposed_board_id=candidate,
                proposed_career_page_url=retained_url,
                selected_evidence_index=selected,
            )
        if accepted and accepted != (platform, candidate) and not resolution_accept:
            return DiscoveryOutcome(
                "needs_input", "scope_change_requires_confirmation",
                "A different verified Board ID was found. Confirm whether to use it.",
                tuple(evidences), planned, completed,
                accepted_career_page_url=retained_url,
                proposed_platform=platform, proposed_board_id=candidate,
                proposed_career_page_url=retained_url,
                selected_evidence_index=selected,
            )
        selected_item = evidences[selected]
        verification = (
            "manual_confirmed_endpoint"
            if selected_item.origin.startswith("manual") or resolution_accept
            else "endpoint_verified"
        )
        return DiscoveryOutcome(
            "ready_to_scrape", "unique_endpoint_verified",
            f"Verified {platform.title()} Board ID {candidate}.",
            tuple(evidences), planned, completed,
            accepted_platform=platform, accepted_board_id=candidate,
            accepted_career_page_url=retained_url,
            verification_kind=verification, selected_evidence_index=selected,
        )
    if unsupported_hits:
        platform, detected_url = unsupported_hits[0]
        return DiscoveryOutcome(
            "unsupported", "unsupported_platform_detected",
            f"Detected {platform.title()}; Jobify does not yet have an ingestion adapter.",
            tuple(evidences), planned, completed,
            accepted_platform=platform,
            accepted_career_page_url=manual_url or detected_url or retained_url,
            verification_kind="legacy_detected",
            definitive_invalidation=accepted_not_found,
        )
    infrastructure_exhausted = transient_failures > 0 and successful_responses == 0
    if infrastructure_exhausted:
        return DiscoveryOutcome(
            "failed", "infrastructure_exhausted",
            "Discovery could not reach the candidate sources after bounded retries.",
            tuple(evidences), planned, completed,
            accepted_career_page_url=retained_url,
            infrastructure_exhausted=True,
            definitive_invalidation=accepted_not_found,
        )
    if retained_url and career_page_verified:
        # A real career page with no known ATS signature is credible custom evidence.
        return DiscoveryOutcome(
            "unsupported", "custom_career_page_detected",
            "A career page was found, but Jobify does not support its ingestion platform.",
            tuple(evidences), planned, completed,
            accepted_platform="custom", accepted_career_page_url=retained_url,
            verification_kind="legacy_detected", definitive_invalidation=accepted_not_found,
        )
    return DiscoveryOutcome(
        "needs_input", "no_unique_target",
        "No verified source was found. Add an optional career URL or Board ID hint.",
        tuple(evidences), planned, completed,
        accepted_career_page_url=retained_url,
        definitive_invalidation=accepted_not_found,
    )


def _state_row(conn: sqlite3.Connection, company_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM company_discovery_state WHERE company_id=?", (company_id,)
    ).fetchone()
    if row is None:
        company = get_company_by_id(conn, company_id)
        if company is None:
            raise ValueError("Company not found")
        conn.execute(
            """INSERT INTO company_discovery_state (
                   company_id, state, reason_code, accepted_career_page_url,
                   config_revision, updated_at
               ) VALUES (?, 'needs_input', 'discovery_required', ?, 0, ?)""",
            (company_id, company["career_page_url"], _now()),
        )
        row = conn.execute(
            "SELECT * FROM company_discovery_state WHERE company_id=?", (company_id,)
        ).fetchone()
    return row


def _input_snapshot(
    company_name: str,
    career_page_url: str | None,
    platform_hint: str | None,
    board_id: str | None,
    *,
    resolution_accept: bool = False,
) -> dict:
    return {
        "company_name": normalize_company_name(company_name),
        "career_page_url": career_page_url,
        "platform_hint": platform_hint,
        "board_id": board_id,
        "resolution_accept": resolution_accept,
    }


def _fingerprint(snapshot: dict, config_revision: int) -> str:
    payload = {**snapshot, "config_revision": config_revision}
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _event(
    conn: sqlite3.Connection,
    company_id: int,
    *,
    kind: str,
    reason: str,
    old: sqlite3.Row | dict | None = None,
    new: sqlite3.Row | dict | None = None,
    run_id: int | None = None,
    evidence_id: int | None = None,
    scrape_id: int | None = None,
    message: str | None = None,
) -> None:
    def value(item, key):
        return item[key] if item is not None and key in item.keys() else None
    conn.execute(
        """INSERT INTO company_discovery_events (
               company_id, event_kind, old_state, new_state,
               old_platform, new_platform, old_board_id, new_board_id,
               old_career_page_url, new_career_page_url,
               run_id, evidence_id, scrape_id, reason_code, message, occurred_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            company_id, kind, value(old, "state"), value(new, "state"),
            value(old, "accepted_platform"), value(new, "accepted_platform"),
            value(old, "accepted_board_id"), value(new, "accepted_board_id"),
            value(old, "accepted_career_page_url"), value(new, "accepted_career_page_url"),
            run_id, evidence_id, scrape_id, reason, message, _now(),
        ),
    )


def enqueue_discovery(
    conn: sqlite3.Connection,
    company_id: int,
    *,
    career_page_url: str | None = None,
    platform_hint: str | None = None,
    board_id: str | None = None,
    trigger: str = "user_input",
    explicit: bool = False,
    resolution_accept: bool = False,
) -> tuple[int, bool]:
    """Queue or reuse one durable discovery request."""
    company = get_company_by_id(conn, company_id)
    if company is None:
        raise ValueError("Company not found")
    if not company["is_watchlist"]:
        raise ValueError("Paused companies cannot queue discovery")
    state = _state_row(conn, company_id)
    url = normalize_career_url(career_page_url) if career_page_url else (
        state["accepted_career_page_url"] or company["career_page_url"]
    )
    hint = (platform_hint or "").strip().lower() or None
    if hint and hint not in SUPPORTED_ATS_PLATFORMS | UNSUPPORTED_PLATFORMS:
        raise ValueError("Unsupported platform hint")
    normalized_board = normalize_board_id(board_id) if board_id else None
    if normalized_board and hint not in SUPPORTED_ATS_PLATFORMS:
        raise ValueError("A Board ID requires a Greenhouse or Lever platform hint")
    config_revision = int(state["config_revision"])
    if career_page_url and url != state["accepted_career_page_url"]:
        old_state = state
        config_revision += 1
        conn.execute(
            """UPDATE company_discovery_state
               SET accepted_career_page_url=?, config_revision=?, updated_at=?
               WHERE company_id=?""",
            (url, config_revision, _now(), company_id),
        )
        update_company(conn, company_id, career_page_url=url)
        enqueue_registry_change(
            conn, company_id=company_id, change_kind="accepted_career_url_changed"
        )
        state = _state_row(conn, company_id)
        _event(
            conn, company_id, kind="career_url_changed",
            reason="manual_career_url", old=old_state, new=state,
            message="The user supplied an accepted career page URL.",
        )
    snapshot = _input_snapshot(
        company["name"], url, hint, normalized_board,
        resolution_accept=resolution_accept,
    )
    fingerprint = _fingerprint(snapshot, config_revision)
    previous_input = conn.execute(
        """SELECT input_snapshot, input_revision FROM company_discovery_runs
           WHERE company_id=? ORDER BY id DESC LIMIT 1""",
        (company_id,),
    ).fetchone()
    input_revision = 0
    if previous_input:
        prior_snapshot = json.loads(previous_input["input_snapshot"])
        input_revision = int(previous_input["input_revision"])
        if prior_snapshot != snapshot:
            input_revision += 1
    if not explicit:
        existing = conn.execute(
            """SELECT id FROM company_discovery_runs
               WHERE company_id=? AND request_fingerprint=?
                 AND status IN ('queued','running','retry_wait','succeeded')
               ORDER BY id DESC LIMIT 1""",
            (company_id, fingerprint),
        ).fetchone()
        if existing:
            return int(existing["id"]), False
    now = _now()
    conn.execute(
        """UPDATE company_discovery_runs
           SET status='superseded', terminal_outcome='superseded', finished_at=?,
               lease_owner=NULL, lease_expires_at=NULL,
               reason_code='replaced_by_new_input', message='Superseded by newer discovery input.'
           WHERE company_id=? AND status IN ('queued','retry_wait')""",
        (now, company_id),
    )
    conn.execute(
        """UPDATE company_discovery_runs SET cancel_requested=1
           WHERE company_id=? AND status='running'""",
        (company_id,),
    )
    cursor = conn.execute(
        """INSERT INTO company_discovery_runs (
               company_id, trigger, input_snapshot, request_fingerprint,
               input_revision, config_revision, status, max_attempts,
               available_at, created_at
           ) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?)""",
        (
            company_id, trigger,
            json.dumps(snapshot, sort_keys=True, separators=(",", ":")),
            fingerprint, input_revision, config_revision,
            get_settings().discovery_max_attempts, now, now,
        ),
    )
    run_id = int(cursor.lastrowid)
    new_state = state["state"]
    reason = state["reason_code"]
    message = state["message"]
    if not state["accepted_board_id"]:
        new_state = "discovering"
        reason = "discovery_queued"
        message = "Discovery is queued."
    conn.execute(
        """UPDATE company_discovery_state
           SET state=?, reason_code=?, message=?, latest_requested_run_id=?, updated_at=?
           WHERE company_id=?""",
        (new_state, reason, message, run_id, now, company_id),
    )
    _event(
        conn, company_id, kind="discovery_queued", reason=trigger,
        old=state, new=_state_row(conn, company_id), run_id=run_id,
        message="Discovery request queued.",
    )
    return run_id, True


def add_or_reactivate_and_enqueue(
    conn: sqlite3.Connection,
    name: str,
) -> dict:
    clean = normalize_company_name(name)
    with transaction(conn):
        existing = get_company_by_name(conn, clean)
        if existing is None:
            company_id = add_company(conn, name=clean, is_watchlist=True)
            conn.execute(
                """UPDATE company_discovery_state
                   SET state='discovering', reason_code='discovery_queued',
                       message='Discovery is queued.', updated_at=? WHERE company_id=?""",
                (_now(), company_id),
            )
            enqueue_registry_change(conn, company_id=company_id, change_kind="company_added")
            action, trigger = "added", "company_added"
        else:
            company_id = int(existing["id"])
            _state_row(conn, company_id)
            if existing["is_watchlist"]:
                action, trigger = "existing", "company_added"
            else:
                update_company(conn, company_id, is_watchlist=1)
                enqueue_registry_change(conn, company_id=company_id, change_kind="reactivated")
                action, trigger = "reactivated", "reactivated"
        run_id, queued = enqueue_discovery(
            conn, company_id, trigger=trigger, explicit=action == "reactivated"
        )
    return {
        "company_id": company_id,
        "name": clean,
        "action": action,
        "run_id": run_id,
        "queued": queued,
    }


def pause_company(conn: sqlite3.Connection, company_id: int) -> None:
    with transaction(conn):
        company = get_company_by_id(conn, company_id)
        if company is None:
            raise ValueError("Company not found")
        if not company["is_watchlist"]:
            return
        update_company(conn, company_id, is_watchlist=0)
        now = _now()
        conn.execute(
            """UPDATE company_discovery_runs
               SET status='cancelled', terminal_outcome='cancelled', finished_at=?,
                   reason_code='company_paused', message='Cancelled because the company was paused.'
               WHERE company_id=? AND status IN ('queued','retry_wait')""",
            (now, company_id),
        )
        conn.execute(
            "UPDATE company_discovery_runs SET cancel_requested=1 WHERE company_id=? AND status='running'",
            (company_id,),
        )
        state = _state_row(conn, company_id)
        if state["state"] == "discovering" and not state["accepted_board_id"]:
            conn.execute(
                """UPDATE company_discovery_state
                   SET state='needs_input', reason_code='company_paused',
                       message='Discovery was cancelled because the company is paused.',
                       updated_at=? WHERE company_id=?""",
                (now, company_id),
            )
        enqueue_registry_change(conn, company_id=company_id, change_kind="company_paused")
        from core.scrape_queue import supersede_company_work_in_transaction
        supersede_company_work_in_transaction(
            conn, company_id, reason_code="company_paused"
        )


def cancel_discovery(conn: sqlite3.Connection, company_id: int) -> dict:
    with transaction(conn):
        if get_company_by_id(conn, company_id) is None:
            raise ValueError("Company not found")
        now = _now()
        conn.execute(
            """UPDATE company_discovery_runs
               SET status='cancelled', terminal_outcome='cancelled', finished_at=?,
                   reason_code='user_cancelled', message='Discovery cancelled by the user.'
               WHERE company_id=? AND status IN ('queued','retry_wait')""",
            (now, company_id),
        )
        conn.execute(
            "UPDATE company_discovery_runs SET cancel_requested=1 WHERE company_id=? AND status='running'",
            (company_id,),
        )
        state = _state_row(conn, company_id)
        if state["state"] == "discovering" and not state["accepted_board_id"]:
            conn.execute(
                """UPDATE company_discovery_state
                   SET state='needs_input', reason_code='discovery_cancelled',
                       message='Discovery was cancelled. Add input or retry.', updated_at=?
                   WHERE company_id=?""",
                (now, company_id),
            )
    return get_discovery(conn, company_id)


def store_evidence(
    conn: sqlite3.Connection,
    run_id: int,
    company_id: int,
    evidence: DiscoveryEvidence,
    *,
    planned_probe_count: int | None = None,
) -> int:
    with transaction(conn):
        cursor = conn.execute(
            """INSERT INTO company_discovery_evidence (
                   run_id, company_id, confidence, evidence_kind, origin,
                   candidate_platform, candidate_board_id, candidate_url, result,
                   http_status, payload_hash, metadata_json, observed_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run_id, company_id, evidence.confidence, evidence.evidence_kind,
                evidence.origin, evidence.candidate_platform, evidence.candidate_board_id,
                _safe_stored_url(evidence.candidate_url), evidence.result,
                evidence.http_status, evidence.payload_hash,
                _metadata_json(evidence.metadata),
                evidence.observed_at,
            ),
        )
        if evidence.evidence_kind in {"ats_endpoint", "career_page", "network_policy"}:
            if planned_probe_count is None:
                conn.execute(
                    """UPDATE company_discovery_runs
                       SET planned_probe_count=MAX(planned_probe_count, completed_probe_count+1),
                           completed_probe_count=completed_probe_count+1
                       WHERE id=?""",
                    (run_id,),
                )
            else:
                conn.execute(
                    """UPDATE company_discovery_runs
                       SET planned_probe_count=MAX(planned_probe_count, ?),
                           completed_probe_count=MIN(MAX(planned_probe_count, ?), completed_probe_count+1)
                       WHERE id=?""",
                    (planned_probe_count, planned_probe_count, run_id),
                )
        return int(cursor.lastrowid)


def apply_discovery_outcome(
    conn: sqlite3.Connection,
    run_id: int,
    outcome: DiscoveryOutcome,
    *,
    lease_owner: str | None = None,
    lease_token: str | None = None,
    lease_generation: int | None = None,
) -> str:
    """Apply a result only if the run is current and revision-matched."""
    with transaction(conn):
        run = conn.execute(
            "SELECT * FROM company_discovery_runs WHERE id=?", (run_id,)
        ).fetchone()
        if run is None:
            raise ValueError("Discovery run not found")
        if lease_owner is not None and (
            run["status"] != "running"
            or run["lease_owner"] != lease_owner
            or run["lease_token"] != lease_token
            or int(run["lease_generation"]) != int(lease_generation or -1)
        ):
            raise DiscoveryConflictError("Stale discovery worker lease")
        company_id = int(run["company_id"])
        state = _state_row(conn, company_id)
        if (
            run["cancel_requested"]
            or state["latest_requested_run_id"] != run_id
            or int(state["config_revision"]) != int(run["config_revision"])
        ):
            terminal = "cancelled" if run["cancel_requested"] else "superseded"
            conn.execute(
                """UPDATE company_discovery_runs
                   SET status=?, terminal_outcome=?, finished_at=?, lease_owner=NULL,
                       lease_token=NULL, lease_expires_at=NULL, reason_code=?, message=? WHERE id=?""",
                (
                    terminal, terminal, _now(), terminal,
                    "The result was not applied because newer input or cancellation won.", run_id,
                ),
            )
            if terminal == "cancelled" and not state["accepted_board_id"]:
                conn.execute(
                    """UPDATE company_discovery_state SET state='needs_input',
                           reason_code='discovery_cancelled',
                           message='Discovery was cancelled. Add input or retry.',
                           updated_at=? WHERE company_id=?
                             AND latest_requested_run_id=?""",
                    (_now(), company_id, run_id),
                )
            return terminal
        old = state
        now = _now()
        selected_id = None
        if outcome.selected_evidence_index is not None:
            selected = outcome.evidence[outcome.selected_evidence_index]
            selected_row = conn.execute(
                """SELECT id FROM company_discovery_evidence
                   WHERE run_id=? AND result=?
                     AND candidate_platform IS ? AND candidate_board_id IS ?
                   ORDER BY id DESC LIMIT 1""",
                (
                    run_id, selected.result, selected.candidate_platform,
                    selected.candidate_board_id,
                ),
            ).fetchone()
            if selected_row:
                selected_id = int(selected_row["id"])
        state_name = outcome.state
        accepted_platform = state["accepted_platform"]
        accepted_board = state["accepted_board_id"]
        accepted_url = outcome.accepted_career_page_url or state["accepted_career_page_url"]
        provenance = state["accepted_provenance"]
        verification = state["verification_kind"]
        verified_at = state["verified_at"]
        invalidated = int(state["invalidated"])
        proposed_platform = outcome.proposed_platform
        proposed_board = outcome.proposed_board_id
        proposed_url = outcome.proposed_career_page_url
        changed_config = False

        if outcome.state == "ready_to_scrape":
            owner = conn.execute(
                """SELECT company_id FROM source_scope_sync
                   WHERE lower(source)=? AND lower(source_scope)=?""",
                (outcome.accepted_platform, outcome.accepted_board_id),
            ).fetchone()
            if owner and int(owner["company_id"]) != company_id:
                state_name = "needs_input"
                proposed_platform = outcome.accepted_platform
                proposed_board = outcome.accepted_board_id
                proposed_url = accepted_url
                outcome = DiscoveryOutcome(
                    state_name, "source_scope_owned_by_other_company",
                    "This Board ID is already owned by another company.",
                    outcome.evidence, outcome.planned_probe_count,
                    outcome.completed_probe_count,
                    proposed_platform=proposed_platform, proposed_board_id=proposed_board,
                    proposed_career_page_url=proposed_url,
                )
            else:
                accepted_platform = outcome.accepted_platform
                accepted_board = outcome.accepted_board_id
                provenance = "manual" if outcome.verification_kind == "manual_confirmed_endpoint" else "automatic"
                verification = outcome.verification_kind
                verified_at = now
                invalidated = 0
                proposed_platform = proposed_board = proposed_url = None
                changed_config = (
                    accepted_platform != state["accepted_platform"]
                    or accepted_board != state["accepted_board_id"]
                    or accepted_url != state["accepted_career_page_url"]
                )
        elif outcome.definitive_invalidation:
            accepted_platform = accepted_board = None
            verification = verified_at = None
            invalidated = 1
            changed_config = bool(state["accepted_board_id"])
        elif state["state"] == "ready_to_scrape" and state["accepted_board_id"]:
            # Routine inconclusive/transient re-verification preserves the last
            # known good target. Only a conflict/invalidation may demote it.
            if outcome.reason_code not in {
                "scope_change_requires_confirmation", "multiple_verified_targets",
                "contradictory_platform_evidence", "source_scope_owned_by_other_company",
            }:
                state_name = "ready_to_scrape"
                proposed_platform = state["proposed_platform"]
                proposed_board = state["proposed_board_id"]
                proposed_url = state["proposed_career_page_url"]
        elif outcome.state == "unsupported":
            accepted_platform = outcome.accepted_platform
            accepted_board = None
            provenance = "automatic"
            verification = "legacy_detected"
            changed_config = accepted_url != state["accepted_career_page_url"]

        new_revision = int(state["config_revision"]) + (1 if changed_config else 0)
        conn.execute(
            """UPDATE company_discovery_state SET
                   state=?, reason_code=?, message=?, latest_applied_run_id=?,
                   accepted_platform=?, accepted_board_id=?, accepted_career_page_url=?,
                   accepted_provenance=?, verification_kind=?, verified_at=?,
                   proposed_platform=?, proposed_board_id=?, proposed_career_page_url=?,
                   proposed_evidence_id=?, invalidated=?, config_revision=?,
                   last_attempted_at=?, updated_at=?
               WHERE company_id=?""",
            (
                state_name, outcome.reason_code, outcome.message, run_id,
                accepted_platform, accepted_board, accepted_url, provenance,
                verification, verified_at, proposed_platform, proposed_board,
                proposed_url, selected_id if proposed_board else None,
                invalidated, new_revision, now, now, company_id,
            ),
        )
        if changed_config:
            update_company(
                conn, company_id, ats_platform=accepted_platform,
                ats_slug=accepted_board, career_page_url=accepted_url,
                last_verified=verified_at,
            )
            enqueue_registry_change(
                conn, company_id=company_id, change_kind="accepted_discovery_configuration"
            )
            from core.scrape_queue import supersede_company_work_in_transaction
            supersede_company_work_in_transaction(
                conn, company_id, reason_code="configuration_changed"
            )
        new = _state_row(conn, company_id)
        _event(
            conn, company_id, kind="discovery_applied", reason=outcome.reason_code,
            old=old, new=new, run_id=run_id, evidence_id=selected_id,
            message=outcome.message,
        )
        started = run["started_at"] or run["created_at"]
        try:
            duration = max(0, int((datetime.fromisoformat(now) - datetime.fromisoformat(started)).total_seconds() * 1000))
        except (ValueError, TypeError):
            duration = 0
        execution_status = "failed" if outcome.state == "failed" else "succeeded"
        terminal_outcome = outcome.state if outcome.state == "failed" else state_name
        planned_probes = max(
            int(run["planned_probe_count"]), outcome.planned_probe_count,
            outcome.completed_probe_count,
        )
        completed_probes = min(
            planned_probes,
            max(int(run["completed_probe_count"]), outcome.completed_probe_count),
        )
        conn.execute(
            """UPDATE company_discovery_runs SET
                   status=?, terminal_outcome=?, planned_probe_count=?,
                   completed_probe_count=?, selected_evidence_id=?, reason_code=?,
                   message=?, finished_at=?, duration_ms=?, lease_owner=NULL,
                   lease_token=NULL, lease_expires_at=NULL WHERE id=?""",
            (
                execution_status, terminal_outcome,
                planned_probes, completed_probes,
                selected_id, outcome.reason_code, outcome.message, now, duration, run_id,
            ),
        )
        return state_name


def resolve_proposed_target(conn: sqlite3.Connection, company_id: int, action: str) -> dict:
    if action not in {"use_candidate", "keep_current"}:
        raise ValueError("Resolution action must be use_candidate or keep_current")
    with transaction(conn):
        state = _state_row(conn, company_id)
        if not state["proposed_board_id"]:
            raise DiscoveryConflictError("There is no proposed Board ID to resolve")
        if action == "keep_current":
            if not state["accepted_board_id"]:
                raise DiscoveryConflictError("There is no verified current Board ID to keep")
            old = state
            conn.execute(
                """UPDATE company_discovery_state
                   SET state='ready_to_scrape', reason_code='proposal_rejected',
                       message='Kept the current verified Board ID.',
                       proposed_platform=NULL, proposed_board_id=NULL,
                       proposed_career_page_url=NULL, proposed_evidence_id=NULL,
                       updated_at=? WHERE company_id=?""",
                (_now(), company_id),
            )
            _event(
                conn, company_id, kind="proposal_rejected", reason="keep_current",
                old=old, new=_state_row(conn, company_id),
            )
        else:
            run_id, _ = enqueue_discovery(
                conn, company_id,
                career_page_url=state["proposed_career_page_url"],
                platform_hint=state["proposed_platform"],
                board_id=state["proposed_board_id"],
                trigger="scope_resolution", explicit=True, resolution_accept=True,
            )
            return {"company_id": company_id, "run_id": run_id, "queued": True}
    return get_discovery(conn, company_id)


def evaluate_scrape_eligibility(
    conn: sqlite3.Connection,
    company_id: int,
) -> tuple[bool, str]:
    company = get_company_by_id(conn, company_id)
    if company is None:
        return False, "company_not_found"
    state = conn.execute(
        "SELECT * FROM company_discovery_state WHERE company_id=?", (company_id,)
    ).fetchone()
    if not company["is_watchlist"]:
        return False, "company_paused"
    if state is None or state["state"] != "ready_to_scrape":
        return False, "discovery_not_ready"
    if state["accepted_platform"] not in SUPPORTED_ATS_PLATFORMS:
        return False, "unsupported_platform"
    try:
        board = normalize_board_id(state["accepted_board_id"] or "")
    except ATSContractError:
        return False, "invalid_board_id"
    if state["verification_kind"] not in {
        "endpoint_verified", "manual_confirmed_endpoint", "phase_5_2_snapshot",
    }:
        return False, "unverified_target"
    if state["invalidated"] or state["proposed_board_id"]:
        return False, "target_conflict_or_invalidation"
    if company["ats_platform"] != state["accepted_platform"] or company["ats_slug"] != board:
        logger.warning("Discovery projection mismatch for company_id=%s", company_id)
        return False, "compatibility_projection_mismatch"
    owner = conn.execute(
        """SELECT company_id FROM source_scope_sync
           WHERE lower(source)=? AND lower(source_scope)=?""",
        (state["accepted_platform"], board),
    ).fetchone()
    if owner and int(owner["company_id"]) != company_id:
        return False, "source_scope_owned_by_other_company"
    return True, "eligible"


def record_permanent_invalidation(
    conn: sqlite3.Connection,
    company_id: int,
    *,
    http_status: int,
    expected_platform: str,
    expected_board_id: str,
    expected_config_revision: int,
    scrape_id: int | None = None,
) -> None:
    if http_status not in {404, 410}:
        return
    with transaction(conn):
        state = _state_row(conn, company_id)
        if state["state"] != "ready_to_scrape":
            return
        try:
            current_board = normalize_board_id(state["accepted_board_id"] or "")
            expected_board = normalize_board_id(expected_board_id)
        except ATSContractError:
            return
        if (
            state["accepted_platform"] != (expected_platform or "").strip().lower()
            or current_board != expected_board
            or int(state["config_revision"]) != int(expected_config_revision)
        ):
            logger.info(
                "Ignored stale endpoint invalidation company_id=%s expected_revision=%s current_revision=%s",
                company_id, expected_config_revision, state["config_revision"],
            )
            return
        old = state
        conn.execute(
            """UPDATE company_discovery_state
               SET state='needs_input', reason_code='accepted_endpoint_gone',
                   message='The accepted ATS endpoint returned a permanent not-found response.',
                   invalidated=1, verified_at=NULL, updated_at=? WHERE company_id=?""",
            (_now(), company_id),
        )
        update_company(conn, company_id, last_verified=None)
        _event(
            conn, company_id, kind="endpoint_invalidated",
            reason="permanent_endpoint_not_found", old=old,
            new=_state_row(conn, company_id), scrape_id=scrape_id,
        )


def _target(state: sqlite3.Row, prefix: str) -> dict | None:
    board = state[f"{prefix}_board_id"]
    platform = state[f"{prefix}_platform"]
    url = state[f"{prefix}_career_page_url"]
    if not any((board, platform, url)):
        return None
    return {"platform": platform, "board_id": board, "career_page_url": url}


def get_discovery(
    conn: sqlite3.Connection,
    company_id: int,
    *,
    history_page: int = 1,
    per_page: int = 20,
) -> dict:
    company = get_company_by_id(conn, company_id)
    if company is None:
        raise ValueError("Company not found")
    state = _state_row(conn, company_id)
    latest_run = conn.execute(
        """SELECT * FROM company_discovery_runs WHERE company_id=?
           ORDER BY id DESC LIMIT 1""",
        (company_id,),
    ).fetchone()
    history = conn.execute(
        """SELECT * FROM company_discovery_runs WHERE company_id=?
           ORDER BY id DESC LIMIT ? OFFSET ?""",
        (company_id, per_page, (max(history_page, 1) - 1) * per_page),
    ).fetchall()
    evidence = conn.execute(
        """SELECT id, run_id, confidence, evidence_kind, origin,
                  candidate_platform, candidate_board_id, candidate_url,
                  result, http_status, metadata_json, observed_at
           FROM company_discovery_evidence WHERE company_id=?
           ORDER BY id DESC LIMIT 50""",
        (company_id,),
    ).fetchall()
    eligible, eligibility_reason = evaluate_scrape_eligibility(conn, company_id)
    next_actions: list[str] = []
    if state["proposed_board_id"]:
        next_actions.extend(["use_candidate", "keep_current"])
    elif state["state"] in {"needs_input", "failed"}:
        next_actions.extend(["provide_input", "retry_discovery"])
    elif state["state"] == "unsupported":
        next_actions.append("reverify")
    elif state["state"] == "ready_to_scrape":
        next_actions.extend(["scrape_jobs", "reverify"])
    if latest_run and latest_run["status"] in RUN_ACTIVE_STATES:
        next_actions.append("cancel")
    progress = {
        "completed": int(latest_run["completed_probe_count"]) if latest_run else 0,
        "total": int(latest_run["planned_probe_count"]) if latest_run else 0,
        "attempt": int(latest_run["attempts"]) if latest_run else 0,
        "status": latest_run["status"] if latest_run else None,
    }
    return {
        "company_id": company_id,
        "company_name": company["name"],
        "state": state["state"],
        "reason_code": state["reason_code"],
        "message": state["message"],
        "progress": progress,
        "accepted_target": _target(state, "accepted"),
        "proposed_target": _target(state, "proposed"),
        "scrape_eligible": eligible,
        "scrape_eligibility_reason": eligibility_reason,
        "last_attempted_at": state["last_attempted_at"],
        "verified_at": state["verified_at"],
        "verification_kind": state["verification_kind"],
        "accepted_provenance": state["accepted_provenance"],
        "latest_run": dict(latest_run) if latest_run else None,
        "history": [dict(row) for row in history],
        "evidence": [
            {**dict(row), "metadata": json.loads(row["metadata_json"])} for row in evidence
        ],
        "next_actions": next_actions,
        "registry_sync": registry_sync_status(conn),
    }


def companies_with_discovery(
    conn: sqlite3.Connection,
    *,
    watchlist_only: bool = False,
) -> list[dict]:
    from core.db import get_companies_with_stats

    result = []
    for company in get_companies_with_stats(conn, watchlist_only=watchlist_only):
        state = _state_row(conn, int(company["id"]))
        eligible, reason = evaluate_scrape_eligibility(conn, int(company["id"]))
        company["discovery"] = {
            "state": state["state"], "reason_code": state["reason_code"],
            "message": state["message"],
            "accepted_target": _target(state, "accepted"),
            "proposed_target": _target(state, "proposed"),
            "scrape_eligible": eligible,
            "scrape_eligibility_reason": reason,
            "last_attempted_at": state["last_attempted_at"],
            "verified_at": state["verified_at"],
            "verification_kind": state["verification_kind"],
        }
        company["registry_sync"] = registry_sync_status(conn)
        result.append(company)
    return result


def bulk_enqueue_discovery(
    conn: sqlite3.Connection,
    *,
    include_unsupported: bool = False,
) -> dict:
    counts = {
        "queued": 0, "already_active": 0, "skipped_ready": 0,
        "skipped_unsupported": 0, "skipped_paused": 0,
    }
    with transaction(conn):
        rows = conn.execute(
            """SELECT c.id, c.is_watchlist, d.state
               FROM companies c JOIN company_discovery_state d ON d.company_id=c.id
               ORDER BY c.id"""
        ).fetchall()
        for row in rows:
            if not row["is_watchlist"]:
                counts["skipped_paused"] += 1
            elif row["state"] == "ready_to_scrape":
                counts["skipped_ready"] += 1
            elif row["state"] == "unsupported" and not include_unsupported:
                counts["skipped_unsupported"] += 1
            elif row["state"] not in {"needs_input", "failed", "unsupported"}:
                counts["already_active"] += 1
            else:
                _run_id, queued = enqueue_discovery(
                    conn, int(row["id"]), trigger="bulk", explicit=True
                )
                counts["queued" if queued else "already_active"] += 1
    return counts


def discovery_summary(conn: sqlite3.Connection) -> dict:
    state_counts = {
        row[0]: int(row[1]) for row in conn.execute(
            "SELECT state, COUNT(*) FROM company_discovery_state GROUP BY state"
        )
    }
    run_counts = {
        row[0]: int(row[1]) for row in conn.execute(
            "SELECT status, COUNT(*) FROM company_discovery_runs GROUP BY status"
        )
    }
    eligible = sum(
        1 for row in conn.execute("SELECT id FROM companies")
        if evaluate_scrape_eligibility(conn, int(row[0]))[0]
    )
    lease = conn.execute(
        "SELECT * FROM background_worker_leases WHERE name='company_discovery_dispatcher'"
    ).fetchone()
    return {
        "states": {state: state_counts.get(state, 0) for state in DISCOVERY_STATES},
        "eligible_target_count": eligible,
        "queue": {
            key: run_counts.get(key, 0)
            for key in ("queued", "running", "retry_wait", "failed")
        },
        "worker_lease": dict(lease) if lease else None,
        "registry_sync": registry_sync_status(conn),
    }
