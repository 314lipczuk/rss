"""Schema definition and forward-only migrations.

The schema is split by content type. ``articles`` holds RSS/Atom items only.
Job postings live in their own tables, and any future source (newsletters,
podcasts, listings) gets its own table too rather than being squeezed into
``articles``.

Two-table split for jobs is deliberate:

* ``job_postings`` is scraper output. It is derived data and may be wiped and
  rebuilt at any time.
* ``job_status`` is the user's decisions, keyed by ``name_hash`` (a hash of the
  posting title) so a dismissal survives the posting being re-scraped or the
  postings table being rebuilt from scratch.
"""

from __future__ import annotations

from core.conn import cursor

SCHEMA = """
CREATE TABLE IF NOT EXISTS groups (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL DEFAULT '',
    parent_id   INTEGER REFERENCES groups(id) ON DELETE SET NULL,
    color_text  TEXT    NOT NULL DEFAULT '#1a1a1a',
    color_bg    TEXT    NOT NULL DEFAULT '#dddddd',
    sort_order  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS feeds (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    url          TEXT    UNIQUE NOT NULL,
    title        TEXT    NOT NULL DEFAULT '',
    priority     INTEGER NOT NULL DEFAULT 5,
    color_text   TEXT    NOT NULL DEFAULT '#1a1a1a',
    color_bg     TEXT    NOT NULL DEFAULT '#eeeeee',
    group_id     INTEGER REFERENCES groups(id) ON DELETE SET NULL,
    feed_type    TEXT    NOT NULL DEFAULT 'rss',
    last_fetched REAL    NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS articles (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    feed_id    INTEGER NOT NULL REFERENCES feeds(id),
    title      TEXT    NOT NULL,
    link       TEXT    NOT NULL,
    timestamp  REAL    NOT NULL DEFAULT 0,
    date_str   TEXT    NOT NULL DEFAULT '',
    saved      INTEGER NOT NULL DEFAULT 0,
    dismissed  INTEGER NOT NULL DEFAULT 0,
    created_at REAL    NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_articles_link      ON articles(link);
CREATE        INDEX IF NOT EXISTS idx_articles_feed      ON articles(feed_id);
CREATE        INDEX IF NOT EXISTS idx_articles_saved     ON articles(saved);
CREATE        INDEX IF NOT EXISTS idx_articles_dismissed ON articles(dismissed);

CREATE TABLE IF NOT EXISTS job_sources (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    url              TEXT    UNIQUE NOT NULL,
    title            TEXT    NOT NULL DEFAULT '',
    scraper_type     TEXT    NOT NULL,
    config_json      TEXT    NOT NULL DEFAULT '{}',
    keywords         TEXT    NOT NULL DEFAULT '',
    color_text       TEXT    NOT NULL DEFAULT '#1a1a1a',
    color_bg         TEXT    NOT NULL DEFAULT '#eeeeee',
    refresh_interval INTEGER NOT NULL DEFAULT 14400,
    priority         INTEGER NOT NULL DEFAULT 5,
    enabled          INTEGER NOT NULL DEFAULT 1,
    last_fetched     REAL    NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS job_postings (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id     INTEGER NOT NULL REFERENCES job_sources(id) ON DELETE CASCADE,
    name_hash     TEXT    NOT NULL,
    title         TEXT    NOT NULL,
    link          TEXT    NOT NULL,
    description   TEXT    NOT NULL DEFAULT '',
    posted_at     REAL    NOT NULL DEFAULT 0,
    first_seen    REAL    NOT NULL,
    last_seen     REAL    NOT NULL,
    keyword_score REAL    NOT NULL DEFAULT 0.0,
    llm_score     REAL    NOT NULL DEFAULT -1.0,
    llm_summary   TEXT    NOT NULL DEFAULT '',
    -- filled by the analyse task
    language               TEXT NOT NULL DEFAULT '',
    needs_translation      INTEGER NOT NULL DEFAULT 0,
    title_translated       TEXT NOT NULL DEFAULT '',
    description_translated TEXT NOT NULL DEFAULT '',
    metrics_json           TEXT NOT NULL DEFAULT '{}',
    workload_pct           REAL NOT NULL DEFAULT 0.0,
    analysed_at            REAL NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_job_postings_link   ON job_postings(link);
CREATE        INDEX IF NOT EXISTS idx_job_postings_source ON job_postings(source_id);
CREATE        INDEX IF NOT EXISTS idx_job_postings_hash   ON job_postings(name_hash);

-- User decisions about a job, keyed by title hash so they outlive the posting.
CREATE TABLE IF NOT EXISTS job_status (
    name_hash  TEXT PRIMARY KEY,
    status     TEXT NOT NULL,             -- dismissed | applied
    title      TEXT NOT NULL DEFAULT '',
    note       TEXT NOT NULL DEFAULT '',  -- ad text captured when applying
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_job_status_status ON job_status(status);

CREATE TABLE IF NOT EXISTS zotero_items (
    key           TEXT PRIMARY KEY,
    version       INTEGER NOT NULL DEFAULT 0,
    title         TEXT NOT NULL DEFAULT '',
    creators      TEXT NOT NULL DEFAULT '',
    item_type     TEXT NOT NULL DEFAULT '',
    publication   TEXT NOT NULL DEFAULT '',
    date          TEXT NOT NULL DEFAULT '',
    abstract      TEXT NOT NULL DEFAULT '',
    url           TEXT NOT NULL DEFAULT '',
    doi           TEXT NOT NULL DEFAULT '',
    pdf_path      TEXT NOT NULL DEFAULT '',
    pdf_url       TEXT NOT NULL DEFAULT '',
    linked_urls   TEXT NOT NULL DEFAULT '',
    tags          TEXT NOT NULL DEFAULT '',
    collections   TEXT NOT NULL DEFAULT '',
    date_added    REAL NOT NULL DEFAULT 0,
    date_modified REAL NOT NULL DEFAULT 0,
    fetched_at    REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_zotero_date_added ON zotero_items(date_added DESC);

CREATE TABLE IF NOT EXISTS tts_jobs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    article_link  TEXT NOT NULL,
    article_title TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'pending',
    error_message TEXT NOT NULL DEFAULT '',
    output_path   TEXT NOT NULL DEFAULT '',
    tts_instruct  TEXT NOT NULL DEFAULT '',
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);
CREATE        INDEX IF NOT EXISTS idx_tts_jobs_status ON tts_jobs(status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tts_jobs_link   ON tts_jobs(article_link);

CREATE TABLE IF NOT EXISTS yt_jobs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_key      TEXT NOT NULL,
    kind            TEXT NOT NULL DEFAULT 'video',
    url             TEXT NOT NULL,
    title           TEXT NOT NULL DEFAULT '',
    playlist_title  TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'pending',
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    method          TEXT NOT NULL DEFAULT '',
    local_path      TEXT NOT NULL DEFAULT '',
    remote_path     TEXT NOT NULL DEFAULT '',
    error_message   TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_yt_jobs_key    ON yt_jobs(source_key);
CREATE        INDEX IF NOT EXISTS idx_yt_jobs_status ON yt_jobs(status);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
"""


