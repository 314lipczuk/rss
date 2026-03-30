import json
import subprocess

from scoring.base import BaseScorer


class ClaudeCliScorer(BaseScorer):
    """Scorer that shells out to the local `claude` CLI.

    Uses the user's existing Claude Code authentication - no API key needed.
    """

    def score(self, job_title: str, job_description: str, user_profile: str) -> tuple[float, str]:
        description_snippet = job_description[:3000] if job_description else "(no description available)"

        prompt = f"""Rate this job posting's relevance to the following profile on a scale of 0.0 to 1.0.

USER PROFILE:
{user_profile}

JOB TITLE:
{job_title}

JOB DESCRIPTION (excerpt):
{description_snippet}

Respond with ONLY a JSON object, no other text:
{{"score": 0.0, "summary": "one sentence explanation"}}"""

        try:
            result = subprocess.run(
                ["claude", "-p", prompt, "--output-format", "json"],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if result.returncode != 0:
                return 0.0, f"CLI error: {result.stderr[:100]}"

            # Parse the claude CLI JSON output to get the result text
            try:
                cli_output = json.loads(result.stdout)
                response_text = cli_output.get("result", result.stdout)
            except (json.JSONDecodeError, TypeError):
                response_text = result.stdout

            # Extract the JSON from the response
            response_text = response_text.strip()
            # Find JSON object in the response
            start = response_text.find("{")
            end = response_text.rfind("}") + 1
            if start >= 0 and end > start:
                data = json.loads(response_text[start:end])
                score = float(data.get("score", 0.0))
                score = max(0.0, min(1.0, score))
                summary = str(data.get("summary", ""))
                return score, summary

            return 0.0, "Could not parse LLM response"

        except subprocess.TimeoutExpired:
            return 0.0, "LLM scoring timed out"
        except Exception as e:
            return 0.0, f"Scoring error: {str(e)[:100]}"
