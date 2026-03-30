from scoring.base import BaseScorer
from scoring.stub import KeywordOnlyScorer
from scoring.claude_cli import ClaudeCliScorer

SCORER_REGISTRY: dict[str, type[BaseScorer]] = {
    "keyword_only": KeywordOnlyScorer,
    "claude_cli": ClaudeCliScorer,
}


def get_scorer(scorer_type: str = "keyword_only") -> BaseScorer:
    cls = SCORER_REGISTRY.get(scorer_type)
    if cls is None:
        raise ValueError(f"Unknown scorer type: {scorer_type!r}. Available: {list(SCORER_REGISTRY)}")
    return cls()
