"""
Configuration loader for Jobify.

Loads secrets from .env and user preferences from user_profile.yaml.
Fails gracefully if either file is missing — logs a warning, uses defaults.
"""

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

from core.logger import get_logger

logger = get_logger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Config:
    """Central configuration loaded from .env + user_profile.yaml."""

    def __init__(self, env_path: str | None = None, profile_path: str | None = None):
        # Load .env
        env_file = Path(env_path) if env_path else _PROJECT_ROOT / ".env"
        if env_file.exists():
            load_dotenv(env_file, override=True)
        else:
            logger.warning(".env file not found at %s — using environment defaults", env_file)

        # AI settings
        self.ai_provider: str | None = os.getenv("AI_PROVIDER") or None
        self.ai_api_key: str | None = os.getenv("AI_API_KEY") or None
        self.ai_model_quality: str | None = os.getenv("AI_MODEL_QUALITY") or None
        self.ai_model_fast: str | None = os.getenv("AI_MODEL_FAST") or None
        self.ollama_base_url: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")

        # Database
        self.db_path: str = os.getenv("DB_PATH", str(_PROJECT_ROOT / "jobify.db"))

        # Logging (already handled by logger.py via env, stored here for reference)
        self.log_level: str = os.getenv("LOG_LEVEL", "INFO")

        # Telegram (Phase 10)
        self.telegram_bot_token: str | None = os.getenv("TELEGRAM_BOT_TOKEN") or None
        self.telegram_chat_id: str | None = os.getenv("TELEGRAM_CHAT_ID") or None

        # Gmail / IMAP (Phase 8)
        self.gmail_credentials_path: str | None = os.getenv("GMAIL_CREDENTIALS_PATH") or None

        # Load user profile
        profile_file = Path(profile_path) if profile_path else _PROJECT_ROOT / "user_profile.yaml"
        self.user_profile: dict | None = self._load_user_profile(profile_file)

    def _load_user_profile(self, path: Path) -> dict | None:
        """Load user_profile.yaml. Returns None if missing or invalid."""
        if not path.exists():
            logger.warning("user_profile.yaml not found at %s — user profile not loaded", path)
            return None
        try:
            with open(path, "r") as f:
                data = yaml.safe_load(f)
            if not isinstance(data, dict):
                logger.warning("user_profile.yaml is not a valid YAML mapping — ignoring")
                return None
            return data
        except yaml.YAMLError as e:
            logger.warning("Failed to parse user_profile.yaml: %s", e)
            return None

    def is_ai_configured(self) -> bool:
        """True only if both AI_PROVIDER and AI_API_KEY are set."""
        return bool(self.ai_provider and self.ai_api_key)

    def get_model(self, tier: str) -> str | None:
        """Return model name for the given tier ('quality' or 'fast')."""
        if tier == "quality":
            return self.ai_model_quality
        elif tier == "fast":
            return self.ai_model_fast
        else:
            logger.warning("Unknown model tier '%s' — returning None", tier)
            return None
