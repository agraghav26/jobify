"""Tests for core/config.py."""

import os
import tempfile
from pathlib import Path

import pytest

from core.config import Config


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
        tmp_env.write_text("AI_PROVIDER=anthropic\nAI_API_KEY=sk-test-123\n")
        config = Config(env_path=str(tmp_env), profile_path=str(tmp_profile))
        assert config.is_ai_configured() is True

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
