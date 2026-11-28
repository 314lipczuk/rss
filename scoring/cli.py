"""Analysers that shell out to a local coding-agent CLI.

These need no API key: they borrow whatever the CLI is already authenticated
with. That makes them the default here, at the cost of a subprocess per call.

Two ways of driving a CLI are supported:

* **Agentic JSON envelope** (`claude --output-format json`) — the CLI runs a
  full agent turn and wraps the model's reply in its own JSON envelope. The
  envelope is where API errors surface, so it is unwrapped here.
* **Non-agentic text** (`pi --no-tools --mode text`) — the CLI disables its
  tools and prints the model's reply verbatim. With no agent loop to wander in,
  the model follows a "JSON only" instruction far more reliably, which is why
  ``pi_cli`` is the default and ``claude_cli`` is kept as a fallback.
"""

from __future__ import annotations

import json
import subprocess

from scoring.base import (
    ANALYSIS_KEYS,
    Analysis,
    BaseAnalyzer,
    analysis_prompt,
    translation_prompt,
)

# The CLIs run a full model turn, which is slow. These are deliberately
# generous; a timeout costs a whole posting's analysis.
ANALYSE_TIMEOUT = 300
TRANSLATE_TIMEOUT = 600


def _json_objects(text: str):
    """Every JSON object embedded in a reply, in the order they appear.

    Scans from each opening brace and lets the decoder find where the object
    ends, so prose or a code fence around the JSON does not matter.
    """
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except ValueError:
            continue
        if isinstance(value, dict):
            yield value


def best_json_object(text: str, wanted: tuple[str, ...]) -> dict | None:
    """The embedded object that best matches the shape we asked for.

    Even a non-agentic reply can carry commentary, a corrected second copy of
    the JSON, or a malformed first copy whose stray brace splits it in two.
    Taking the first decodable object picks the wrong one in all three cases;
    taking the one with the most expected keys does not.
    """
    best, best_hits = None, 0
    for candidate in _json_objects(text):
        hits = sum(1 for key in wanted if key in candidate)
        if hits > best_hits:
            best, best_hits = candidate, hits
    return best


class CliAnalyzer(BaseAnalyzer):
    """Runs a headless CLI and reads its reply.

    Subclasses set ``command`` and may override ``_unwrap`` if their CLI wraps
    the model's reply in its own envelope. Everything else is shared.
    """

    command: str = ""
    #: Flags always passed, agentic or not. ``pi`` puts ``--no-tools`` here.
    extra_flags: tuple[str, ...] = ()
    #: Flags added only when structured (JSON) output is wanted.
    json_flags: tuple[str, ...] = ()

    def _unwrap(self, stdout: str) -> str:
        """Pull the model's text out of the CLI's stdout.

        Default: text mode, the stdout *is* the reply, so return it as-is.
        """
        return stdout

    def _run(self, prompt: str, timeout: int, json_mode: bool) -> str:
        argv = [self.command, "-p", prompt]
        argv.extend(self.extra_flags)
        if json_mode:
            argv.extend(self.json_flags)
        result = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, check=False
        )
        if result.returncode != 0:
            raise RuntimeError(f"{self.command}: {result.stderr[-300:]}")
        if not json_mode:
            return result.stdout
        return self._unwrap(result.stdout)

    def analyse(self, title: str, description: str, profile: str) -> Analysis:
        try:
            reply = self._run(
                analysis_prompt(title, description, profile), ANALYSE_TIMEOUT, json_mode=True
            )
        except subprocess.TimeoutExpired:
            return Analysis(error=f"{self.command} timed out after {ANALYSE_TIMEOUT}s")
        except Exception as e:
            return Analysis(error=str(e)[:200])

        payload = best_json_object(reply, ANALYSIS_KEYS)
        if payload is None:
            return Analysis(error=f"no JSON object in the reply: {reply[:160]!r}")
        return Analysis.from_payload(payload)

    def translate(self, title: str, body: str) -> tuple[str, str]:
        try:
            reply = self._run(
                translation_prompt(title, body), TRANSLATE_TIMEOUT, json_mode=True
            )
        except Exception:
            return "", ""
        payload = best_json_object(reply, ("title", "body"))
        if payload is None:
            return "", ""
        return str(payload.get("title", "")).strip(), str(payload.get("body", "")).strip()


class ClaudeCliAnalyzer(CliAnalyzer):
    """Uses the local `claude` CLI and its existing Claude Code authentication.

    Runs a full agent turn under ``--output-format json``, so the model's
    reply arrives inside the CLI's own JSON envelope. The envelope is also
    where transient API failures show up — as a prose error string in
    ``result`` rather than a nonzero exit code — so they are surfaced here.
    """

    command = "claude"
    json_flags = ("--output-format", "json")

    def _unwrap(self, stdout: str) -> str:
        try:
            envelope = json.loads(stdout)
        except ValueError:
            return stdout
        if not isinstance(envelope, dict):
            return stdout
        if envelope.get("is_error") or envelope.get("api_error_status"):
            raise RuntimeError(
                f"{self.command} API error: "
                f"{envelope.get('api_error_status') or envelope.get('is_error')}"
            )
        return envelope.get("result", stdout)


class PiCliAnalyzer(CliAnalyzer):
    """Uses the local `pi` CLI, non-agentic.

    ``--no-tools`` turns off the agent loop, so the CLI forwards the prompt to
    the model and prints its reply verbatim under ``--mode text``. With no
    tools to call the model rarely strays from a "JSON only" instruction,
    which is why this is the default analyser.
    """

    command = "pi"
    extra_flags = ("--no-tools",)
    json_flags = ("--mode", "text")


class PiCliAgentAnalyzer(PiCliAnalyzer):
    """``pi`` with its tools left on.

    Useful when the ad text could not be fetched and you want the analyser to
    follow the posting's link itself. Slower and less schema-disciplined than
    the non-agentic default; pick it explicitly only when you want that.
    """

    extra_flags = ()
    json_flags = ("--mode", "text")
