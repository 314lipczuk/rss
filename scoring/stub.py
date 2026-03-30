from scoring.base import BaseScorer


class KeywordOnlyScorer(BaseScorer):
    """Fallback scorer that returns 0 for LLM score. Use when no LLM is available."""

    def score(self, job_title: str, job_description: str, user_profile: str) -> tuple[float, str]:
        return 0.0, "No LLM scorer configured"
