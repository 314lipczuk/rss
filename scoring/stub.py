"""The analyser used when no model is configured."""

from __future__ import annotations

from scoring.base import Analysis, BaseAnalyzer


class NoopAnalyzer(BaseAnalyzer):
    """Answers nothing, so keyword scores stay the only ranking signal."""

    def analyse(self, title: str, description: str, profile: str) -> Analysis:
        return Analysis(llm_score=0.0, llm_summary="")

    def translate(self, title: str, body: str) -> tuple[str, str]:
        return "", ""
