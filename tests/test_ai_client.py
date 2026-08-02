"""Tests for core/ai_client.py."""

import pytest
from unittest.mock import patch, MagicMock

from core.ai_client import AIClient, AINotConfiguredError, AICallError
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


class TestAnthropicProvider:
    """Test Anthropic provider dispatch with mocked SDK."""

    def test_call_success(self, configured_client):
        mock_result = ("Tailored resume text", 1500, 800)
        with patch.object(configured_client, "_dispatch_anthropic", return_value=mock_result):
            with patch.object(configured_client, "_log_to_db"):
                result = configured_client._call("test prompt", tier="quality")
        assert result == "Tailored resume text"

    def test_dispatch_calls_sdk(self, configured_client):
        mock_response = MagicMock()
        mock_response.content = [MagicMock(text="response text")]
        mock_response.usage.input_tokens = 100
        mock_response.usage.output_tokens = 50

        mock_anthropic = MagicMock()
        mock_anthropic.Anthropic.return_value.messages.create.return_value = mock_response

        with patch.dict("sys.modules", {"anthropic": mock_anthropic}):
            text, inp, out = configured_client._dispatch_anthropic("hello", "claude-sonnet")
        assert text == "response text"
        assert inp == 100
        assert out == 50

    def test_dispatch_api_error(self, configured_client):
        mock_anthropic = MagicMock()
        mock_error = type("APIError", (Exception,), {})
        mock_anthropic.APIError = mock_error
        mock_anthropic.Anthropic.return_value.messages.create.side_effect = mock_error("bad request")

        with patch.dict("sys.modules", {"anthropic": mock_anthropic}):
            with pytest.raises(AICallError, match="Anthropic API error"):
                configured_client._dispatch_anthropic("hello", "claude-sonnet")

    def test_logs_to_db(self, configured_client, tmp_path):
        from core.db import init_db, get_connection
        db_path = str(tmp_path / "test.db")
        init_db(db_path)
        configured_client._db_path = db_path

        mock_result = ("text", 100, 50)
        with patch.object(configured_client, "_dispatch_anthropic", return_value=mock_result):
            configured_client._call("test", tier="quality", function_name="tailor_resume")

        conn = get_connection(db_path)
        row = conn.execute("SELECT * FROM ai_call_log").fetchone()
        conn.close()
        assert row is not None
        assert row["function_name"] == "tailor_resume"
        assert row["tier"] == "quality"
        assert row["model"] == "claude-sonnet"
        assert row["input_tokens_approx"] == 100
        assert row["output_tokens_approx"] == 50

    def test_tailor_resume_returns_ai_output(self, configured_client):
        with patch.object(configured_client, "_call", return_value="# Tailored Resume"):
            result = configured_client.tailor_resume("resume text", "job desc")
        assert result == "# Tailored Resume"


class TestOpenAIProvider:
    """Test OpenAI provider dispatch with mocked SDK."""

    def test_dispatch_calls_sdk(self, tmp_path):
        env_file = tmp_path / ".env"
        env_file.write_text(
            "AI_PROVIDER=openai\nAI_API_KEY=sk-test\n"
            "AI_MODEL_QUALITY=gpt-4\nAI_MODEL_FAST=gpt-3.5-turbo\n"
        )
        config = Config(env_path=str(env_file), profile_path=str(tmp_path / "x.yaml"))
        client = AIClient(config)

        mock_response = MagicMock()
        mock_response.choices = [MagicMock(message=MagicMock(content="openai response"))]
        mock_response.usage.prompt_tokens = 200
        mock_response.usage.completion_tokens = 100

        mock_openai = MagicMock()
        mock_openai.OpenAI.return_value.chat.completions.create.return_value = mock_response

        with patch.dict("sys.modules", {"openai": mock_openai}):
            text, inp, out = client._dispatch_openai("hello", "gpt-4")
        assert text == "openai response"
        assert inp == 200
        assert out == 100

    def test_dispatch_api_error(self, tmp_path):
        env_file = tmp_path / ".env"
        env_file.write_text("AI_PROVIDER=openai\nAI_API_KEY=sk-test\nAI_MODEL_FAST=gpt-3.5\n")
        config = Config(env_path=str(env_file), profile_path=str(tmp_path / "x.yaml"))
        client = AIClient(config)

        mock_openai = MagicMock()
        mock_error = type("APIError", (Exception,), {})
        mock_openai.APIError = mock_error
        mock_openai.OpenAI.return_value.chat.completions.create.side_effect = mock_error("fail")

        with patch.dict("sys.modules", {"openai": mock_openai}):
            with pytest.raises(AICallError, match="OpenAI API error"):
                client._dispatch_openai("hello", "gpt-3.5")


