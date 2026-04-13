"""
AI client for Jobify — ALL AI calls go through this module.

Three-tier model design:
  - quality: strong model for resume tailoring
  - fast: cheap model for scoring, classification, message drafting
  - none: no API key configured, features disabled gracefully

Provider dispatch supports: anthropic, openai, ollama, gemini (stub).
SDK imports happen inside dispatch methods so missing packages don't
crash the module — only the provider you actually use needs to be installed.
"""

from __future__ import annotations

import time

from core.logger import get_logger

logger = get_logger(__name__)


class AINotConfiguredError(Exception):
    """Raised when an AI feature is called without a valid API key configured."""


class AICallError(Exception):
    """Raised when a provider API call fails (SDK missing, network error, etc.)."""


class AIClient:
    """Provider-agnostic AI client with three-tier model support."""

    def __init__(self, config, *, api_key: str | None = None, db_path: str | None = None):
        self.config = config
        self._api_key = api_key or config.ai_api_key
        self._db_path = db_path

    # ------------------------------------------------------------------
    # Central dispatch
    # ------------------------------------------------------------------

    def _call(self, prompt: str, tier: str = "fast", function_name: str = "") -> str:
        """Central dispatch for all AI calls.

        Checks configuration, selects the correct model for the tier,
        routes to the appropriate provider, and logs the call to DB.

        Args:
            prompt: The full prompt to send.
            tier: "quality" or "fast".
            function_name: Name of the calling function (for logging).

        Returns:
            The model's response text.

        Raises:
            AINotConfiguredError: If AI_PROVIDER or AI_API_KEY is not set.
            AICallError: If the provider call fails.
        """
        if not self.config.is_ai_configured():
            raise AINotConfiguredError(
                "AI not configured. Set AI_PROVIDER and AI_API_KEY in .env"
            )

        model = self.config.get_model(tier)
        if not model:
            raise AINotConfiguredError(
                f"No model configured for tier '{tier}'. "
                f"Set AI_MODEL_QUALITY or AI_MODEL_FAST in .env"
            )

        provider = self.config.ai_provider
        logger.info("AI call: function=%s, tier=%s, model=%s, provider=%s",
                     function_name, tier, model, provider)

        dispatch = {
            "anthropic": self._dispatch_anthropic,
            "openai": self._dispatch_openai,
            "ollama": self._dispatch_ollama,
            "gemini": self._dispatch_gemini,
        }

        handler = dispatch.get(provider)
        if not handler:
            raise AICallError(
                f"Unsupported AI provider: '{provider}'. "
                f"Supported: {', '.join(dispatch)}"
            )

        start = time.monotonic()
        text, input_tokens, output_tokens = handler(prompt, model)
        duration_ms = int((time.monotonic() - start) * 1000)

        self._log_to_db(function_name, tier, model, input_tokens, output_tokens, duration_ms)
        return text

    # ------------------------------------------------------------------
    # Provider dispatch methods
    # ------------------------------------------------------------------

    def _dispatch_anthropic(self, prompt: str, model: str) -> tuple[str, int, int]:
        """Call Anthropic Messages API."""
        try:
            import anthropic
        except ImportError:
            raise AICallError("anthropic SDK not installed. Run: pip install anthropic")

        try:
            client = anthropic.Anthropic(api_key=self._api_key)
            response = client.messages.create(
                model=model,
                max_tokens=4096,
                messages=[{"role": "user", "content": prompt}],
            )
            text = response.content[0].text
            return text, response.usage.input_tokens, response.usage.output_tokens
        except anthropic.APIError as e:
            raise AICallError(f"Anthropic API error: {e}") from e

    def _dispatch_openai(self, prompt: str, model: str) -> tuple[str, int, int]:
        """Call OpenAI Chat Completions API."""
        try:
            import openai
        except ImportError:
            raise AICallError("openai SDK not installed. Run: pip install openai")

        try:
            client = openai.OpenAI(api_key=self._api_key)
            response = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": prompt}],
            )
            text = response.choices[0].message.content
            usage = response.usage
            return text, usage.prompt_tokens if usage else 0, usage.completion_tokens if usage else 0
        except openai.APIError as e:
            raise AICallError(f"OpenAI API error: {e}") from e

    def _dispatch_ollama(self, prompt: str, model: str) -> tuple[str, int, int]:
        """Call local Ollama REST API (no SDK needed — uses httpx)."""
        import httpx

        try:
            resp = httpx.post(
                f"{self.config.ollama_base_url}/api/generate",
                json={"model": model, "prompt": prompt, "stream": False},
                timeout=120.0,
            )
            resp.raise_for_status()
            data = resp.json()
            text = data.get("response", "")
            return (
                text,
                data.get("prompt_eval_count", 0),
                data.get("eval_count", 0),
            )
        except httpx.HTTPError as e:
            raise AICallError(f"Ollama error: {e}") from e

    def _dispatch_gemini(self, prompt: str, model: str) -> tuple[str, int, int]:
        """Gemini provider — not yet implemented."""
        raise AICallError(
            "Gemini provider not yet supported. "
            "Use anthropic, openai, or ollama instead."
        )

    # ------------------------------------------------------------------
    # DB logging
    # ------------------------------------------------------------------

    def _log_to_db(self, function_name: str, tier: str, model: str,
                   input_tokens: int, output_tokens: int, duration_ms: int) -> None:
        """Log the AI call to the ai_call_log table."""
        try:
            from core.db import get_connection, log_ai_call
            conn = get_connection(self._db_path)
            try:
                log_ai_call(
                    conn,
                    function_name=function_name,
                    tier=tier,
                    model=model,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    duration_ms=duration_ms,
                )
            finally:
                conn.close()
        except Exception as e:
            logger.warning("Failed to log AI call to DB: %s", e)

    # ------------------------------------------------------------------
    # Quality tier
    # ------------------------------------------------------------------

    def tailor_resume(self, master_resume: str, job_description: str,
                      user_profile: dict | None = None) -> str:
        """Tailor a master resume for a specific job description.

        Args:
            master_resume: Full text of the master resume.
            job_description: Full text of the target job description.
            user_profile: Optional user profile dict for additional context.

        Returns:
            Tailored resume as markdown text.
        """
        parts = [
            "You are an expert resume writer. Tailor the following resume for the "
            "job description below.\n",
            "INSTRUCTIONS:",
            "- Output the tailored resume as clean markdown",
            "- Mirror keywords and phrases from the job description where truthful",
            "- Reorder and emphasize experience bullets most relevant to the role",
            "- Do NOT fabricate any experience, skills, or achievements",
            "- Keep the resume concise (1-2 pages equivalent)",
            "- Preserve all factual details (dates, companies, metrics)",
        ]

        if user_profile:
            personal = user_profile.get("personal", {})
            target = user_profile.get("target_roles", {})
            context_parts = []
            if personal.get("professional_summary"):
                context_parts.append(
                    f"Professional focus: {personal['professional_summary']}")
            if personal.get("key_achievements"):
                achievements = [a for a in personal["key_achievements"] if a]
                if achievements:
                    context_parts.append(
                        f"Key achievements to emphasize: {'; '.join(achievements)}")
            if target.get("titles"):
                titles = [t for t in target["titles"] if t]
                if titles:
                    context_parts.append(f"Target roles: {', '.join(titles)}")
            if context_parts:
                parts.append("\nUSER CONTEXT:")
                parts.extend(f"- {c}" for c in context_parts)

        parts.append(f"\nRESUME:\n{master_resume}")
        parts.append(f"\nJOB DESCRIPTION:\n{job_description}")

        prompt = "\n".join(parts)
        return self._call(prompt, tier="quality", function_name="tailor_resume")

    # ------------------------------------------------------------------
    # Fast tier
    # ------------------------------------------------------------------

    def score_job_relevance(self, job: dict, user_profile: dict) -> float:
        """Score how relevant a job is to the user's profile (0.0 to 1.0)."""
        prompt = (
            f"Score the relevance of this job to the user profile on a scale of 0.0 to 1.0.\n\n"
            f"JOB: {job}\n\nUSER PROFILE: {user_profile}"
        )
        return float(self._call(prompt, tier="fast", function_name="score_job_relevance"))

    def generate_referral_message(self, candidate: dict, job: dict, user_profile: dict) -> str:
        """Generate a personalized referral request message."""
        prompt = (
            f"Write a brief, personalized referral request message.\n\n"
            f"CANDIDATE: {candidate}\nJOB: {job}\nUSER: {user_profile}"
        )
        return self._call(prompt, tier="fast", function_name="generate_referral_message")

    def generate_recruiter_note(self, recruiter: dict, job: dict, user_profile: dict) -> str:
        """Generate a personalized note for a recruiter connection request."""
        prompt = (
            f"Write a brief, personalized recruiter connection note.\n\n"
            f"RECRUITER: {recruiter}\nJOB: {job}\nUSER: {user_profile}"
        )
        return self._call(prompt, tier="fast", function_name="generate_recruiter_note")

    def answer_why_join(self, company: str, job_description: str, user_profile: dict) -> str:
        """Generate an answer to 'Why do you want to join this company?'"""
        prompt = (
            f"Answer 'Why do you want to join {company}?' for this role.\n\n"
            f"JOB: {job_description}\nUSER: {user_profile}"
        )
        return self._call(prompt, tier="fast", function_name="answer_why_join")

    def generate_hr_prep(self, job_description: str, user_profile: dict) -> list[dict]:
        """Generate HR interview prep questions and suggested answers."""
        prompt = (
            f"Generate HR interview questions and answers for this role.\n\n"
            f"JOB: {job_description}\nUSER: {user_profile}"
        )
        # Phase 14: parse response into list of dicts
        self._call(prompt, tier="fast", function_name="generate_hr_prep")
        return []
