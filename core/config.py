"""Single, cached configuration source for Jobify.

Environment variables are loaded before any file logger is installed.  Runtime
paths are absolute, so CLIs, the dashboard, migrations, scrapers, and AI call
logging all address the same files regardless of the current working directory.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from dotenv import dotenv_values


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SUPPORTED_AI_PROVIDERS = {"anthropic", "openai", "ollama"}


def _runtime_path(value: str | None, default: str) -> Path:
    path = Path(value or default).expanduser()
    return path if path.is_absolute() else PROJECT_ROOT / path


def _loopback_origin(value: str | None) -> str:
    """Validate the one exact HTTP origin used by the local dashboard bridge."""
    origin = (value or "http://127.0.0.1:8000").strip().rstrip("/")
    parsed = urlsplit(origin)
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or parsed.port is None
    ):
        raise ValueError(
            "AUTOFILL_DASHBOARD_ORIGIN must be an exact http://127.0.0.1:PORT origin"
        )
    return f"http://127.0.0.1:{parsed.port}"


class Settings:
    """Resolved application settings loaded from ``.env`` and YAML profile."""

    def __init__(
        self,
        env_path: str | os.PathLike[str] | None = None,
        profile_path: str | os.PathLike[str] | None = None,
        registry_path: str | os.PathLike[str] | None = None,
    ) -> None:
        self.env_path = _runtime_path(str(env_path) if env_path else None, ".env")
        file_values = dotenv_values(self.env_path) if self.env_path.exists() else {}

        def value(name: str, default: str | None = None) -> str | None:
            # Process environment is authoritative; .env supplies local defaults
            # without mutating global state during tests/library imports.
            return os.environ.get(name, file_values.get(name, default))

        self.db_path = str(_runtime_path(value("DB_PATH"), "jobify.db"))
        profile_value = str(profile_path) if profile_path else value("PROFILE_PATH")
        registry_value = str(registry_path) if registry_path else value("REGISTRY_PATH")
        self.profile_path = _runtime_path(profile_value, "user_profile.yaml")
        self.registry_path = _runtime_path(registry_value, "company_registry.yaml")
        self.log_path = _runtime_path(value("LOG_PATH"), "logs/jobify.log")
        self.backup_dir = _runtime_path(value("BACKUP_DIR"), "backups")
        self.application_documents_dir = _runtime_path(
            value("APPLICATION_DOCUMENTS_DIR"), "private/application_documents"
        )
        self.log_level = (value("LOG_LEVEL", "INFO") or "INFO").upper()

        def integer(name: str, default: int, minimum: int, maximum: int) -> int:
            raw = value(name, str(default)) or str(default)
            try:
                parsed = int(raw)
            except ValueError as exc:
                raise ValueError(f"{name} must be an integer") from exc
            if not minimum <= parsed <= maximum:
                raise ValueError(f"{name} must be between {minimum} and {maximum}")
            return parsed

        def number(name: str, default: float, minimum: float, maximum: float) -> float:
            raw = value(name, str(default)) or str(default)
            try:
                parsed = float(raw)
            except ValueError as exc:
                raise ValueError(f"{name} must be a number") from exc
            if not minimum <= parsed <= maximum:
                raise ValueError(f"{name} must be between {minimum} and {maximum}")
            return parsed

        self.discovery_worker_enabled = (
            (value("DISCOVERY_WORKER_ENABLED", "true") or "true").strip().lower()
            not in {"0", "false", "no", "off"}
        )
        self.discovery_attempt_timeout = number("DISCOVERY_ATTEMPT_TIMEOUT", 60, 1, 300)
        self.discovery_connect_timeout = number("DISCOVERY_CONNECT_TIMEOUT", 3, 0.1, 30)
        self.discovery_read_timeout = number("DISCOVERY_READ_TIMEOUT", 10, 0.1, 60)
        self.discovery_max_redirects = integer("DISCOVERY_MAX_REDIRECTS", 5, 0, 10)
        self.discovery_body_limit = integer(
            "DISCOVERY_BODY_LIMIT", 2 * 1024 * 1024, 1024, 10 * 1024 * 1024
        )
        self.discovery_max_attempts = integer("DISCOVERY_MAX_ATTEMPTS", 3, 1, 10)
        self.discovery_concurrency = integer("DISCOVERY_CONCURRENCY", 3, 1, 12)
        self.discovery_leader_heartbeat = number("DISCOVERY_LEADER_HEARTBEAT", 5, 1, 20)
        self.discovery_lease_expiry = number("DISCOVERY_LEASE_EXPIRY", 30, 10, 120)
        self.discovery_shutdown_timeout = number("DISCOVERY_SHUTDOWN_TIMEOUT", 10, 1, 60)

        self.automation_worker_enabled = (
            (value("AUTOMATION_WORKER_ENABLED", "true") or "true").strip().lower()
            not in {"0", "false", "no", "off"}
        )
        self.scrape_concurrency = integer("SCRAPE_CONCURRENCY", 3, 1, 3)
        self.scrape_attempt_timeout = number("SCRAPE_ATTEMPT_TIMEOUT", 120, 1, 600)
        self.automation_leader_heartbeat = number(
            "AUTOMATION_LEADER_HEARTBEAT", 5, 1, 20
        )
        self.automation_lease_expiry = number("AUTOMATION_LEASE_EXPIRY", 30, 10, 120)
        self.automation_shutdown_timeout = number(
            "AUTOMATION_SHUTDOWN_TIMEOUT", 10, 1, 60
        )

        # The reviewed-autofill bridge is deliberately opt-in even after the
        # schema and dashboard profile editor are available.
        self.autofill_bridge_enabled = (
            (value("AUTOFILL_BRIDGE_ENABLED", "false") or "false").strip().lower()
            in {"1", "true", "yes", "on"}
        )
        self.autofill_dashboard_origin = _loopback_origin(
            value("AUTOFILL_DASHBOARD_ORIGIN", "http://127.0.0.1:8000")
        )
        self.application_document_max_bytes = integer(
            "APPLICATION_DOCUMENT_MAX_BYTES", 10 * 1024 * 1024,
            1024, 10 * 1024 * 1024,
        )
        self.dashboard_developer_docs_enabled = (
            (value("DASHBOARD_DEVELOPER_DOCS_ENABLED", "false") or "false")
            .strip().lower() in {"1", "true", "yes", "on"}
        )
        # Starlette's synthetic ``testserver`` Host is never accepted in a
        # production-default configuration.  In-process tests that need it
        # must opt in explicitly; normal tests should prefer the literal
        # configured 127.0.0.1 origin.
        self.dashboard_allow_testserver = (
            (value("DASHBOARD_ALLOW_TESTSERVER", "false") or "false")
            .strip().lower() in {"1", "true", "yes", "on"}
        )

        provider = (value("AI_PROVIDER") or "").strip().lower()
        self.ai_provider: str | None = provider or None
        self.ai_api_key: str | None = (value("AI_API_KEY") or "").strip() or None
        self.ai_model_quality: str | None = (
            value("AI_MODEL_QUALITY") or ""
        ).strip() or None
        self.ai_model_fast: str | None = (value("AI_MODEL_FAST") or "").strip() or None
        self.ollama_base_url = (
            value("OLLAMA_BASE_URL") or "http://localhost:11434"
        ).rstrip("/")

        # Deferred integrations are retained only as inert configuration values.
        self.telegram_notifications_enabled = (
            (value("TELEGRAM_NOTIFICATIONS_ENABLED", "false") or "false").strip().lower()
            in {"1", "true", "yes", "on"}
        )
        self.telegram_bot_token = (value("TELEGRAM_BOT_TOKEN") or "").strip() or None
        self.telegram_chat_id = (value("TELEGRAM_CHAT_ID") or "").strip() or None
        self.gmail_credentials_path = value("GMAIL_CREDENTIALS_PATH") or None

        self.user_profile = self._load_mapping(self.profile_path)

    @staticmethod
    def _load_mapping(path: Path) -> dict | None:
        if not path.exists():
            return None
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            return None
        return data if isinstance(data, dict) else None

    def get_model(self, tier: str) -> str | None:
        if tier == "quality":
            return self.ai_model_quality
        if tier == "fast":
            return self.ai_model_fast
        return None

    def ai_configuration_error(
        self, tier: str = "quality", api_key_override: str | None = None
    ) -> str | None:
        """Return a readable provider-aware validation error, if any."""
        if not self.ai_provider:
            return "AI_PROVIDER is not configured"
        if self.ai_provider not in SUPPORTED_AI_PROVIDERS:
            return (
                f"Unsupported AI provider '{self.ai_provider}'. "
                "Supported providers: anthropic, openai, ollama"
            )
        if not self.get_model(tier):
            variable = "AI_MODEL_QUALITY" if tier == "quality" else "AI_MODEL_FAST"
            return f"{variable} is required for the {tier} tier"
        key = api_key_override if api_key_override is not None else self.ai_api_key
        if self.ai_provider in {"anthropic", "openai"} and not (key or "").strip():
            return f"AI_API_KEY is required for {self.ai_provider}"
        return None

    def is_ai_configured(self, tier: str = "quality") -> bool:
        return self.ai_configuration_error(tier=tier) is None


# Backward-compatible name used by the existing public Python API.
Config = Settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings object."""
    return Settings()


def reset_settings_cache() -> None:
    """Clear cached settings (primarily for tests and controlled reloads)."""
    get_settings.cache_clear()
