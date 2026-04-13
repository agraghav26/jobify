"""
AI client for Jobify — ALL AI calls go through this module.

Three-tier model design:
  - quality: strong model for resume tailoring
  - fast: cheap model for scoring, classification, message drafting
  - none: no API key configured, features disabled gracefully

No actual AI calls are made in Phase 1 — every function is a stub that
raises AINotConfiguredError or NotImplementedError. Real implementation
comes in Phase 4.
"""

from core.logger import get_logger

logger = get_logger(__name__)


class AINotConfiguredError(Exception):
    """Raised when an AI feature is called without a valid API key configured."""


class AIClient:
    """Provider-agnostic AI client with three-tier model support."""

    def __init__(self, config):
        self.config = config

    def _call(self, prompt: str, tier: str = "fast") -> str:
        """Central dispatch for all AI calls.

        Checks configuration, selects the correct model for the tier,
        and routes to the appropriate provider. Logs every call.

        Args:
            prompt: The full prompt to send.
            tier: "quality" or "fast".

        Returns:
            The model's response text.

        Raises:
            AINotConfiguredError: If AI_PROVIDER or AI_API_KEY is not set.
            NotImplementedError: Until provider dispatch is built in Phase 4.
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

        logger.info("AI call: tier=%s, model=%s, provider=%s", tier, model, self.config.ai_provider)

        # Phase 4: implement provider dispatch (anthropic, openai, ollama, gemini)
        raise NotImplementedError(
            f"AI provider dispatch not yet implemented. "
            f"Provider: {self.config.ai_provider}, Model: {model}"
        )

    # ------------------------------------------------------------------
    # Quality tier
    # ------------------------------------------------------------------

    def tailor_resume(self, master_resume: str, job_description: str) -> str:
        """Tailor a master resume for a specific job description.

        Args:
            master_resume: Full text of the master resume.
            job_description: Full text of the target job description.

        Returns:
            Tailored resume as markdown text.
        """
        prompt = (
            f"Tailor the following resume for the job description below.\n\n"
            f"RESUME:\n{master_resume}\n\n"
            f"JOB DESCRIPTION:\n{job_description}"
        )
        return self._call(prompt, tier="quality")

    # ------------------------------------------------------------------
    # Fast tier
    # ------------------------------------------------------------------

    def score_job_relevance(self, job: dict, user_profile: dict) -> float:
        """Score how relevant a job is to the user's profile (0.0 to 1.0)."""
        prompt = (
            f"Score the relevance of this job to the user profile on a scale of 0.0 to 1.0.\n\n"
            f"JOB: {job}\n\nUSER PROFILE: {user_profile}"
        )
        return float(self._call(prompt, tier="fast"))

    def generate_referral_message(self, candidate: dict, job: dict, user_profile: dict) -> str:
        """Generate a personalized referral request message."""
        prompt = (
            f"Write a brief, personalized referral request message.\n\n"
            f"CANDIDATE: {candidate}\nJOB: {job}\nUSER: {user_profile}"
        )
        return self._call(prompt, tier="fast")

    def generate_recruiter_note(self, recruiter: dict, job: dict, user_profile: dict) -> str:
        """Generate a personalized note for a recruiter connection request."""
        prompt = (
            f"Write a brief, personalized recruiter connection note.\n\n"
            f"RECRUITER: {recruiter}\nJOB: {job}\nUSER: {user_profile}"
        )
        return self._call(prompt, tier="fast")

    def answer_why_join(self, company: str, job_description: str, user_profile: dict) -> str:
        """Generate an answer to 'Why do you want to join this company?'"""
        prompt = (
            f"Answer 'Why do you want to join {company}?' for this role.\n\n"
            f"JOB: {job_description}\nUSER: {user_profile}"
        )
        return self._call(prompt, tier="fast")

    def generate_hr_prep(self, job_description: str, user_profile: dict) -> list[dict]:
        """Generate HR interview prep questions and suggested answers."""
        prompt = (
            f"Generate HR interview questions and answers for this role.\n\n"
            f"JOB: {job_description}\nUSER: {user_profile}"
        )
        # Phase 14: parse response into list of dicts
        self._call(prompt, tier="fast")
        return []
