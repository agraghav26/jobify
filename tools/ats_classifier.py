"""
ATS classifier for Jobify.

Multi-layer career page discovery:
  Layer 1: Probe known ATS public APIs (Greenhouse, Lever, Ashby, Workday)
  Layer 2: Discover career pages and scan HTML for ATS signatures
  Layer 3: Manual URL override

Library-first design: core logic in importable async functions.
CLI (__main__) is a thin wrapper.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx

from core.db import (
    get_companies,
    get_company_by_name,
    get_connection,
    init_db,
    update_company,
)
from core.logger import get_logger

logger = get_logger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

REQUEST_TIMEOUT = 10.0
CONCURRENCY_LIMIT = 10

# Manual slug hints for companies with non-obvious ATS slugs.
# Keys are case-insensitive company names, values are ordered slug candidates.
SLUG_HINTS: dict[str, list[str]] = {
    "meta": ["facebook", "meta"],
    "jpmc": ["jpmorgan", "jpmorganchase", "jpmc"],
    "goldman sachs": ["goldmansachs", "goldman-sachs"],
    "de shaw": ["deshaw", "de-shaw", "deshawindia"],
    "hrt": ["hudsonrivertrading", "hrt", "hudson-river-trading"],
    "jane street": ["janestreet", "jane-street"],
    "da vinci": ["davinci", "da-vinci"],
    "nk securities": ["nksecurities", "nk-securities"],
    "squarepoint capital": ["squarepoint", "squarepointcapital", "squarepoint-capital"],
    "airbnb": ["airbnb"],
    "linkedin": ["linkedin"],
    "phonepe": ["phonepe"],
    "wayfair": ["wayfair"],
    "autodesk": ["autodesk"],
    "coindcx": ["coindcx"],
    "flexport": ["flexport"],
    "thoughtspot": ["thoughtspot"],
    "yugabyte": ["yugabyte", "yugabytedb"],
    "glean": ["gleanwork", "glean"],
    "harness": ["harnessinc", "harness"],
    "mastercard": ["mastercard"],
    "wells fargo": ["wellsfargo", "wells-fargo"],
    "bytedance": ["bytedance"],
    "doordash": ["doordashusa", "doordash"],
    "sap labs": ["sap", "saplabs", "sap-labs"],
    "palantir technologies": ["palantir", "palantir-technologies"],
    "point72": ["point72"],
    "project44": ["project44"],
}

# ATS signatures to look for in career page HTML
ATS_HTML_SIGNATURES: dict[str, str] = {
    "greenhouse.io": "greenhouse",
    "boards.greenhouse.io": "greenhouse",
    "boards-api.greenhouse.io": "greenhouse",
    "lever.co": "lever",
    "jobs.lever.co": "lever",
    "myworkdayjobs.com": "workday",
    "ashbyhq.com": "ashby",
    "icims.com": "other",
    "smartrecruiters.com": "other",
    "taleo.net": "other",
    "jobvite.com": "other",
}


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

@dataclass
class ClassificationResult:
    company_name: str
    ats_platform: str | None = None      # greenhouse, lever, ashby, workday, custom, other, None
    ats_slug: str | None = None
    career_page_url: str | None = None
    detection_method: str = "unknown"     # ats_probe, career_page_scan, manual, unknown
    job_count: int | None = None
    notes: str | None = None


# ---------------------------------------------------------------------------
# Slug generation
# ---------------------------------------------------------------------------

def generate_slugs(company_name: str) -> list[str]:
    """Generate candidate ATS slugs from a company name.

    Returns an ordered list, most likely first. Checks SLUG_HINTS first,
    then generates mechanical variations.
    """
    slugs: list[str] = []
    seen: set[str] = set()

    def _add(s: str) -> None:
        s = s.strip().lower()
        if s and s not in seen:
            seen.add(s)
            slugs.append(s)

    # Check hints first
    hints = SLUG_HINTS.get(company_name.lower(), [])
    for h in hints:
        _add(h)

    # Clean name: lowercase, keep only alphanumeric and spaces
    clean = re.sub(r"[^a-z0-9\s]", "", company_name.lower()).strip()
    words = clean.split()

    if words:
        # Concatenated: "goldmansachs"
        _add("".join(words))
        # Hyphenated: "goldman-sachs"
        _add("-".join(words))
        # First word only: "goldman"
        _add(words[0])
        # Initials: "gs" (only if multi-word)
        if len(words) > 1:
            _add("".join(w[0] for w in words))

    return slugs


# ---------------------------------------------------------------------------
# Layer 1: Known ATS API probes
# ---------------------------------------------------------------------------

async def check_greenhouse(client: httpx.AsyncClient, slug: str) -> ClassificationResult | None:
    """Probe Greenhouse public API."""
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
    try:
        resp = await client.get(url)
        if resp.status_code == 200:
            data = resp.json()
            if "jobs" in data:
                job_count = len(data["jobs"]) if isinstance(data["jobs"], list) else None
                return ClassificationResult(
                    company_name="",
                    ats_platform="greenhouse",
                    ats_slug=slug,
                    career_page_url=f"https://boards.greenhouse.io/{slug}",
                    detection_method="ats_probe",
                    job_count=job_count,
                )
    except (httpx.HTTPError, json.JSONDecodeError):
        pass
    return None


async def check_lever(client: httpx.AsyncClient, slug: str) -> ClassificationResult | None:
    """Probe Lever public API."""
    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    try:
        resp = await client.get(url)
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, list):
                return ClassificationResult(
                    company_name="",
                    ats_platform="lever",
                    ats_slug=slug,
                    career_page_url=f"https://jobs.lever.co/{slug}",
                    detection_method="ats_probe",
                    job_count=len(data),
                )
    except (httpx.HTTPError, json.JSONDecodeError):
        pass
    return None


async def check_ashby(client: httpx.AsyncClient, slug: str) -> ClassificationResult | None:
    """Probe Ashby posting API (POST endpoint)."""
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    try:
        resp = await client.post(url, json={})
        if resp.status_code == 200:
            data = resp.json()
            job_count = None
            if isinstance(data, dict) and "jobs" in data:
                job_count = len(data["jobs"]) if isinstance(data["jobs"], list) else None
            return ClassificationResult(
                company_name="",
                ats_platform="ashby",
                ats_slug=slug,
                career_page_url=f"https://jobs.ashbyhq.com/{slug}",
                detection_method="ats_probe",
                job_count=job_count,
            )
    except (httpx.HTTPError, json.JSONDecodeError):
        pass
    return None


async def check_workday(client: httpx.AsyncClient, slug: str) -> ClassificationResult | None:
    """Probe Workday subdomains (wd1 through wd5)."""
    for n in range(1, 6):
        url = f"https://{slug}.wd{n}.myworkdayjobs.com/en-US/"
        try:
            resp = await client.get(url, follow_redirects=True)
            if resp.status_code == 200:
                return ClassificationResult(
                    company_name="",
                    ats_platform="workday",
                    ats_slug=slug,
                    career_page_url=str(resp.url),
                    detection_method="ats_probe",
                    notes=f"wd{n}",
                )
        except httpx.HTTPError:
            pass
    return None


# Ordered list of ATS checkers for Layer 1
_ATS_CHECKERS = [
    ("greenhouse", check_greenhouse),
    ("lever", check_lever),
    ("ashby", check_ashby),
    ("workday", check_workday),
]


async def _probe_known_ats(
    client: httpx.AsyncClient, slugs: list[str]
) -> ClassificationResult | None:
    """Layer 1: Try all known ATS endpoints with each slug. First match wins."""
    for _name, checker in _ATS_CHECKERS:
        for slug in slugs:
            result = await checker(client, slug)
            if result:
                return result
    return None


# ---------------------------------------------------------------------------
# Layer 2: Career page discovery + HTML scanning
# ---------------------------------------------------------------------------

def _extract_ats_from_html(html: str) -> tuple[str, str | None] | None:
    """Scan HTML for known ATS signatures.

    Returns (ats_platform, extracted_slug_or_None) or None if no match.
    """
    html_lower = html.lower()
    for signature, platform in ATS_HTML_SIGNATURES.items():
        if signature in html_lower:
            # Try to extract a slug from the URL containing this signature
            slug = None
            if platform == "greenhouse":
                # Try ?for=slug param first (embed URLs), then path-based slug
                m = re.search(r"greenhouse\.io[^\"']*[?&]for=([a-z0-9_-]+)", html_lower)
                if not m:
                    m = re.search(r"boards(?:-api)?\.greenhouse\.io/(?:v1/boards/)?([a-z0-9_-]+)", html_lower)
                    if m and m.group(1) in ("embed", "js"):
                        m = None  # skip embed/js path segments
                if m:
                    slug = m.group(1)
            elif platform == "lever":
                m = re.search(r"(?:jobs|api)\.lever\.co/(?:v0/postings/)?([a-z0-9_-]+)", html_lower)
                if m:
                    slug = m.group(1)
            elif platform == "ashby":
                m = re.search(r"(?:jobs\.ashbyhq\.com|api\.ashbyhq\.com/posting-api/job-board)/([a-z0-9_-]+)", html_lower)
                if m:
                    slug = m.group(1)
            return (platform, slug)
    return None


async def _discover_career_page(
    client: httpx.AsyncClient, company_name: str, slugs: list[str]
) -> ClassificationResult | None:
    """Layer 2: Try common career page URLs, follow redirects, scan HTML."""
    url_patterns = [
        "https://careers.{slug}.com",
        "https://www.{slug}.com/careers",
        "https://{slug}.com/careers",
        "https://{slug}.com/jobs",
        "https://jobs.{slug}.com",
    ]

    for slug in slugs[:3]:  # limit to top 3 slugs to avoid too many requests
        for pattern in url_patterns:
            url = pattern.format(slug=slug)
            try:
                resp = await client.get(url, follow_redirects=True)
                if resp.status_code != 200:
                    continue

                html = resp.text
                final_url = str(resp.url)

                # Scan for ATS signatures
                ats_match = _extract_ats_from_html(html)
                if ats_match:
                    platform, extracted_slug = ats_match
                    return ClassificationResult(
                        company_name=company_name,
                        ats_platform=platform,
                        ats_slug=extracted_slug,
                        career_page_url=final_url,
                        detection_method="career_page_scan",
                    )

                # No ATS signature, but we found a career page — mark as custom
                return ClassificationResult(
                    company_name=company_name,
                    ats_platform="custom",
                    career_page_url=final_url,
                    detection_method="career_page_scan",
                )
            except httpx.HTTPError:
                continue

    return None


# ---------------------------------------------------------------------------
# Layer 3: Manual URL override
# ---------------------------------------------------------------------------

async def _manual_override(
    client: httpx.AsyncClient, company_name: str, url: str
) -> ClassificationResult:
    """Layer 3: User provides a URL. Optionally scan for ATS signatures."""
    result = ClassificationResult(
        company_name=company_name,
        career_page_url=url,
        detection_method="manual",
    )

    try:
        resp = await client.get(url, follow_redirects=True)
        if resp.status_code == 200:
            result.career_page_url = str(resp.url)
            ats_match = _extract_ats_from_html(resp.text)
            if ats_match:
                result.ats_platform, result.ats_slug = ats_match
            else:
                result.ats_platform = "custom"
    except httpx.HTTPError:
        result.ats_platform = "custom"

    return result


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------

async def classify_company(
    client: httpx.AsyncClient,
    company_name: str,
    manual_url: str | None = None,
    semaphore: asyncio.Semaphore | None = None,
) -> ClassificationResult:
    """Classify a single company through all 3 layers."""
    sem = semaphore or asyncio.Semaphore(1)

    async with sem:
        # Layer 3 (manual) takes priority if provided
        if manual_url:
            result = await _manual_override(client, company_name, manual_url)
            result.company_name = company_name
            return result

        slugs = generate_slugs(company_name)
        if not slugs:
            return ClassificationResult(company_name=company_name)

        # Layer 1: Known ATS probes
        result = await _probe_known_ats(client, slugs)
        if result:
            result.company_name = company_name
            return result

        # Layer 2: Career page discovery
        result = await _discover_career_page(client, company_name, slugs)
        if result:
            result.company_name = company_name
            return result

        # Nothing found
        return ClassificationResult(company_name=company_name)


async def classify_all(
    companies: list[dict], force: bool = False
) -> list[ClassificationResult]:
    """Classify multiple companies concurrently.

    Each entry in companies is a dict with at least 'name' and optionally
    'ats_platform' (to skip already-classified unless force=True).
    """
    sem = asyncio.Semaphore(CONCURRENCY_LIMIT)
    to_classify = []
    for c in companies:
        if not force and c.get("ats_platform"):
            continue
        to_classify.append(c["name"])

    if not to_classify:
        logger.info("No companies to classify")
        return []

    logger.info("Classifying %d companies...", len(to_classify))

    async with httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT,
        follow_redirects=False,
        headers={"User-Agent": "Jobify ATS Classifier/1.0"},
    ) as client:
        tasks = [
            classify_company(client, name, semaphore=sem)
            for name in to_classify
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

    classified = []
    for r in results:
        if isinstance(r, Exception):
            logger.error("Classification failed: %s", r)
        else:
            classified.append(r)

    return classified


# ---------------------------------------------------------------------------
# DB persistence
# ---------------------------------------------------------------------------

def save_classification(conn, result: ClassificationResult) -> None:
    """Persist a classification result to the companies table."""
    row = get_company_by_name(conn, result.company_name)
    if not row:
        logger.warning("Company not in DB, skipping: %s", result.company_name)
        return

    updates: dict = {}
    if result.ats_platform is not None:
        updates["ats_platform"] = result.ats_platform
    if result.ats_slug is not None:
        updates["ats_slug"] = result.ats_slug
    if result.career_page_url is not None:
        updates["career_page_url"] = result.career_page_url
    if result.notes is not None:
        existing_notes = row["notes"] or ""
        updates["notes"] = f"{existing_notes} [{result.detection_method}] {result.notes}".strip()
    updates["last_verified"] = datetime.now(timezone.utc).isoformat()

    if updates:
        update_company(conn, row["id"], **updates)
        logger.info("Saved: %s → %s (%s)", result.company_name,
                     result.ats_platform or "unknown", result.detection_method)


def get_classification_report(conn) -> dict[str, list[dict]]:
    """Read current classification state from DB grouped by ats_platform.

    No network calls. Dashboard can call this directly.
    """
    companies = get_companies(conn, watchlist_only=True)
    report: dict[str, list[dict]] = {}
    for c in companies:
        platform = c["ats_platform"] or "unknown"
        if platform not in report:
            report[platform] = []
        report[platform].append({
            "name": c["name"],
            "ats_slug": c["ats_slug"],
            "career_page_url": c["career_page_url"],
            "last_verified": c["last_verified"],
        })
    return report


# ---------------------------------------------------------------------------
# CLI report
# ---------------------------------------------------------------------------

def print_report(results: list[ClassificationResult]) -> None:
    """Print a human-readable classification report."""
    groups: dict[str, list[ClassificationResult]] = {}
    for r in results:
        key = r.ats_platform or "unknown"
        groups.setdefault(key, []).append(r)

    print("\n=== ATS Classification Results ===\n")

    # Print known ATS first, then custom, then unknown
    order = ["greenhouse", "lever", "ashby", "workday", "other", "custom", "unknown"]
    for platform in order:
        items = groups.get(platform, [])
        if not items:
            continue
        label = platform.upper()
        print(f"{label} ({len(items)}):")
        for r in sorted(items, key=lambda x: x.company_name):
            slug_info = f" → {r.ats_slug}" if r.ats_slug else ""
            job_info = f" ({r.job_count} jobs)" if r.job_count else ""
            method = f" [{r.detection_method}]" if r.detection_method != "ats_probe" else ""
            notes = f" {r.notes}" if r.notes else ""
            print(f"  {r.company_name:<30}{slug_info}{job_info}{method}{notes}")
        print()

    total = len(results)
    classified = sum(1 for r in results if r.ats_platform and r.ats_platform != "unknown")
    print(f"Total: {total} | Classified: {classified} | Unknown: {total - classified}\n")


def print_db_report(conn) -> None:
    """Print classification state from DB."""
    report = get_classification_report(conn)

    print("\n=== Current ATS Classifications (from DB) ===\n")
    order = ["greenhouse", "lever", "ashby", "workday", "other", "custom", "unknown"]
    total = 0
    for platform in order:
        items = report.get(platform, [])
        if not items:
            continue
        total += len(items)
        label = platform.upper()
        print(f"{label} ({len(items)}):")
        for c in sorted(items, key=lambda x: x["name"]):
            slug_info = f" → {c['ats_slug']}" if c["ats_slug"] else ""
            url_info = f" ({c['career_page_url']})" if c["career_page_url"] else ""
            print(f"  {c['name']:<30}{slug_info}{url_info}")
        print()
    print(f"Total watchlist companies: {total}\n")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Classify ATS platforms for watchlist companies")
    parser.add_argument("--force", action="store_true",
                        help="Re-classify all companies (even already classified)")
    parser.add_argument("--company", metavar="NAME",
                        help="Classify a single company")
    parser.add_argument("--url", metavar="URL",
                        help="Manual career page URL (use with --company)")
    parser.add_argument("--show", action="store_true",
                        help="Show current DB state, no network calls")
    parser.add_argument("--dry-run", action="store_true",
                        help="Probe but don't save to DB")
    args = parser.parse_args()

    init_db()
    conn = get_connection()

    try:
        if args.show:
            print_db_report(conn)
            return

        if args.company:
            # Single company mode
            result = asyncio.run(_classify_single(args.company, args.url))
            print_report([result])
            if not args.dry_run:
                save_classification(conn, result)
            return

        # Batch mode: classify all watchlist companies
        companies = get_companies(conn, watchlist_only=True)
        if not companies:
            print("No watchlist companies found. Run 'make sync-companies' first.")
            return

        company_dicts = [
            {"name": c["name"], "ats_platform": c["ats_platform"]}
            for c in companies
        ]

        results = asyncio.run(classify_all(company_dicts, force=args.force))
        print_report(results)

        if not args.dry_run:
            for r in results:
                save_classification(conn, r)
            print(f"Results saved to database.")
    finally:
        conn.close()


async def _classify_single(company_name: str, manual_url: str | None) -> ClassificationResult:
    """Helper for single-company classification from CLI."""
    async with httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT,
        headers={"User-Agent": "Jobify ATS Classifier/1.0"},
    ) as client:
        return await classify_company(client, company_name, manual_url=manual_url)


if __name__ == "__main__":
    main()
