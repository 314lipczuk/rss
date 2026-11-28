"""Job boards: sources to scrape, postings found, and the user's decisions.

Reading and writing here never touches ``articles``. A posting is derived data
and can be re-scraped at will; what the user decided about it lives in
``job_status`` and is keyed by ``name_hash``, so decisions survive.
"""

from __future__ import annotations

import json
import time
from hashlib import sha256

from core.conn import cursor, one, rows
from core.models import JobDecision, JobPosting, JobSource

DEFAULT_REFRESH_INTERVAL = 14400  # 4 hours

DISMISSED = "dismissed"
PREPARING = "preparing"
APPLIED = "applied"


def name_hash(title: str) -> str:
    """Stable identity for a posting: the hash of its title.

    Boards rewrite their URLs, so the title is the more durable key for
    remembering that the user already dismissed or applied to something.
    """
    return sha256(title.encode("utf-8")).hexdigest()


def keyword_score(title: str, keywords: str) -> float:
    """Fraction of the source's comma-separated keywords present in the title."""
    kws = [k.strip().lower() for k in (keywords or "").split(",") if k.strip()]
    if not kws:
        return 0.0
    lowered = title.lower()
    return sum(1 for kw in kws if kw in lowered) / len(kws)


# --- sources --------------------------------------------------------------

def create_source(url: str, title: str, scraper_type: str, *, config: dict | None = None,
                  keywords: str = "", priority: int = 5,
                  refresh_interval: int = DEFAULT_REFRESH_INTERVAL) -> int:
    with cursor() as conn:
        return conn.execute(
            """INSERT INTO job_sources
                   (url, title, scraper_type, config_json, keywords, priority, refresh_interval)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(url) DO UPDATE SET
                   title            = excluded.title,
                   scraper_type     = excluded.scraper_type,
                   config_json      = excluded.config_json,
                   keywords         = excluded.keywords,
                   priority         = excluded.priority,
                   refresh_interval = excluded.refresh_interval""",
            (url, title, scraper_type, json.dumps(config or {}), keywords,
             priority, refresh_interval),
        ).lastrowid


def get_source(source_id: int) -> JobSource | None:
    row = one("SELECT * FROM job_sources WHERE id = ?", (source_id,))
    return JobSource.from_row(row) if row else None


def all_sources(enabled_only: bool = False) -> list[JobSource]:
    sql = "SELECT * FROM job_sources"
    if enabled_only:
        sql += " WHERE enabled = 1"
    return JobSource.from_rows(rows(sql + " ORDER BY priority, title"))


def update_source(source_id: int, *, title=None, keywords=None, config=None,
                  priority=None, refresh_interval=None, enabled=None,
                  color_text=None, color_bg=None) -> None:
    updates = {
        "title": title,
        "keywords": keywords,
        "config_json": json.dumps(config) if config is not None else None,
        "color_text": color_text,
        "color_bg": color_bg,
        "priority": priority,
        "refresh_interval": refresh_interval,
        "enabled": None if enabled is None else int(enabled),
    }
    sets = [f"{k} = ?" for k, v in updates.items() if v is not None]
    params = [v for v in updates.values() if v is not None]
    if not sets:
        return
    params.append(source_id)
    with cursor() as conn:
        conn.execute(f"UPDATE job_sources SET {', '.join(sets)} WHERE id = ?", params)


def delete_source(source_id: int) -> None:
    with cursor() as conn:
        conn.execute("DELETE FROM job_postings WHERE source_id = ?", (source_id,))
        conn.execute("DELETE FROM job_sources WHERE id = ?", (source_id,))


def mark_source_fetched(source_id: int, ts: float | None = None) -> None:
    with cursor() as conn:
        conn.execute("UPDATE job_sources SET last_fetched = ? WHERE id = ?",
                     (ts if ts is not None else time.time(), source_id))


def source_needs_refresh(source_id: int) -> bool:
    row = one("SELECT last_fetched, refresh_interval FROM job_sources WHERE id = ?", (source_id,))
    if not row:
        return False
    return (time.time() - row["last_fetched"]) > row["refresh_interval"]


# --- postings -------------------------------------------------------------

_SELECT = """
SELECT p.*,
       s.title      AS source_title,
       s.priority   AS priority,
       s.color_text AS color_text,
       s.color_bg   AS color_bg,
       COALESCE(st.status, 'new') AS status
FROM job_postings p
JOIN job_sources s ON p.source_id = s.id
LEFT JOIN job_status st ON st.name_hash = p.name_hash
"""

_ORDER = {
    "relevance": ("CASE WHEN p.llm_score >= 0 THEN p.llm_score ELSE p.keyword_score END DESC, "
                  "p.first_seen DESC"),
    "newest": "COALESCE(NULLIF(p.posted_at,0), p.first_seen) DESC",
    "oldest": "COALESCE(NULLIF(p.posted_at,0), p.first_seen) ASC",
    # When the scraper first saw it, ignoring whatever date the ad claims.
    "scraped": "p.first_seen DESC",
    "source": "s.title ASC, p.first_seen DESC",
}


def upsert(source_id: int, ads, keywords: str = "") -> int:
    """Store scraped ads. ``ads`` are objects with ``.title``, ``.link``, ``.name_hash``.

    Dismissed postings are still stored; they are filtered on read. That keeps
    un-dismissing instant instead of waiting for the next scrape.
    """
    now = time.time()
    stored = 0
    with cursor() as conn:
        for ad in ads:
            if not ad.link or not ad.title:
                continue
            conn.execute(
                """INSERT INTO job_postings
                       (source_id, name_hash, title, link, first_seen, last_seen, keyword_score)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(link) DO UPDATE SET
                       title         = excluded.title,
                       name_hash     = excluded.name_hash,
                       last_seen     = excluded.last_seen,
                       keyword_score = excluded.keyword_score""",
                (source_id, ad.name_hash or name_hash(ad.title), ad.title, ad.link,
                 now, now, keyword_score(ad.title, keywords)),
            )
            stored += 1
    return stored


