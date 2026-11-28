"""Fetch a URL and pull the readable body out of it."""

from __future__ import annotations


def _extract(url: str, output_format: str) -> str:
    import trafilatura

    downloaded = trafilatura.fetch_url(url)
    if not downloaded:
        return ""
    return trafilatura.extract(
        downloaded,
        include_comments=False,
        include_tables=True,
        output_format=output_format,
        favor_recall=True,
    ) or ""


def text(url: str) -> str:
    """Plain text, for scoring and text-to-speech."""
    return _extract(url, "txt")


def html(url: str) -> str:
    """HTML fragment, for the in-app reader."""
    return _extract(url, "html")
