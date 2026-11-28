#!/usr/bin/env python3
"""One-shot migration: move job postings out of ``articles`` into their own tables.

Before: job ads were rows in ``articles`` belonging to a feed with
``feed_type='scraper'``, with scoring in ``article_scores`` and user decisions
in ``dismissed_jobs`` / ``applied_jobs``.

After: ``job_sources`` + ``job_postings`` + ``job_status``, and ``articles``
holds RSS items only.

Runs as a dry run unless ``--apply`` is given. The legacy tables are left in
place unless ``--drop-legacy`` is also given, so you can eyeball the result
first.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import jobs  # noqa: E402
from core.conn import connect  # noqa: E402
from core.schema import init_db  # noqa: E402

LEGACY_TABLES = ["scraper_configs", "dismissed_jobs", "applied_jobs", "article_scores"]


def table_exists(conn, name: str) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone())


def plan(conn) -> dict:
    scraper_feeds = conn.execute(
        "SELECT * FROM feeds WHERE feed_type = 'scraper'"
    ).fetchall()
    feed_ids = [f["id"] for f in scraper_feeds]
    placeholders = ",".join("?" * len(feed_ids)) or "NULL"
    job_articles = conn.execute(
        f"SELECT * FROM articles WHERE feed_id IN ({placeholders})", feed_ids
    ).fetchall() if feed_ids else []
    counts = {"sources": len(scraper_feeds), "postings": len(job_articles)}
    for t, sql in (("dismissed", "SELECT COUNT(*) FROM dismissed_jobs"),
                   ("applied", "SELECT COUNT(*) FROM applied_jobs"),
                   ("article_scores", "SELECT COUNT(*) FROM article_scores")):
        table = sql.split()[-1]
        counts[t] = conn.execute(sql).fetchone()[0] if table_exists(conn, table) else 0
    return {"feeds": scraper_feeds, "articles": job_articles, "counts": counts}


def migrate(conn, p: dict) -> None:
    now = time.time()

    # 1. scraper feeds + their configs -> job_sources
    source_by_feed: dict[int, int] = {}
    for feed in p["feeds"]:
        cfg = conn.execute(
            "SELECT * FROM scraper_configs WHERE feed_id = ?", (feed["id"],)
        ).fetchone() if table_exists(conn, "scraper_configs") else None
        cur = conn.execute(
            """INSERT INTO job_sources
                   (url, title, scraper_type, config_json, keywords,
                    refresh_interval, priority, last_fetched)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(url) DO UPDATE SET title = excluded.title""",
            (feed["url"], feed["title"],
             cfg["scraper_type"] if cfg else "generic",
             cfg["config_json"] if cfg else "{}",
             cfg["keywords"] if cfg else "",
             cfg["refresh_interval"] if cfg else jobs.DEFAULT_REFRESH_INTERVAL,
             feed["priority"], feed["last_fetched"]),
        )
        row = conn.execute("SELECT id FROM job_sources WHERE url = ?", (feed["url"],)).fetchone()
        source_by_feed[feed["id"]] = row["id"] if row else cur.lastrowid

    # 2. job articles -> job_postings, carrying their scores across
    for art in p["articles"]:
        score = conn.execute(
            "SELECT * FROM article_scores WHERE article_id = ?", (art["id"],)
        ).fetchone() if table_exists(conn, "article_scores") else None
        hash_ = art["name_hash"] if "name_hash" in art.keys() and art["name_hash"] else \
            jobs.name_hash(art["title"])
        conn.execute(
            """INSERT INTO job_postings
                   (source_id, name_hash, title, link, first_seen, last_seen,
                    keyword_score, llm_score, llm_summary)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(link) DO NOTHING""",
            (source_by_feed[art["feed_id"]], hash_, art["title"], art["link"],
             art["created_at"] or now, art["timestamp"] or now,
             score["keyword_score"] if score else 0.0,
             score["llm_score"] if score else -1.0,
             score["llm_summary"] if score else ""),
        )

    # 3. dismissed / applied -> job_status
    if table_exists(conn, "dismissed_jobs"):
        for r in conn.execute("SELECT * FROM dismissed_jobs"):
            conn.execute(
                "INSERT OR IGNORE INTO job_status (name_hash, status, updated_at) VALUES (?, ?, ?)",
                (r["name_hash"], jobs.DISMISSED, r["created_at"]),
            )
    if table_exists(conn, "applied_jobs"):
        for r in conn.execute("SELECT * FROM applied_jobs"):
            conn.execute(
                """INSERT INTO job_status (name_hash, status, title, note, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(name_hash) DO UPDATE SET
                       status = excluded.status, title = excluded.title,
                       note = excluded.note, updated_at = excluded.updated_at""",
                (r["name_hash"], jobs.APPLIED, r["title"], r["ad_text"], r["applied_at"]),
            )

    # 4. article dismissals move onto the articles table itself
    if table_exists(conn, "article_scores"):
        conn.execute(
            "UPDATE articles SET dismissed = 1 WHERE id IN "
            "(SELECT article_id FROM article_scores WHERE dismissed = 1)"
        )

    # 5. drop the migrated rows and their now-empty scraper feeds
    for art in p["articles"]:
        conn.execute("DELETE FROM articles WHERE id = ?", (art["id"],))
    for feed in p["feeds"]:
        conn.execute("DELETE FROM feeds WHERE id = ?", (feed["id"],))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="write the changes")
    ap.add_argument("--drop-legacy", action="store_true",
                    help="also drop the superseded tables")
    args = ap.parse_args()

    init_db()
    conn = connect()
    p = plan(conn)
    c = p["counts"]
    print(f"scraper feeds -> job_sources : {c['sources']}")
    print(f"job articles  -> job_postings: {c['postings']}")
    print(f"dismissed_jobs-> job_status  : {c['dismissed']}")
    print(f"applied_jobs  -> job_status  : {c['applied']}")
    print(f"article_scores rows inspected: {c['article_scores']}")

    if not args.apply:
        print("\ndry run; pass --apply to write")
        conn.close()
        return 0

    migrate(conn, p)
    conn.commit()

    if args.drop_legacy:
        for t in LEGACY_TABLES:
            conn.execute(f"DROP TABLE IF EXISTS {t}")
        conn.commit()
        print(f"dropped: {', '.join(LEGACY_TABLES)}")

    for t in ("job_sources", "job_postings", "job_status", "articles"):
        n = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        print(f"{t:14s}: {n}")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
