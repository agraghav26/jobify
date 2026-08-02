"""
Company sync tool for Jobify.

Library-first design: core logic lives in importable functions.
The __main__ block is a thin CLI wrapper.
Dashboard API (Phase 5) will call the same functions directly.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from pathlib import Path

from core.db import (
    get_companies,
    get_company_by_name,
    init_db,
    get_connection,
)
from core.company_discovery import add_or_reactivate_and_enqueue, pause_company
from core.registry_sync import (
    force_export_database_registry,
    import_registry_candidates,
)
from core.logger import get_logger

logger = get_logger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Known aliases — maps lowercase alias to canonical name.
# When the alias appears in companies.txt, it resolves to the canonical name.
COMPANY_ALIASES: dict[str, str] = {
    "gs": "Goldman Sachs",
}


@dataclass
class SyncResult:
    """Result of a sync operation."""
    added: list[str] = field(default_factory=list)
    reactivated: list[str] = field(default_factory=list)
    removed_from_watchlist: list[str] = field(default_factory=list)
    already_current: list[str] = field(default_factory=list)
    duplicates_skipped: list[str] = field(default_factory=list)
    aliases_resolved: dict[str, str] = field(default_factory=dict)


def load_companies_from_file(filepath: str) -> list[str]:
    """Read company names from a text file.

    Strips whitespace, skips blank lines, resolves known aliases,
    deduplicates (case-insensitive). Returns a clean list of names.
    """
    seen: set[str] = set()
    companies: list[str] = []
    duplicates: list[str] = []
    aliases: dict[str, str] = {}

    with open(filepath) as f:
        for line in f:
            name = line.strip()
            if not name or name.startswith("#"):
                continue

            # Resolve known aliases
            canonical = COMPANY_ALIASES.get(name.lower())
            if canonical:
                aliases[name] = canonical
                name = canonical

            lower = name.lower()
            if lower in seen:
                duplicates.append(name)
                continue
            seen.add(lower)
            companies.append(name)

    if duplicates:
        logger.warning("Duplicate entries skipped: %s", duplicates)
    if aliases:
        logger.info("Aliases resolved: %s", aliases)

    return companies


def sync_companies(conn, names: list[str], dry_run: bool = False) -> SyncResult:
    """Sync a list of company names against the database.

    - Names in list but not in DB → add with is_watchlist=True
    - Names in both → ensure is_watchlist=True
    - Names in DB but not in list → set is_watchlist=False (data preserved)

    Returns SyncResult with details of what changed.
    """
    result = SyncResult()

    # Build a set of incoming names (lowercase for comparison)
    incoming: dict[str, str] = {}  # lowercase → original
    for name in names:
        incoming[name.lower()] = name

    # Get all existing companies from DB
    existing = get_companies(conn)
    existing_map: dict[str, dict] = {}  # lowercase → {"id": ..., "is_watchlist": ...}
    for row in existing:
        existing_map[row["name"].lower()] = {
            "id": row["id"],
            "name": row["name"],
            "is_watchlist": row["is_watchlist"],
        }

    # Process incoming names
    for lower_name, original_name in incoming.items():
        if lower_name in existing_map:
            entry = existing_map[lower_name]
            if entry["is_watchlist"]:
                result.already_current.append(entry["name"])
            else:
                result.reactivated.append(entry["name"])
                if not dry_run:
                    add_or_reactivate_and_enqueue(conn, entry["name"])
                    logger.info("Reactivated: %s", entry["name"])
        else:
            result.added.append(original_name)
            if not dry_run:
                add_or_reactivate_and_enqueue(conn, original_name)
                logger.info("Added: %s", original_name)

    # Process removals: companies in DB watchlist but not in incoming list
    for lower_name, entry in existing_map.items():
        if entry["is_watchlist"] and lower_name not in incoming:
            result.removed_from_watchlist.append(entry["name"])
            if not dry_run:
                pause_company(conn, entry["id"])
                logger.info("Removed from watchlist: %s", entry["name"])

    return result


def add_single_company(conn, name: str) -> int:
    """Add one company to the watchlist. Returns company_id.

    Idempotent: if the company already exists, sets is_watchlist=True
    and returns the existing id.
    """
    result = add_or_reactivate_and_enqueue(conn, name)
    logger.info("%s: %s", result["action"].capitalize(), result["name"])
    return int(result["company_id"])


def remove_single_company(conn, name: str) -> None:
    """Remove a company from the watchlist (set is_watchlist=False).

    Does NOT delete the row — preserves jobs, ATS data, etc.
    No-op if the company doesn't exist.
    """
    existing = get_company_by_name(conn, name)
    if not existing:
        logger.warning("Company not found: %s", name)
        return
    if existing["is_watchlist"]:
        pause_company(conn, int(existing["id"]))
        logger.info("Removed from watchlist: %s", existing["name"])


def print_report(result: SyncResult) -> None:
    """Print a human-readable sync report."""
    print("\n=== Company Sync Report ===\n")
    if result.aliases_resolved:
        print(f"Aliases resolved: {result.aliases_resolved}")
    if result.duplicates_skipped:
        print(f"Duplicates skipped: {result.duplicates_skipped}")
    print(f"Added:                  {len(result.added)}")
    print(f"Reactivated:            {len(result.reactivated)}")
    print(f"Removed from watchlist: {len(result.removed_from_watchlist)}")
    print(f"Already up to date:     {len(result.already_current)}")

    if result.added:
        print(f"\n  New: {', '.join(result.added)}")
    if result.reactivated:
        print(f"\n  Reactivated: {', '.join(result.reactivated)}")
    if result.removed_from_watchlist:
        print(f"\n  Removed: {', '.join(result.removed_from_watchlist)}")
    print()


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync companies with Jobify database")
    parser.add_argument("--file", default=str(_PROJECT_ROOT / "companies.txt"),
                        help="Path to companies file (default: companies.txt)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would change without modifying the DB")
    parser.add_argument("--add", metavar="NAME", help="Add a single company to watchlist")
    parser.add_argument("--remove", metavar="NAME", help="Remove a single company from watchlist")
    parser.add_argument(
        "--registry-resolution", choices=("force-export", "import-yaml"),
        help="Explicitly resolve registry divergence in favor of SQLite or YAML",
    )
    parser.add_argument(
        "--confirm-resolution", action="store_true",
        help="Apply registry resolution (otherwise print a dry-run)",
    )
    args = parser.parse_args()

    from core.config import get_settings
    from core.logger import configure_from_settings
    settings = get_settings()
    configure_from_settings(settings)
    init_db(settings.db_path, backup_dir=settings.backup_dir)
    conn = get_connection(settings.db_path)

    try:
        if args.registry_resolution == "force-export":
            report = force_export_database_registry(
                conn, db_path=settings.db_path, registry_path=settings.registry_path,
                backup_dir=settings.backup_dir, confirm=args.confirm_resolution,
            )
            print(report)
        elif args.registry_resolution == "import-yaml":
            report = import_registry_candidates(
                conn, settings.registry_path, confirm=args.confirm_resolution
            )
            print(report)
        elif args.add:
            cid = add_single_company(conn, args.add)
            print(f"Company '{args.add}' added/activated (id={cid})")
        elif args.remove:
            remove_single_company(conn, args.remove)
            print(f"Company '{args.remove}' removed from watchlist")
        else:
            names = load_companies_from_file(args.file)
            if args.dry_run:
                print("[DRY RUN] No changes will be saved.\n")
            result = sync_companies(conn, names, dry_run=args.dry_run)
            print_report(result)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
