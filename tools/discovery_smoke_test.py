"""Intentional read-only live smoke command for the discovery engine."""

from __future__ import annotations

import argparse
import asyncio
import json

from core.company_discovery import discover_company


async def smoke(args) -> int:
    outcome = await discover_company(
        args.company, career_page_url=args.career_url,
        platform_hint=args.platform, board_id=args.board_id,
    )
    print(json.dumps({
        "company": args.company,
        "state": outcome.state,
        "reason_code": outcome.reason_code,
        "accepted_platform": outcome.accepted_platform,
        "accepted_board_id": outcome.accepted_board_id,
        "career_page_url": outcome.accepted_career_page_url,
        "planned_probes": outcome.planned_probe_count,
        "completed_probes": outcome.completed_probe_count,
    }, indent=2))
    return 0 if args.expect is None or outcome.state == args.expect else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read-only live company discovery; never opens or writes SQLite"
    )
    parser.add_argument("--company", required=True)
    parser.add_argument("--career-url")
    parser.add_argument("--platform", choices=("greenhouse", "lever"))
    parser.add_argument("--board-id")
    parser.add_argument(
        "--expect", choices=(
            "ready_to_scrape", "unsupported", "needs_input", "failed"
        ),
    )
    args = parser.parse_args()
    if bool(args.platform) != bool(args.board_id):
        parser.error("--platform and --board-id must be supplied together")
    return asyncio.run(smoke(args))


if __name__ == "__main__":
    raise SystemExit(main())
