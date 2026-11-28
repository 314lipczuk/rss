"""RSS/Atom article storage and retrieval."""

from __future__ import annotations

import time

from core.conn import cursor, one, rows
from core.feeds import descendant_group_ids, ensure_manual_feed
from core.models import Article

UNSAVED_TTL = 7 * 24 * 3600  # unsaved articles are pruned after a week

_SELECT = """
SELECT a.*,
       f.title    AS feed_title,
       f.url      AS feed_url,
       f.priority AS priority,
       f.color_text, f.color_bg, f.group_id
FROM articles a
JOIN feeds f ON a.feed_id = f.id
"""

_ORDER = {
    "newest":   "DATE(a.timestamp,'unixepoch') DESC, f.priority ASC, a.timestamp DESC, a.title ASC",
    "oldest":   "DATE(a.timestamp,'unixepoch') ASC,  f.priority ASC, a.timestamp ASC,  a.title ASC",
    "feed":     "f.title ASC, a.timestamp DESC, a.title ASC",
    "priority": "f.priority ASC, a.timestamp DESC, a.title ASC",
}


def upsert(feed_id: int, items: list[dict]) -> int:
    """Insert or refresh articles for a feed. Returns how many rows were touched."""
    now = time.time()
    with cursor() as conn:
        for item in items:
            conn.execute(
                """INSERT INTO articles (feed_id, title, link, timestamp, date_str, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(link) DO UPDATE SET
                       title     = excluded.title,
                       timestamp = excluded.timestamp,
                       date_str  = excluded.date_str""",
                (feed_id, item["title"], item["link"], item["timestamp"],
                 item.get("date_str", ""), now),
            )
    return len(items)


def query(feed_id: int | None = None, group_id: int | None = None, *,
          saved_only: bool = False, include_dismissed: bool = False,
          sort_by: str = "newest", limit: int | None = None) -> list[Article]:
    conditions, params = [], []
    if feed_id:
        conditions.append("a.feed_id = ?")
        params.append(feed_id)
    elif group_id:
        gids = descendant_group_ids(group_id)
        conditions.append(f"f.group_id IN ({','.join('?' * len(gids))})")
        params.extend(gids)
    if saved_only:
        conditions.append("a.saved = 1")
    if not include_dismissed:
        conditions.append("a.dismissed = 0")

    sql = _SELECT
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY " + _ORDER.get(sort_by, _ORDER["newest"])
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    return Article.from_rows(rows(sql, params))


def by_id(article_id: int) -> Article | None:
    row = one(_SELECT + " WHERE a.id = ?", (article_id,))
    return Article.from_row(row) if row else None


def by_link(link: str) -> Article | None:
    row = one(_SELECT + " WHERE a.link = ?", (link,))
    return Article.from_row(row) if row else None


def set_saved(link: str, saved: bool) -> None:
    with cursor() as conn:
        conn.execute("UPDATE articles SET saved = ? WHERE link = ?", (1 if saved else 0, link))


def set_dismissed(article_id: int, dismissed: bool) -> None:
    with cursor() as conn:
        conn.execute("UPDATE articles SET dismissed = ? WHERE id = ?",
                     (1 if dismissed else 0, article_id))


def ensure(feed_id: int, link: str, title: str, timestamp: float = 0) -> None:
    """Make sure a row exists for ``link``, leaving an existing one untouched."""
    with cursor() as conn:
        conn.execute(
            """INSERT INTO articles (feed_id, title, link, timestamp, date_str, created_at)
               VALUES (?, ?, ?, ?, '', ?)
               ON CONFLICT(link) DO NOTHING""",
            (feed_id, title or link, link, timestamp, time.time()),
        )


def set_dismissed_links(links: list[str], dismissed: bool) -> None:
    with cursor() as conn:
        conn.executemany("UPDATE articles SET dismissed = ? WHERE link = ?",
                         [(1 if dismissed else 0, l) for l in links])


def flags(links: list[str]) -> dict[str, dict]:
    """{link: {"saved": bool, "dismissed": bool}} for the links that have rows."""
    out = {}
    for i in range(0, len(links), 500):
        chunk = links[i:i + 500]
        for r in rows(f"SELECT link, saved, dismissed FROM articles WHERE link IN ({','.join('?' * len(chunk))})",
                      chunk):
            out[r["link"]] = {"saved": bool(r["saved"]), "dismissed": bool(r["dismissed"])}
    return out


def save_manual(link: str, title: str = "") -> None:
    """Save a link that came from outside any feed."""
    feed_id = ensure_manual_feed()
    now = time.time()
    with cursor() as conn:
        conn.execute(
            """INSERT INTO articles (feed_id, title, link, timestamp, date_str, saved, created_at)
               VALUES (?, ?, ?, ?, '', 1, ?)
               ON CONFLICT(link) DO UPDATE SET saved = 1""",
            (feed_id, title or link, link, now, now),
        )


def cleanup_old(ttl: int = UNSAVED_TTL) -> int:
    """Drop unsaved articles older than ``ttl``. Returns rows deleted."""
    with cursor() as conn:
        cur = conn.execute(
            "DELETE FROM articles WHERE saved = 0 AND created_at < ?", (time.time() - ttl,)
        )
        return cur.rowcount