class TestOllamaProvider:
    """Test Ollama provider dispatch with mocked httpx."""

    def test_call_is_configured_without_dummy_key(self, tmp_path):
        env_file = tmp_path / ".env"
        env_file.write_text(
            "AI_PROVIDER=ollama\nAI_MODEL_QUALITY=llama3\n"
            "OLLAMA_BASE_URL=http://localhost:11434\n"
        )
        config = Config(env_path=str(env_file), profile_path=str(tmp_path / "x.yaml"))
        client = AIClient(config)
        with patch.object(client, "_dispatch_ollama", return_value=("local", 1, 1)):
            with patch.object(client, "_log_to_db"):
                assert client._call("hello", tier="quality") == "local"

    def test_dispatch_calls_httpx(self, tmp_path):
        env_file = tmp_path / ".env"
        env_file.write_text(
            "AI_PROVIDER=ollama\nAI_API_KEY=unused\n"
            "AI_MODEL_FAST=llama3\nOLLAMA_BASE_URL=http://localhost:11434\n"
        )
        config = Config(env_path=str(env_file), profile_path=str(tmp_path / "x.yaml"))
        client = AIClient(config)

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "response": "ollama output",
            "prompt_eval_count": 80,
            "eval_count": 40,
        }

        with patch("httpx.post", return_value=mock_response) as mock_post:
            text, inp, out = client._dispatch_ollama("hello", "llama3")
        assert text == "ollama output"
        assert inp == 80
        assert out == 40
        mock_post.assert_called_once()

    def test_dispatch_http_error(self, tmp_path):
        import httpx
        env_file = tmp_path / ".env"
        env_file.write_text("AI_PROVIDER=ollama\nAI_API_KEY=x\nAI_MODEL_FAST=llama3\n")
        config = Config(env_path=str(env_file), profile_path=str(tmp_path / "x.yaml"))
        client = AIClient(config)

        with patch("httpx.post", side_effect=httpx.ConnectError("connection refused")):
            with pytest.raises(AICallError, match="Ollama error"):
                client._dispatch_ollama("hello", "llama3")


class TestUnsupportedProvider:
    """Unknown provider should raise AICallError."""

    def test_unknown_provider(self, tmp_path):
        env_file = tmp_path / ".env"
        env_file.write_text(
            "AI_PROVIDER=cohere\nAI_API_KEY=key\n"
            "AI_MODEL_FAST=command\n"
        )
        config = Config(env_path=str(env_file), profile_path=str(tmp_path / "x.yaml"))
        client = AIClient(config)
        with patch.object(client, "_log_to_db"):
            with pytest.raises(AICallError, match="Unsupported AI provider"):
                client._call("test", tier="fast")


class TestBYOK:
    """Test bring-your-own-key override."""

    def test_override_api_key(self, tmp_path):
        env_file = tmp_path / ".env"
        env_file.write_text(
            "AI_PROVIDER=anthropic\nAI_API_KEY=config-key\n"
            "AI_MODEL_QUALITY=claude-sonnet\n"
        )
        config = Config(env_path=str(env_file), profile_path=str(tmp_path / "x.yaml"))
        client = AIClient(config, api_key="override-key")
        assert client._api_key == "override-key"

    def test_config_key_used_when_no_override(self, configured_client):
        assert configured_client._api_key == "sk-test-fake"

    def test_blank_override_is_rejected(self, configured_client):
        client = AIClient(configured_client.config, api_key="")
        with pytest.raises(AINotConfiguredError, match="AI_API_KEY"):
            client._call("test", tier="quality")


class TestPromptBuilding:
    """Test that tailor_resume builds prompts correctly."""

    def test_prompt_includes_instructions(self, configured_client):
        with patch.object(configured_client, "_call", return_value="output") as mock_call:
            configured_client.tailor_resume("my resume", "job desc")
        prompt = mock_call.call_args[0][0]
        assert "Do NOT fabricate" in prompt
        assert "markdown" in prompt.lower()
        assert "my resume" in prompt
        assert "job desc" in prompt

    def test_prompt_includes_user_profile(self, configured_client):
        profile = {
            "personal": {
                "professional_summary": "Senior backend dev",
                "key_achievements": ["Built pipeline", "Led migration"],
            },
            "target_roles": {"titles": ["SDE-3", "Senior Engineer"]},
        }
        with patch.object(configured_client, "_call", return_value="output") as mock_call:
            configured_client.tailor_resume("resume", "jd", user_profile=profile)
        prompt = mock_call.call_args[0][0]
        assert "Senior backend dev" in prompt
        assert "Built pipeline" in prompt
        assert "SDE-3" in prompt

    def test_prompt_handles_none_profile(self, configured_client):
        with patch.object(configured_client, "_call", return_value="output") as mock_call:
            configured_client.tailor_resume("resume", "jd", user_profile=None)
        prompt = mock_call.call_args[0][0]
        assert "USER CONTEXT" not in prompt
        assert "resume" in prompt

    def test_prompt_handles_empty_profile_fields(self, configured_client):
        profile = {
            "personal": {"professional_summary": "", "key_achievements": [""]},
            "target_roles": {"titles": [""]},
        }
        with patch.object(configured_client, "_call", return_value="output") as mock_call:
            configured_client.tailor_resume("resume", "jd", user_profile=profile)
        prompt = mock_call.call_args[0][0]
        assert "USER CONTEXT" not in prompt


class TestInstantiation:
    """AIClient should instantiate cleanly regardless of config state."""

    def test_creates_without_error(self, unconfigured_client):
        assert unconfigured_client is not None

    def test_creates_with_config(self, configured_client):
        assert configured_client is not None
