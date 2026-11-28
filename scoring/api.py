"""Analyser that calls the Claude API directly.

Needs a credential (``ANTHROPIC_API_KEY``, ``ANTHROPIC_AUTH_TOKEN``, or an
``ant auth login`` profile). In exchange it gets schema-guaranteed JSON back
through structured outputs, so the reply never has to be scraped for a JSON
object the way the CLI analysers do.

``anthropic`` is an optional dependency; install it with::

    uv sync --extra api
"""

from __future__ import annotations

import json

from scoring.base import (
    ANALYSIS_SCHEMA,
    TRANSLATION_SCHEMA,
    Analysis,
    BaseAnalyzer,
    analysis_prompt,
    translation_prompt,
)

MODEL = "claude-opus-5"
# Scoring an advertisement against a profile is classification, which is where
# effort buys the least. Raise it if the summaries read as shallow.
EFFORT = "low"
MAX_TOKENS = 16000
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ApiAnalyzer(BaseAnalyzer):
    def __init__(self, model: str = MODEL, effort: str = EFFORT):
        self.model = model
        self.effort = effort
        self._client = None

    @property
    def client(self):
        if self._client is None:
            try:
                import anthropic
            except ImportError as e:
                raise RuntimeError(
                    "The api analyser needs the anthropic package: uv sync --extra api"
                ) from e
            self._client = anthropic.Anthropic()
        return self._client

    def analyse(self, title: str, description: str, profile: str) -> Analysis:
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=MAX_TOKENS,
                betas=[FALLBACK_BETA],
                fallbacks="default",
                output_config={
                    "effort": self.effort,
                    "format": {"type": "json_schema", "schema": ANALYSIS_SCHEMA},
                },
                messages=[
                    {"role": "user", "content": analysis_prompt(title, description, profile)}
                ],
            )
        except Exception as e:
            return Analysis(error=str(e)[:200])

        if response.stop_reason == "refusal":
            return Analysis(error="the model declined this advertisement")

        text = next((b.text for b in response.content if b.type == "text"), "")
        try:
            payload = json.loads(text)
        except ValueError:
            return Analysis(error="no JSON object in the reply")
        return Analysis.from_payload(payload)

    def translate(self, title: str, body: str) -> tuple[str, str]:
        # A whole advertisement can run long, so stream rather than risk the
        # request timing out.
        try:
            with self.client.beta.messages.stream(
                model=self.model,
                max_tokens=64000,
                betas=[FALLBACK_BETA],
                fallbacks="default",
                output_config={
                    "effort": self.effort,
                    "format": {"type": "json_schema", "schema": TRANSLATION_SCHEMA},
                },
                messages=[{"role": "user", "content": translation_prompt(title, body)}],
            ) as stream:
                response = stream.get_final_message()
        except Exception:
            return "", ""

        if response.stop_reason == "refusal":
            return "", ""
        text = next((b.text for b in response.content if b.type == "text"), "")
        try:
            payload = json.loads(text)
        except ValueError:
            return "", ""
        return str(payload.get("title", "")).strip(), str(payload.get("body", "")).strip()
