"""The row types every repository returns.

Repositories hand back these, never dicts. A model knows how to build itself
from a database row and how to answer the small questions a caller would
otherwise re-derive (``when``, ``score``, ``config``), and nothing else. No SQL
here, and no markup.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from typing import Any, ClassVar, TypeVar

T = TypeVar("T", bound="Row")

#: Matches "80-100%", "60%", "80–100%" etc.; group 1 is the lower bound
#: (optional), group 2 the upper or sole value. Used to backfill workload
#: from ad text when the analyser did not report it.
_WORKLOAD_RE = re.compile(r"(\d{1,3})(?:\s*[-\u2013]\s*(\d{1,3}))?\s*%")


def _fmt_ts(ts: float | None) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def _json_list(raw: str | None) -> list:
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        return []
    return value if isinstance(value, list) else []


@dataclass(frozen=True)
class Row:
    """Base for everything that comes out of a query.

    ``from_row`` ignores columns the model does not declare, so a query may
    join extra columns for ordering without every model having to know.
    """

    _known: ClassVar[frozenset[str]] = frozenset()

    @classmethod
    def from_row(cls: type[T], row: dict[str, Any]) -> T:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in row.items() if k in known})

    @classmethod
    def from_rows(cls: type[T], rows: list[dict[str, Any]]) -> list[T]:
        return [cls.from_row(r) for r in rows]


@dataclass(frozen=True)
class Group(Row):
    id: int
    name: str = ""
    parent_id: int | None = None
    color_text: str = "#1a1a1a"
    color_bg: str = "#dddddd"
    sort_order: int = 0


@dataclass(frozen=True)
class Feed(Row):
    id: int
    url: str = ""
    title: str = ""
    priority: int = 5
    color_text: str = "#1a1a1a"
    color_bg: str = "#eeeeee"
    group_id: int | None = None
    feed_type: str = "rss"
    last_fetched: float = 0.0

    @property
    def label(self) -> str:
        return self.title or self.url

    @property
    def last_fetched_str(self) -> str:
        return _fmt_ts(self.last_fetched) or "never"


@dataclass(frozen=True)
class GroupNode:
    """A group with its feeds and nested groups, as the sidebar wants it."""

    group: Group
    feeds: list[Feed] = field(default_factory=list)
    children: list["GroupNode"] = field(default_factory=list)

    @property
    def id(self) -> int:
        return self.group.id

    @property
    def name(self) -> str:
        return self.group.name

    @property
    def color_text(self) -> str:
        return self.group.color_text

    @property
    def color_bg(self) -> str:
        return self.group.color_bg


@dataclass(frozen=True)
class Article(Row):
    id: int
    feed_id: int = 0
    title: str = ""
    link: str = ""
    timestamp: float = 0.0
    date_str: str = ""
    saved: int = 0
    dismissed: int = 0
    created_at: float = 0.0
    # joined from the feed
    feed_title: str = ""
    feed_url: str = ""
    priority: int = 5
    color_text: str = "#1a1a1a"
    color_bg: str = "#eeeeee"
    group_id: int | None = None

    @property
    def when(self) -> str:
        return self.date_str or _fmt_ts(self.timestamp)


@dataclass(frozen=True)
class JobSource(Row):
    id: int
    url: str = ""
    title: str = ""
    scraper_type: str = ""
    config_json: str = "{}"
    keywords: str = ""
    color_text: str = "#1a1a1a"
    color_bg: str = "#eeeeee"
    refresh_interval: int = 14400
    priority: int = 5
    enabled: int = 1
    last_fetched: float = 0.0

    @property
    def config(self) -> dict:
        try:
            value = json.loads(self.config_json or "{}")
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    @property
    def last_fetched_str(self) -> str:
        return _fmt_ts(self.last_fetched) or "never"


@dataclass(frozen=True)
class JobPosting(Row):
    id: int
    source_id: int = 0
    name_hash: str = ""
    title: str = ""
    link: str = ""
    description: str = ""
    posted_at: float = 0.0
    first_seen: float = 0.0
    last_seen: float = 0.0
    keyword_score: float = 0.0
    llm_score: float = -1.0
    llm_summary: str = ""
    language: str = ""
    needs_translation: int = 0
    title_translated: str = ""
    description_translated: str = ""
    metrics_json: str = "{}"
    workload_pct: float = 0.0
    analysed_at: float = 0.0
    # joined from the source
    source_title: str = ""
    priority: int = 5
    color_text: str = "#1a1a1a"
    color_bg: str = "#eeeeee"
    status: str = "new"

    @property
    def when(self) -> str:
        return _fmt_ts(self.posted_at or self.first_seen)

    @property
    def score(self) -> float:
        """Relevance, LLM if it has run, keyword match otherwise."""
        return self.llm_score if self.llm_score >= 0 else self.keyword_score

    @property
    def applied(self) -> bool:
        return self.status == "applied"

    @property
    def analysed(self) -> bool:
        return self.analysed_at > 0

    @property
    def metrics(self) -> dict:
        """Per-metric scores from the analyser, empty until it has run."""
        try:
            value = json.loads(self.metrics_json or "{}")
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    @property
    def workload(self) -> float:
        """Fraction of a full-time position, 0.0 to 1.0.

        The analyser fills this; if it did not, fall back to the first
        percentage in the ad text so postings scored before the field existed
        still show something without a re-analysis.
        """
        if self.workload_pct > 0:
            return self.workload_pct
        for match in _WORKLOAD_RE.finditer(self.description or ""):
            bound = match.group(1)
            if bound:
                return max(0.0, min(1.0, float(bound) / 100.0))
        return 0.0

    @property
    def headline(self) -> str:
        """The title to show: the translation when there is one."""
        return self.title_translated or self.title

    @property
    def body(self) -> str:
        """The ad text to read: the translation when there is one."""
        return self.description_translated or self.description


@dataclass(frozen=True)
class JobDecision(Row):
    """What the user decided about a posting, keyed by title hash."""

    name_hash: str
    status: str = "new"
    title: str = ""
    note: str = ""
    updated_at: float = 0.0


@dataclass(frozen=True)
class ZoteroItem(Row):
    key: str
    version: int = 0
    title: str = ""
    creators: str = ""
    item_type: str = ""
    publication: str = ""
    date: str = ""
    abstract: str = ""
    url: str = ""
    doi: str = ""
    pdf_path: str = ""
    pdf_url: str = ""
    linked_urls_json: str = ""
    tags_json: str = ""
    collections: str = ""
    date_added: float = 0.0
    date_modified: float = 0.0
    fetched_at: float = 0.0

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "ZoteroItem":
        # the two JSON columns are named without the suffix in the table
        row = dict(row)
        row["linked_urls_json"] = row.pop("linked_urls", "")
        row["tags_json"] = row.pop("tags", "")
        return super().from_row(row)

    @property
    def linked_urls(self) -> list:
        return _json_list(self.linked_urls_json)

    @property
    def tags(self) -> list:
        return _json_list(self.tags_json)

    @property
    def has_pdf(self) -> bool:
        return bool(self.pdf_path)


@dataclass(frozen=True)
class TtsJob(Row):
    id: int
    article_link: str = ""
    article_title: str = ""
    status: str = "pending"
    error_message: str = ""
    output_path: str = ""
    tts_instruct: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0

    @property
    def is_done(self) -> bool:
        return self.status == "done" and bool(self.output_path)


@dataclass(frozen=True)
class YtJob(Row):
    id: int
    source_key: str = ""
    kind: str = "video"
    url: str = ""
    title: str = ""
    playlist_title: str = ""
    status: str = "pending"
    attempts: int = 0
    next_attempt_at: float = 0.0
    method: str = ""
    local_path: str = ""
    remote_path: str = ""
    error_message: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0
