"""Private YAML company registry validation, import, and export."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import yaml

from core.db import add_company, get_companies, transaction
from core.http_safety import UnsafeURLError, validate_url_syntax


REGISTRY_VERSION = 1
ALLOWED_ATS_PLATFORMS = {
    "greenhouse", "lever", "workday", "ashby", "custom", "other", "unknown"
}
ENTRY_FIELDS = {
    "name", "watchlist", "ats_platform", "ats_slug", "career_page_url",
    "last_verified", "industry", "notes",
}


class RegistryValidationError(ValueError):
    pass


@dataclass(frozen=True)
class Registry:
    version: int
    companies: list[dict]


def _optional_text(value, field: str, index: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise RegistryValidationError(f"companies[{index}].{field} must be text or null")
    clean = value.strip()
    return clean or None


def _validate_url(value: str | None, field: str, index: int) -> str | None:
    if value is None:
        return None
    try:
        safe = validate_url_syntax(value)
        parsed = urlsplit(safe)
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    except UnsafeURLError as exc:
        raise RegistryValidationError(
            f"companies[{index}].{field} is unsafe: {exc}"
        ) from exc


def validate_registry_data(data) -> Registry:
    if not isinstance(data, dict):
        raise RegistryValidationError("Registry root must be a YAML mapping")
    if set(data) - {"version", "companies"}:
        unknown = ", ".join(sorted(set(data) - {"version", "companies"}))
        raise RegistryValidationError(f"Unknown registry fields: {unknown}")
    if data.get("version") != REGISTRY_VERSION:
        raise RegistryValidationError(f"Registry version must be {REGISTRY_VERSION}")
    entries = data.get("companies")
    if not isinstance(entries, list):
        raise RegistryValidationError("Registry companies must be a list")

    companies: list[dict] = []
    seen: set[str] = set()
    for index, raw in enumerate(entries):
        if not isinstance(raw, dict):
            raise RegistryValidationError(f"companies[{index}] must be a mapping")
        unknown = set(raw) - ENTRY_FIELDS
        if unknown:
            raise RegistryValidationError(
                f"companies[{index}] has unknown fields: {', '.join(sorted(unknown))}"
            )
        name = _optional_text(raw.get("name"), "name", index)
        if not name:
            raise RegistryValidationError(f"companies[{index}].name cannot be empty")
        folded = name.casefold()
        if folded in seen:
            raise RegistryValidationError(f"Duplicate company name: {name}")
        seen.add(folded)

        watchlist = raw.get("watchlist", True)
        if not isinstance(watchlist, bool):
            raise RegistryValidationError(f"companies[{index}].watchlist must be true or false")
        platform = _optional_text(raw.get("ats_platform"), "ats_platform", index)
        if platform:
            platform = platform.lower()
            if platform not in ALLOWED_ATS_PLATFORMS:
                raise RegistryValidationError(
                    f"companies[{index}].ats_platform is unsupported: {platform}"
                )
        career_url = _validate_url(
            _optional_text(raw.get("career_page_url"), "career_page_url", index),
            "career_page_url", index,
        )
        companies.append({
            "name": name,
            "watchlist": watchlist,
            "ats_platform": platform,
            "ats_slug": _optional_text(raw.get("ats_slug"), "ats_slug", index),
            "career_page_url": career_url,
            "last_verified": _optional_text(raw.get("last_verified"), "last_verified", index),
            "industry": _optional_text(raw.get("industry"), "industry", index),
            "notes": _optional_text(raw.get("notes"), "notes", index),
        })
    return Registry(REGISTRY_VERSION, companies)


def load_registry(path: str | Path) -> Registry:
    registry_path = Path(path)
    if not registry_path.exists():
        raise FileNotFoundError(f"Company registry not found: {registry_path}")
    try:
        data = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise RegistryValidationError(f"Invalid registry YAML: {exc}") from exc
    return validate_registry_data(data)


def registry_data_from_db(conn) -> dict:
    companies = []
    for row in get_companies(conn):
        companies.append({
            "name": row["name"],
            "watchlist": bool(row["is_watchlist"]),
            "ats_platform": row["ats_platform"],
            "ats_slug": row["ats_slug"],
            "career_page_url": row["career_page_url"],
            "last_verified": row["last_verified"],
            "industry": row["industry"],
            "notes": row["notes"],
        })
    data = {"version": REGISTRY_VERSION, "companies": companies}
    validated = validate_registry_data(data)
    # Return the same canonical representation produced when YAML is loaded.
    # Without this, harmless normalization (for example a host-only trailing
    # slash or removal of a legacy query string) looks like external registry
    # divergence and permanently trips the fail-closed conflict state.
    return {"version": validated.version, "companies": validated.companies}


def export_registry(conn, path: str | Path) -> Registry:
    data = registry_data_from_db(conn)
    registry_path = Path(path)
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    registry_path.write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    return validate_registry_data(data)


def import_registry(conn, registry: Registry) -> int:
    with transaction(conn):
        for company in registry.companies:
            company_id = add_company(
                conn,
                name=company["name"],
                ats_platform=company["ats_platform"],
                ats_slug=company["ats_slug"],
                career_page_url=company["career_page_url"],
                last_verified=company["last_verified"],
                is_watchlist=company["watchlist"],
                industry=company["industry"],
                notes=company["notes"],
            )
            platform = company["ats_platform"]
            state = "unsupported" if platform and platform not in {"greenhouse", "lever", "unknown"} else "needs_input"
            reason = "registry_unsupported_candidate" if state == "unsupported" else "registry_candidate_requires_verification"
            conn.execute(
                """UPDATE company_discovery_state SET
                       state=?, reason_code=?, message=?,
                       accepted_platform=?, accepted_board_id=?,
                       accepted_career_page_url=?, accepted_provenance=?,
                       verification_kind=?, config_revision=0, updated_at=NULL
                   WHERE company_id=?""",
                (
                    state, reason,
                    "Registry values require discovery verification before scraping.",
                    platform if state == "unsupported" else None,
                    company["ats_slug"] if state == "unsupported" else None,
                    company["career_page_url"],
                    "registry_import" if state == "unsupported" else None,
                    "legacy_detected" if state == "unsupported" else None,
                    company_id,
                ),
            )
    return len(registry.companies)
