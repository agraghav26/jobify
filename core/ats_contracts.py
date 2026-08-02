"""Shared strict contracts for supported ATS board endpoints."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, quote, urlsplit


SUPPORTED_ATS_PLATFORMS = frozenset({"greenhouse", "lever"})
_BOARD_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,99}$")


class ATSContractError(ValueError):
    """An ATS identifier or response does not satisfy Jobify's contract."""


def normalize_board_id(value: str) -> str:
    board_id = (value or "").strip().lower()
    if not _BOARD_ID_RE.fullmatch(board_id):
        raise ATSContractError(
            "Board ID must contain only lowercase letters, numbers, underscores, or hyphens"
        )
    return board_id


def normalize_platform(value: str) -> str:
    platform = (value or "").strip().lower()
    if platform not in SUPPORTED_ATS_PLATFORMS:
        raise ATSContractError("Platform must be greenhouse or lever")
    return platform


def endpoint_url(platform: str, board_id: str) -> str:
    platform = normalize_platform(platform)
    board_id = normalize_board_id(board_id)
    encoded = quote(board_id, safe="")
    if platform == "greenhouse":
        return f"https://boards-api.greenhouse.io/v1/boards/{encoded}/jobs"
    return f"https://api.lever.co/v0/postings/{encoded}?mode=json"


def validate_greenhouse_envelope(payload: object) -> list:
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ATSContractError("Greenhouse response must be an object containing a jobs list")
    return payload["jobs"]


def validate_lever_envelope(payload: object) -> list:
    if not isinstance(payload, list):
        raise ATSContractError("Lever response must be a top-level list")
    return payload


def validate_endpoint_envelope(platform: str, payload: object) -> list:
    platform = normalize_platform(platform)
    if platform == "greenhouse":
        return validate_greenhouse_envelope(payload)
    return validate_lever_envelope(payload)


def target_from_url(url: str) -> tuple[str, str] | None:
    """Extract an exact supported ATS Board ID from a recognized public URL."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower().rstrip(".")
    parts = [part for part in parsed.path.split("/") if part]
    candidate: tuple[str, str] | None = None
    if host in {"boards.greenhouse.io", "job-boards.greenhouse.io"} and parts:
        if parts[0] == "embed":
            board_values = parse_qs(parsed.query).get("for", [])
            if board_values:
                candidate = ("greenhouse", board_values[0])
        else:
            candidate = ("greenhouse", parts[0])
    elif host == "boards-api.greenhouse.io" and len(parts) >= 3 and parts[:2] == ["v1", "boards"]:
        candidate = ("greenhouse", parts[2])
    elif host == "jobs.lever.co" and parts:
        candidate = ("lever", parts[0])
    elif host == "api.lever.co" and len(parts) >= 3 and parts[:2] == ["v0", "postings"]:
        candidate = ("lever", parts[2])
    if candidate:
        try:
            return candidate[0], normalize_board_id(candidate[1])
        except ATSContractError:
            return None
    return None
