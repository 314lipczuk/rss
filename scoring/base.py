"""What an analyser is, and what it returns.

One LLM call per posting answers everything the reader needs to know about an
ad: what language it is in, whether that means it should be translated, how
well it fits the user, and why. Keeping it to one call keeps the cost of a
scrape linear in postings rather than in questions asked.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

#: Scored 0.0 to 1.0 each. The key is what gets stored; the text is what the
#: model is asked to judge. Add a metric here and it flows through unchanged.
METRICS: dict[str, str] = {
    "relevance": "how well the role matches what the user is looking for",
    "seniority": "how well the seniority level matches the user's experience",
    "skills": "how much of the required skill set the user already has",
    "conditions": "how attractive the contract, workload and location look",
}


#: The keys a complete analysis carries. Used to find the right JSON object in
#: a chatty reply, and to reject an incomplete one.
ANALYSIS_KEYS = ("language", "needs_translation", "llm_score", "llm_summary", "metrics", "workload_pct")


@dataclass(frozen=True)
class Analysis:
    """One analyser's verdict on one posting.

    A failed call carries ``error`` and nothing else. Callers must check
    :attr:`ok` before storing, or a timeout would be recorded as a real verdict
    of zero and the posting would never be looked at again.
    """

    llm_score: float = 0.0
    llm_summary: str = ""
    language: str = ""
    needs_translation: bool = False
    metrics: dict[str, float] = field(default_factory=dict)
    #: Fraction of a full-time position the role represents, 0.0 to 1.0.
    #: Zero means unknown. If the ad gives a range, the lower bound is kept.
    workload_pct: float = 0.0
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error

    @property
    def metrics_json(self) -> str:
        return json.dumps(self.metrics, sort_keys=True)

    @classmethod
    def from_payload(cls, payload: dict) -> "Analysis":
        """Build from the model's JSON, clamping and coercing as needed.

        An incomplete reply becomes an error rather than a verdict, so the
        posting stays queued and the next run asks again. A malformed
        individual field costs that field, not the posting.
        """
        if "llm_score" not in payload:
            return cls(error="reply had no llm_score")
        metrics = payload.get("metrics")
        metrics = metrics if isinstance(metrics, dict) else {}
        if not any(name in metrics for name in METRICS):
            return cls(error="reply had no metrics")
        return cls(
            llm_score=_unit(payload.get("llm_score")),
            llm_summary=str(payload.get("llm_summary", ""))[:500],
            language=str(payload.get("language", ""))[:8].lower(),
            needs_translation=bool(payload.get("needs_translation", False)),
            metrics={k: _unit(metrics.get(k)) for k in METRICS if k in metrics},
            workload_pct=_unit(payload.get("workload_pct")),
        )


def _unit(value) -> float:
    """Coerce to a 0.0-1.0 float, defaulting to 0.0."""
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


ANALYSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "language": {
            "type": "string",
            "description": "ISO 639-1 code of the language the ad is written in, e.g. en, de, fr",
        },
        "needs_translation": {
            "type": "boolean",
            "description": "true when the ad is not in English",
        },
        "llm_score": {
            "type": "number",
            "description": "overall fit for the user, 0.0 to 1.0",
        },
        "llm_summary": {
            "type": "string",
            "description": "one sentence, in English, on why it does or does not fit",
        },
        "metrics": {
            "type": "object",
            "properties": {name: {"type": "number"} for name in METRICS},
            "required": list(METRICS),
            "additionalProperties": False,
        },
        "workload_pct": {
            "type": "number",
            "description": (
                "fraction of a full-time position the role represents, "
                "0.0 to 1.0; if a range is given, use the lower bound; "
                "0.0 if the ad does not say"
            ),
        },
    },
    "required": ["language", "needs_translation", "llm_score", "llm_summary", "metrics", "workload_pct"],
    "additionalProperties": False,
}


def analysis_prompt(title: str, description: str, profile: str, limit: int = 6000) -> str:
    metric_lines = "\n".join(f"- {name}: {question}" for name, question in METRICS.items())
    return f"""Analyse this job advertisement for the person described below.

PERSON
{profile}

JOB TITLE
{title}

JOB ADVERTISEMENT
{description[:limit] or "(no text could be extracted)"}

Judge each of these from 0.0 to 1.0:
{metric_lines}

Also report the language the advertisement is written in, whether it needs
translating into English, and the fraction of a full-time position the role
represents (workload_pct, 0.0 to 1.0; if a range is given, use the lower
bound; 0.0 if the ad does not say). Write the summary in English regardless.

Respond with ONLY a JSON object of this shape, and no other text:
{{"language": "de", "needs_translation": true, "llm_score": 0.0,
  "llm_summary": "one sentence",
  "workload_pct": 0.8,
  "metrics": {{{", ".join(f'"{m}": 0.0' for m in METRICS)}}}}}"""


TRANSLATION_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "the job title in English"},
        "body": {
            "type": "string",
            "description": "the advertisement in English, or an empty string if none was given",
        },
    },
    "required": ["title", "body"],
    "additionalProperties": False,
}


def translation_prompt(title: str, body: str, limit: int = 12000) -> str:
    """One call translates both fields.

    Asking for JSON is what keeps the model from commenting on a missing body
    or wrapping the answer in a sentence; asking once keeps the title in the
    context of the advertisement it belongs to.
    """
    return f"""Translate this job advertisement into English.

Translate job titles literally rather than mapping them onto the nearest
English-speaking equivalent, and keep the structure of the body. If the body is
empty, return an empty string for it. Do not comment on the input.

TITLE
{title}

BODY
{body[:limit] or "(none)"}

Respond with ONLY a JSON object of this shape, and no other text:
{{"title": "...", "body": "..."}}"""


class BaseAnalyzer(ABC):
    """Subclass this, implement both calls, then register in ``scoring/__init__``."""

    @abstractmethod
    def analyse(self, title: str, description: str, profile: str) -> Analysis:
        """Score one posting and detect its language."""
        ...

    @abstractmethod
    def translate(self, title: str, body: str) -> tuple[str, str]:
        """Render a posting in English, returning ``(title, body)``.

        Two empty strings mean the call failed.
        """
        ...
