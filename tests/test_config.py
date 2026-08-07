"""Tests for core/config.py."""

from pathlib import Path

import pytest

from core.config import Config, get_settings


@pytest.fixture
def tmp_env(tmp_path):
    """Create a temporary .env file and return its path."""
    env_file = tmp_path / ".env"
    return env_file


@pytest.fixture
def tmp_profile(tmp_path):
    """Create a temporary user_profile.yaml and return its path."""
    profile_file = tmp_path / "user_profile.yaml"
    return profile_file


class TestConfigNoFiles:
    """Config should work gracefully when no .env or profile exist."""

    def test_loads_without_env_file(self, tmp_path):
        config = Config(
            env_path=str(tmp_path / "nonexistent.env"),
            profile_path=str(tmp_path / "nonexistent.yaml"),
        )
        assert config.ai_provider is None
        assert config.ai_api_key is None
        assert config.log_level == "INFO"
        assert config.automation_worker_enabled is True
        assert config.scrape_concurrency == 3
        assert config.telegram_notifications_enabled is False
        assert config.autofill_bridge_enabled is False
        assert config.autofill_dashboard_origin == "http://127.0.0.1:8000"
        assert config.application_document_max_bytes == 10 * 1024 * 1024
        assert config.dashboard_allow_testserver is False

    def test_user_profile_is_none_when_missing(self, tmp_path):
        config = Config(
            env_path=str(tmp_path / "nonexistent.env"),
            profile_path=str(tmp_path / "nonexistent.yaml"),
        )
        assert config.user_profile is None

    def test_no_crash_on_missing_files(self, tmp_path):
        """Constructing Config with missing files should not raise."""
        config = Config(
            env_path=str(tmp_path / "nope.env"),
            profile_path=str(tmp_path / "nope.yaml"),
        )
        assert config is not None

    def test_test_runtime_write_paths_are_isolated(self, tmp_path):
        settings = get_settings()
        assert settings.db_path == str(tmp_path / "jobify.db")
        assert settings.profile_path == tmp_path / "user_profile.yaml"
        assert settings.registry_path == tmp_path / "company_registry.yaml"
        assert settings.log_path == tmp_path / "jobify.log"
        assert settings.backup_dir == tmp_path / "backups"
        assert settings.application_documents_dir == tmp_path / "application-documents"


class TestAIConfiguration:
    """Tests for is_ai_configured() and get_model()."""

    def test_ai_not_configured_when_key_missing(self, tmp_env, tmp_profile):
        tmp_env.write_text("AI_PROVIDER=anthropic\nAI_API_KEY=\n")
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.is_ai_configured() is False

    def test_ai_not_configured_when_provider_missing(self, tmp_env, tmp_profile):
        tmp_env.write_text("AI_PROVIDER=\nAI_API_KEY=sk-test-123\n")
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.is_ai_configured() is False

    def test_ai_configured_when_both_set(self, tmp_env, tmp_profile):
        tmp_env.write_text(
            "AI_PROVIDER=anthropic\nAI_API_KEY=sk-test-123\n"
            "AI_MODEL_QUALITY=claude-sonnet\n"
        )
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.is_ai_configured() is True

    def test_model_is_required(self, tmp_env, tmp_profile):
        tmp_env.write_text("AI_PROVIDER=anthropic\nAI_API_KEY=sk-test-123\n")
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.is_ai_configured() is False
        assert "AI_MODEL_QUALITY" in config.ai_configuration_error()

    def test_ollama_is_keyless(self, tmp_env, tmp_profile):
        tmp_env.write_text("AI_PROVIDER=ollama\nAI_MODEL_QUALITY=llama3.2\n")
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.is_ai_configured() is True

    def test_gemini_is_unsupported(self, tmp_env, tmp_profile):
        tmp_env.write_text("AI_PROVIDER=gemini\nAI_MODEL_QUALITY=gemini-pro\nAI_API_KEY=x\n")
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.is_ai_configured() is False
        assert "Unsupported" in config.ai_configuration_error()

    def test_custom_database_path(self, tmp_env, tmp_profile, monkeypatch):
        tmp_env.write_text("DB_PATH=data/custom.db\n")
        monkeypatch.delenv("DB_PATH")
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.db_path == str(Path(__file__).resolve().parent.parent / "data/custom.db")

    def test_get_model_quality(self, tmp_env, tmp_profile):
        tmp_env.write_text("AI_MODEL_QUALITY=claude-sonnet\nAI_MODEL_FAST=claude-haiku\n")
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.get_model("quality") == "claude-sonnet"

    def test_get_model_fast(self, tmp_env, tmp_profile):
        tmp_env.write_text("AI_MODEL_QUALITY=claude-sonnet\nAI_MODEL_FAST=claude-haiku\n")
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.get_model("fast") == "claude-haiku"

    def test_get_model_unknown_tier(self, tmp_env, tmp_profile):
        tmp_env.write_text("")
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.get_model("unknown") is None

    def test_telegram_requires_explicit_enable_flag(self, tmp_env, tmp_profile):
        tmp_env.write_text(
            "TELEGRAM_BOT_TOKEN=secret\nTELEGRAM_CHAT_ID=123\n"
            "TELEGRAM_NOTIFICATIONS_ENABLED=false\n"
        )
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.telegram_notifications_enabled is False

    def test_scrape_concurrency_cannot_exceed_global_limit(self, tmp_env, tmp_profile):
        tmp_env.write_text("SCRAPE_CONCURRENCY=4\n")
        with pytest.raises(ValueError, match="SCRAPE_CONCURRENCY"):
            Config(env_path=str(tmp_env), profile_path=str(tmp_profile))

    def test_autofill_origin_must_be_exact_ipv4_loopback(self, tmp_env, tmp_profile):
        tmp_env.write_text("AUTOFILL_DASHBOARD_ORIGIN=http://localhost:8000\n")
        with pytest.raises(ValueError, match="AUTOFILL_DASHBOARD_ORIGIN"):
            Config(env_path=str(tmp_env), profile_path=str(tmp_profile))

    def test_autofill_bridge_requires_explicit_enable(self, tmp_env, tmp_profile):
        tmp_env.write_text(
            "AUTOFILL_BRIDGE_ENABLED=true\n"
            "AUTOFILL_DASHBOARD_ORIGIN=http://127.0.0.1:9123\n"
        )
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.autofill_bridge_enabled is True
        assert config.autofill_dashboard_origin == "http://127.0.0.1:9123"

    def test_testserver_host_requires_explicit_test_switch(self, tmp_env, tmp_profile):
        tmp_env.write_text("DASHBOARD_ALLOW_TESTSERVER=true\n")
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.dashboard_allow_testserver is True


class TestUserProfile:
    """Tests for user_profile.yaml loading."""

    def test_loads_valid_yaml(self, tmp_env, tmp_profile):
        tmp_profile.write_text("personal:\n  name: Test User\n")
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.user_profile is not None
        assert config.user_profile["personal"]["name"] == "Test User"

    def test_malformed_yaml_returns_none(self, tmp_env, tmp_profile):
        tmp_profile.write_text(":::invalid yaml{{{\n")
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.user_profile is None

    def test_non_dict_yaml_returns_none(self, tmp_env, tmp_profile):
        tmp_profile.write_text("- just\n- a\n- list\n")
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.user_profile is None
