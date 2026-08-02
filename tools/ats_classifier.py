"""Deprecated classifier compatibility facade over Phase 5.3 discovery.

Product callers should use :mod:`core.company_discovery`. This module retains
the old import/command name while ensuring persistence only queues durable
verification and all broad URL probing goes through the safe discovery engine.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import dataclass

import httpx
from bs4 import BeautifulSoup

from core.ats_contracts import (
    ATSContractError, endpoint_url, normalize_board_id, target_from_url,
    validate_greenhouse_envelope, validate_lever_envelope,
)
from core.company_discovery import (
    add_or_reactivate_and_enqueue, bulk_enqueue_discovery, discover_company,
    discovery_summary, enqueue_discovery, generate_board_ids,
)
from core.company_discovery_worker import CompanyDiscoveryWorker, run_until_terminal
from core.db import get_company_by_name, get_connection, init_db, transaction
from core.http_safety import SafeHTTPClient
from core.logger import get_logger


logger = get_logger(__name__)


@dataclass
class ClassificationResult:
    company_name: str
    ats_platform: str | None = None
    ats_slug: str | None = None
    career_page_url: str | None = None
    detection_method: str = "unknown"
    job_count: int | None = None
    notes: str | None = None


def generate_slugs(company_name: str) -> list[str]:
    """Deprecated name for deterministic Board ID candidates."""
    return generate_board_ids(company_name)


def _extract_ats_from_html(html: str) -> tuple[str, str | None] | None:
    soup = BeautifulSoup(html, "html.parser")
    for tag, attribute in (("a", "href"), ("iframe", "src"), ("script", "src"), ("form", "action")):
        for node in soup.find_all(tag):
            value = node.get(attribute)
            if not isinstance(value, str):
                continue
            target = target_from_url(value)
            if target:
                return target
            lowered = value.casefold()
            if "myworkdayjobs.com" in lowered or "workday.com" in lowered:
                return "workday", None
            if "ashbyhq.com" in lowered:
                return "ashby", None
    return None


async def check_greenhouse(
    client: httpx.AsyncClient, board_id: str
) -> ClassificationResult | None:
    board = normalize_board_id(board_id)
    response = await client.get(endpoint_url("greenhouse", board))
    if response.status_code != 200:
        return None
    try:
        jobs = validate_greenhouse_envelope(response.json())
    except (ATSContractError, ValueError):
        return None
    return ClassificationResult(
        company_name="", ats_platform="greenhouse", ats_slug=board,
        career_page_url=f"https://boards.greenhouse.io/{board}",
        detection_method="endpoint_verified", job_count=len(jobs),
    )


async def check_lever(
    client: httpx.AsyncClient, board_id: str
) -> ClassificationResult | None:
    board = normalize_board_id(board_id)
    response = await client.get(endpoint_url("lever", board))
    if response.status_code != 200:
        return None
    try:
        jobs = validate_lever_envelope(response.json())
    except (ATSContractError, ValueError):
        return None
    return ClassificationResult(
        company_name="", ats_platform="lever", ats_slug=board,
        career_page_url=f"https://jobs.lever.co/{board}",
        detection_method="endpoint_verified", job_count=len(jobs),
    )


async def classify_company(
    client: httpx.AsyncClient,
    company_name: str,
    manual_url: str | None = None,
    semaphore=None,
    *,
    resolver=None,
) -> ClassificationResult:
    """Deprecated no-write wrapper returning a legacy-shaped result."""
    kwargs = {"client": client}
    if resolver is not None:
        kwargs["resolver"] = resolver
    safe_client = SafeHTTPClient(**kwargs)
    if semaphore is not None:
        async with semaphore:
            outcome = await discover_company(
                company_name, career_page_url=manual_url, http_client=safe_client
            )
    else:
        outcome = await discover_company(
            company_name, career_page_url=manual_url, http_client=safe_client
        )
    return ClassificationResult(
        company_name=company_name,
        ats_platform=outcome.accepted_platform,
        ats_slug=outcome.accepted_board_id,
        career_page_url=outcome.accepted_career_page_url,
        detection_method=(
            "unknown" if outcome.reason_code == "no_unique_target" else outcome.reason_code
        ),
        notes=outcome.message,
    )


async def classify_all(
    companies: list[dict], force: bool = False
) -> list[ClassificationResult]:
    """Deprecated no-write batch wrapper using bounded serial safe engines."""
    selected = [
        item for item in companies
        if force or not item.get("ats_platform")
    ]
    results = []
    async with httpx.AsyncClient(follow_redirects=False, trust_env=False) as client:
        for item in selected:
            results.append(await classify_company(client, item["name"]))
    return results


def save_classification(conn, result: ClassificationResult) -> None:
    """Treat legacy output only as hints requiring durable verification."""
    row = get_company_by_name(conn, result.company_name)
    if not row:
        logger.warning("Company not in DB, skipping: %s", result.company_name)
        return
    platform = result.ats_platform if result.ats_platform in {
        "greenhouse", "lever", "workday", "ashby", "custom", "other",
    } else None
    board = result.ats_slug if platform in {"greenhouse", "lever"} else None
    with transaction(conn):
        enqueue_discovery(
            conn, int(row["id"]), career_page_url=result.career_page_url,
            platform_hint=platform, board_id=board,
            trigger="legacy_classify", explicit=True,
        )


def get_classification_report(conn) -> dict:
    """Deprecated report alias for persistent discovery summary."""
    return discovery_summary(conn)


async def _consume(settings, run_id: int | None) -> None:
    worker = CompanyDiscoveryWorker(
        db_path=settings.db_path, registry_path=settings.registry_path,
        backup_dir=settings.backup_dir, settings=settings,
    )
    await worker.start()
    try:
        if run_id is not None:
            print(json.dumps(
                await run_until_terminal(worker, run_id), indent=2, default=str
            ))
            return
        while True:
            conn = get_connection(settings.db_path)
            try:
                active = conn.execute(
                    """SELECT COUNT(*) FROM company_discovery_runs
                       WHERE status IN ('queued','running','retry_wait')"""
                ).fetchone()[0]
            finally:
                conn.close()
            if not active:
                return
            worker.notify()
            await asyncio.sleep(0.25)
    finally:
        await worker.stop()


def main() -> None:
    from core.config import get_settings
    from core.logger import configure_from_settings

    settings = get_settings()
    parser = argparse.ArgumentParser(description="Queue durable company source discovery")
    parser.add_argument("--force", action="store_true", help="Include unsupported companies")
    parser.add_argument("--company", help="Discover one existing or new company")
    parser.add_argument("--url", help="Optional career page URL")
    parser.add_argument("--show", action="store_true", help="Show persistent state only")
    parser.add_argument("--no-write", "--dry-run", dest="no_write", action="store_true")
    args = parser.parse_args()
    configure_from_settings(settings)
    init_db(settings.db_path, backup_dir=settings.backup_dir)
    conn = get_connection(settings.db_path)
    try:
        if args.show:
            print(json.dumps(discovery_summary(conn), indent=2, default=str))
            return
        if args.company and args.no_write:
            outcome = asyncio.run(
                discover_company(args.company, career_page_url=args.url)
            )
            print(json.dumps({
                "state": outcome.state, "reason_code": outcome.reason_code,
                "accepted_platform": outcome.accepted_platform,
                "accepted_board_id": outcome.accepted_board_id,
            }, indent=2))
            return
        if args.company:
            result = add_or_reactivate_and_enqueue(conn, args.company)
            run_id = int(result["run_id"])
            if args.url:
                with transaction(conn):
                    run_id, _ = enqueue_discovery(
                        conn, result["company_id"], career_page_url=args.url,
                        trigger="user_input", explicit=True,
                    )
            asyncio.run(_consume(settings, run_id))
            return
        if args.no_write:
            raise SystemExit("--no-write bulk discovery requires --company")
        report = bulk_enqueue_discovery(conn, include_unsupported=args.force)
        print(json.dumps(report, indent=2))
        if report["queued"]:
            asyncio.run(_consume(settings, None))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
