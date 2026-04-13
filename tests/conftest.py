"""Shared test fixtures for Jobify."""

import os

import pytest

# Env vars that Config reads from os.environ — must be cleaned between tests
# to prevent leakage from load_dotenv(override=True) calls.
_AI_ENV_VARS = [
    "AI_PROVIDER", "AI_API_KEY", "AI_MODEL_QUALITY", "AI_MODEL_FAST",
    "OLLAMA_BASE_URL", "DB_PATH", "LOG_LEVEL",
    "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GMAIL_CREDENTIALS_PATH",
]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """Remove Jobify-related env vars before each test to prevent leakage."""
    for var in _AI_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
