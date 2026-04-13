"""Tests for core/ai_client.py."""

import pytest

from core.ai_client import AIClient, AINotConfiguredError
from core.config import Config


@pytest.fixture
def unconfigured_client(tmp_path):
    """AIClient with no API key configured."""
    env_file = tmp_path / ".env"
    env_file.write_text("AI_PROVIDER=\nAI_API_KEY=\n")
    config = Config(
        env_path=str(env_file),
        profile_path=str(tmp_path / "nonexistent.yaml"),
    )
    return AIClient(config)


@pytest.fixture
def configured_client(tmp_path):
    """AIClient with API key set (but provider dispatch not yet implemented)."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "AI_PROVIDER=anthropic\n"
        "AI_API_KEY=sk-test-fake\n"
        "AI_MODEL_QUALITY=claude-sonnet\n"
        "AI_MODEL_FAST=claude-haiku\n"
    )
    config = Config(
        env_path=str(env_file),
        profile_path=str(tmp_path / "nonexistent.yaml"),
    )
    return AIClient(config)


class TestUnconfigured:
    """All functions should raise AINotConfiguredError when no key is set."""

    def test_tailor_resume(self, unconfigured_client):
        with pytest.raises(AINotConfiguredError):
            unconfigured_client.tailor_resume("resume", "job desc")

    def test_score_job_relevance(self, unconfigured_client):
        with pytest.raises(AINotConfiguredError):
            unconfigured_client.score_job_relevance({}, {})

    def test_generate_referral_message(self, unconfigured_client):
        with pytest.raises(AINotConfiguredError):
            unconfigured_client.generate_referral_message({}, {}, {})

    def test_generate_recruiter_note(self, unconfigured_client):
        with pytest.raises(AINotConfiguredError):
            unconfigured_client.generate_recruiter_note({}, {}, {})

    def test_answer_why_join(self, unconfigured_client):
        with pytest.raises(AINotConfiguredError):
            unconfigured_client.answer_why_join("Company", "desc", {})

    def test_generate_hr_prep(self, unconfigured_client):
        with pytest.raises(AINotConfiguredError):
            unconfigured_client.generate_hr_prep("desc", {})


class TestConfiguredButNotImplemented:
    """With a key set, functions should raise NotImplementedError (Phase 4 pending)."""

    def test_tailor_resume(self, configured_client):
        with pytest.raises(NotImplementedError):
            configured_client.tailor_resume("resume", "job desc")

    def test_score_job_relevance(self, configured_client):
        with pytest.raises(NotImplementedError):
            configured_client.score_job_relevance({}, {})


class TestInstantiation:
    """AIClient should instantiate cleanly regardless of config state."""

    def test_creates_without_error(self, unconfigured_client):
        assert unconfigured_client is not None

    def test_creates_with_config(self, configured_client):
        assert configured_client is not None