def _columns(conn, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _add_missing_columns(conn) -> None:
    """Bring a pre-split database up to the columns declared above.

    ``CREATE TABLE IF NOT EXISTS`` is a no-op on an existing table, so columns
    added after a table was first created have to be patched in by hand.
    """
    additions = {
        "feeds": [("feed_type", "TEXT NOT NULL DEFAULT 'rss'"),
                  ("group_id", "INTEGER REFERENCES groups(id) ON DELETE SET NULL")],
        "articles": [("dismissed", "INTEGER NOT NULL DEFAULT 0")],
        "job_sources": [("color_text", "TEXT NOT NULL DEFAULT '#1a1a1a'"),
                        ("color_bg", "TEXT NOT NULL DEFAULT '#eeeeee'")],
        "job_postings": [("language", "TEXT NOT NULL DEFAULT ''"),
                         ("needs_translation", "INTEGER NOT NULL DEFAULT 0"),
                         ("title_translated", "TEXT NOT NULL DEFAULT ''"),
                         ("description_translated", "TEXT NOT NULL DEFAULT ''"),
                         ("metrics_json", "TEXT NOT NULL DEFAULT '{}'"),
                         ("workload_pct", "REAL NOT NULL DEFAULT 0.0"),
                         ("analysed_at", "REAL NOT NULL DEFAULT 0")],
        "tts_jobs": [("tts_instruct", "TEXT NOT NULL DEFAULT ''")],
    }
    for table, cols in additions.items():
        existing = _columns(conn, table)
        if not existing:
            continue
        for name, decl in cols:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def _statements(script: str) -> list[str]:
    return [s.strip() for s in script.split(";") if s.strip()]


def init_db() -> None:
    """Create anything missing. Safe to call on every entry point.

    Tables go in first, then any column added to a table that already existed,
    and only then the indexes — an index on a freshly added column cannot be
    created before the column is there.
    """
    statements = _statements(SCHEMA)
    tables = [s for s in statements if "INDEX" not in s.split("(", 1)[0].upper()]
    indexes = [s for s in statements if "INDEX" in s.split("(", 1)[0].upper()]
    with cursor() as conn:
        for sql in tables:
            conn.execute(sql)
        _add_missing_columns(conn)
        for sql in indexes:
            conn.execute(sql)