def query(source_id: int | None = None, *, status: str | None = None,
          include_dismissed: bool = False, sort_by: str = "relevance",
          limit: int | None = None) -> list[JobPosting]:
    conditions, params = [], []
    if source_id:
        conditions.append("p.source_id = ?")
        params.append(source_id)
    if status:
        conditions.append("COALESCE(st.status, 'new') = ?")
        params.append(status)
    elif not include_dismissed:
        conditions.append("COALESCE(st.status, 'new') != ?")
        params.append(DISMISSED)

    sql = _SELECT
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY " + _ORDER.get(sort_by, _ORDER["relevance"])
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    return JobPosting.from_rows(rows(sql, params))


def by_id(posting_id: int) -> JobPosting | None:
    row = one(_SELECT + " WHERE p.id = ?", (posting_id,))
    return JobPosting.from_row(row) if row else None


def unanalysed(source_id: int | None = None, limit: int | None = None) -> list[JobPosting]:
    """Postings the analyser has not seen yet, best keyword matches first."""
    sql = _SELECT + " WHERE p.analysed_at = 0 AND COALESCE(st.status,'new') != ?"
    params: list = [DISMISSED]
    if source_id:
        sql += " AND p.source_id = ?"
        params.append(source_id)
    sql += " ORDER BY p.keyword_score DESC, p.first_seen DESC"
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    return JobPosting.from_rows(rows(sql, params))


def untranslated(limit: int | None = None) -> list[JobPosting]:
    """Analysed postings that were flagged as needing a translation."""
    sql = (_SELECT + " WHERE p.needs_translation = 1 AND p.title_translated = '' "
           "AND COALESCE(st.status,'new') != ? ORDER BY p.llm_score DESC")
    params: list = [DISMISSED]
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    return JobPosting.from_rows(rows(sql, params))


def set_score(posting_id: int, llm_score: float, summary: str = "", description: str = "") -> None:
    """Store a relevance score, and the ad text if it was not stored yet."""
    with cursor() as conn:
        conn.execute(
            "UPDATE job_postings SET llm_score = ?, llm_summary = ?, "
            "description = COALESCE(NULLIF(?, ''), description) WHERE id = ?",
            (llm_score, summary, description, posting_id),
        )


def set_analysis(posting_id: int, analysis, description: str = "") -> None:
    """Store an analyser's verdict. ``analysis`` is a ``scoring.Analysis``."""
    with cursor() as conn:
        conn.execute(
            """UPDATE job_postings SET
                   llm_score         = ?,
                   llm_summary       = ?,
                   language          = ?,
                   needs_translation = ?,
                   metrics_json      = ?,
                   workload_pct      = ?,
                   analysed_at       = ?,
                   description       = COALESCE(NULLIF(?, ''), description)
               WHERE id = ?""",
            (analysis.llm_score, analysis.llm_summary, analysis.language,
             int(analysis.needs_translation), analysis.metrics_json,
             analysis.workload_pct, time.time(),
             description, posting_id),
        )


def set_description(posting_id: int, description: str) -> None:
    """Keep the ad text without recording a verdict, so a retry need not refetch."""
    with cursor() as conn:
        conn.execute(
            "UPDATE job_postings SET description = ? WHERE id = ?", (description, posting_id)
        )


def set_translation(posting_id: int, title: str = "", description: str = "") -> None:
    with cursor() as conn:
        conn.execute(
            "UPDATE job_postings SET title_translated = ?, description_translated = ? "
            "WHERE id = ?",
            (title, description, posting_id),
        )


def prune(older_than_days: int = 60) -> int:
    """Drop postings not seen recently that the user never acted on."""
    cutoff = time.time() - older_than_days * 86400
    with cursor() as conn:
        cur = conn.execute(
            "DELETE FROM job_postings WHERE last_seen < ? AND name_hash NOT IN "
            "(SELECT name_hash FROM job_status)",
            (cutoff,),
        )
        return cur.rowcount


# --- user decisions -------------------------------------------------------

def set_status(hash_: str, status: str, title: str = "", note: str = "") -> None:
    with cursor() as conn:
        conn.execute(
            """INSERT INTO job_status (name_hash, status, title, note, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(name_hash) DO UPDATE SET
                   status     = excluded.status,
                   title      = COALESCE(NULLIF(excluded.title, ''), job_status.title),
                   note       = COALESCE(NULLIF(excluded.note, ''), job_status.note),
                   updated_at = excluded.updated_at""",
            (hash_, status, title, note, time.time()),
        )


def clear_status(hash_: str) -> None:
    with cursor() as conn:
        conn.execute("DELETE FROM job_status WHERE name_hash = ?", (hash_,))


def dismiss(posting_id: int) -> str | None:
    row = one("SELECT name_hash, title FROM job_postings WHERE id = ?", (posting_id,))
    if not row:
        return None
    set_status(row["name_hash"], DISMISSED, title=row["title"])
    return row["name_hash"]


def mark_applied(posting_id: int, note: str = "") -> str | None:
    row = one("SELECT name_hash, title, description FROM job_postings WHERE id = ?", (posting_id,))
    if not row:
        return None
    set_status(row["name_hash"], APPLIED, title=row["title"], note=note or row["description"])
    return row["name_hash"]


def statuses(status: str | None = None, limit: int = 200) -> list[JobDecision]:
    sql = "SELECT * FROM job_status"
    params: list = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(limit)
    return JobDecision.from_rows(rows(sql, params))
