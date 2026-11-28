"""Job posting analysers.

An analyser answers, in one model call, what language an ad is in, whether it
needs translating, how well it fits the user, and why. Pick one with the
``analyser`` setting; ``none`` disables model calls entirely. The default
``pi_cli`` runs the local ``pi`` CLI non-agentic (no tools); ``claude_cli``
and ``api`` are kept as alternatives.
"""

from scoring.api import ApiAnalyzer
from scoring.base import METRICS, Analysis, BaseAnalyzer
from scoring.cli import ClaudeCliAnalyzer, PiCliAgentAnalyzer, PiCliAnalyzer
from scoring.stub import NoopAnalyzer

ANALYZER_REGISTRY: dict[str, type[BaseAnalyzer]] = {
    "none": NoopAnalyzer,
    "pi_cli": PiCliAnalyzer,
    "pi_agent": PiCliAgentAnalyzer,
    "claude_cli": ClaudeCliAnalyzer,
    "api": ApiAnalyzer,
}

DEFAULT_ANALYZER = "pi_cli"


def get_analyzer(name: str = DEFAULT_ANALYZER) -> BaseAnalyzer:
    cls = ANALYZER_REGISTRY.get(name)
    if cls is None:
        raise ValueError(f"Unknown analyser: {name!r}. Available: {list(ANALYZER_REGISTRY)}")
    return cls()


__all__ = ["METRICS", "ANALYZER_REGISTRY", "Analysis", "BaseAnalyzer",
           "get_analyzer", "DEFAULT_ANALYZER"]
