from abc import ABC, abstractmethod

import trafilatura


class BaseScorer(ABC):
    """Abstract base for job relevance scorers.

    Subclass this, implement score(), then register in scoring/__init__.py.
    """

    @abstractmethod
    def score(self, job_title: str, job_description: str, user_profile: str) -> tuple[float, str]:
        """Score a job's relevance to the user profile.

        Args:
            job_title: The job listing title.
            job_description: Extracted full text of the job description.
            user_profile: User's description of what they're looking for.

        Returns:
            (score, summary) where score is 0.0-1.0 and summary is a one-line explanation.
        """
        ...

    @staticmethod
    def extract_description(url: str) -> str:
        """Fetch and extract text content from a job listing URL."""
        try:
            downloaded = trafilatura.fetch_url(url)
            if not downloaded:
                return ""
            text = trafilatura.extract(
                downloaded,
                include_comments=False,
                include_tables=False,
                output_format="txt",
                favor_recall=True,
            )
            return text or ""
        except Exception:
            return ""
