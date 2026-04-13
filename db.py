import json
import sqlite3
import time
from pathlib import Path

DB_PATH = Path(__file__).parent / "data" / "rss.db"
CACHE_MAX_AGE = 3600  # 1 hour
UNSAVED_TTL = 7 * 24 * 3600  # 1 week
SCRAPER_CACHE_MAX_AGE = 14400  # 4 hours

DB_PATH.parent.mkdir(exist_ok=True)


def get_db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL DEFAULT '',
            parent_id INTEGER REFERENCES groups(id) ON DELETE SET NULL,
            color_text TEXT NOT NULL DEFAULT '#1a1a1a',
            color_bg TEXT NOT NULL DEFAULT '#dddddd',
            sort_order INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS feeds (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            priority INTEGER NOT NULL DEFAULT 5,
            color_text TEXT NOT NULL DEFAULT '#1a1a1a',
            color_bg TEXT NOT NULL DEFAULT '#eeeeee',
            group_id INTEGER REFERENCES groups(id) ON DELETE SET NULL,
            last_fetched REAL NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS articles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            feed_id INTEGER NOT NULL REFERENCES feeds(id),
            title TEXT NOT NULL,
            link TEXT NOT NULL,
            timestamp REAL NOT NULL DEFAULT 0,
            date_str TEXT NOT NULL DEFAULT '',
            saved INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_articles_link ON articles(link);
        CREATE INDEX IF NOT EXISTS idx_articles_feed ON articles(feed_id);
        CREATE INDEX IF NOT EXISTS idx_articles_saved ON articles(saved);
        CREATE TABLE IF NOT EXISTS scraper_configs (
            feed_id INTEGER PRIMARY KEY REFERENCES feeds(id) ON DELETE CASCADE,
            scraper_type TEXT NOT NULL,
            config_json TEXT NOT NULL DEFAULT '{}',
            keywords TEXT NOT NULL DEFAULT '',
            refresh_interval INTEGER NOT NULL DEFAULT 14400
        );
        CREATE TABLE IF NOT EXISTS article_scores (
            article_id INTEGER PRIMARY KEY REFERENCES articles(id) ON DELETE CASCADE,
            keyword_score REAL NOT NULL DEFAULT 0.0,
            llm_score REAL NOT NULL DEFAULT -1.0,
            llm_summary TEXT NOT NULL DEFAULT '',
            dismissed INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_article_scores_dismissed ON article_scores(dismissed);
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS tts_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            article_link TEXT NOT NULL,
            article_title TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            error_message TEXT NOT NULL DEFAULT '',
            output_path TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_tts_jobs_status ON tts_jobs(status);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_tts_jobs_link ON tts_jobs(article_link);
        CREATE TABLE IF NOT EXISTS zotero_items (
            key TEXT PRIMARY KEY,
            version INTEGER NOT NULL DEFAULT 0,
            title TEXT NOT NULL DEFAULT '',
            creators TEXT NOT NULL DEFAULT '',
            item_type TEXT NOT NULL DEFAULT '',
            publication TEXT NOT NULL DEFAULT '',
            date TEXT NOT NULL DEFAULT '',
            abstract TEXT NOT NULL DEFAULT '',
            url TEXT NOT NULL DEFAULT '',
            doi TEXT NOT NULL DEFAULT '',
            pdf_path TEXT NOT NULL DEFAULT '',
            pdf_url TEXT NOT NULL DEFAULT '',
            linked_urls TEXT NOT NULL DEFAULT '',
            tags TEXT NOT NULL DEFAULT '',
            collections TEXT NOT NULL DEFAULT '',
            date_added REAL NOT NULL DEFAULT 0,
            date_modified REAL NOT NULL DEFAULT 0,
            fetched_at REAL NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_zotero_date_added ON zotero_items(date_added DESC);
    """)
    # migrations
    cols = [r[1] for r in conn.execute("PRAGMA table_info(feeds)").fetchall()]
    if "group_id" not in cols:
        conn.execute("ALTER TABLE feeds ADD COLUMN group_id INTEGER REFERENCES groups(id) ON DELETE SET NULL")
        conn.commit()
    if "feed_type" not in cols:
        conn.execute("ALTER TABLE feeds ADD COLUMN feed_type TEXT NOT NULL DEFAULT 'rss'")
        conn.commit()
    # tts_jobs migrations
    tts_cols = [r[1] for r in conn.execute("PRAGMA table_info(tts_jobs)").fetchall()]
    if tts_cols and "tts_instruct" not in tts_cols:
        conn.execute("ALTER TABLE tts_jobs ADD COLUMN tts_instruct TEXT NOT NULL DEFAULT ''")
        conn.commit()
    # ensure a special "Manual" feed exists for manually saved links
    row = conn.execute("SELECT id FROM feeds WHERE url = '__manual__'").fetchone()
    if not row:
        conn.execute(
            "INSERT INTO feeds (url, title, color_text, color_bg) VALUES ('__manual__', 'Saved', '#1a1a1a', '#eeeeee')"
        )
        conn.commit()
    conn.commit()
    conn.close()


# --- groups ---

def create_group(name, parent_id=None, color_text="#1a1a1a", color_bg="#ddd", sort_order=0):
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO groups (name, parent_id, color_text, color_bg, sort_order) VALUES (?, ?, ?, ?, ?)",
        (name, parent_id, color_text, color_bg, sort_order),
    )
    conn.commit()
    gid = cur.lastrowid
    conn.close()
    return gid


def ensure_group(name, parent_id=None):
    conn = get_db()
    if parent_id:
        row = conn.execute(
            "SELECT id FROM groups WHERE name = ? AND parent_id = ?", (name, parent_id)
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT id FROM groups WHERE name = ? AND parent_id IS NULL", (name,)
        ).fetchone()
    if row:
        conn.close()
        return row["id"]
    conn.close()
    return create_group(name, parent_id=parent_id)


def get_group(group_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_all_groups():
    conn = get_db()
    rows = conn.execute("SELECT * FROM groups ORDER BY sort_order, name").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_group(group_id, name=None, parent_id=None, color_text=None, color_bg=None, sort_order=None, clear_parent=False):
    conn = get_db()
    updates = []
    params = []
    if name is not None:
        updates.append("name = ?")
        params.append(name)
    if clear_parent:
        updates.append("parent_id = NULL")
    elif parent_id is not None:
        updates.append("parent_id = ?")
        params.append(parent_id)
    if color_text is not None:
        updates.append("color_text = ?")
        params.append(color_text)
    if color_bg is not None:
        updates.append("color_bg = ?")
        params.append(color_bg)
    if sort_order is not None:
        updates.append("sort_order = ?")
        params.append(sort_order)
    if updates:
        params.append(group_id)
        conn.execute(f"UPDATE groups SET {', '.join(updates)} WHERE id = ?", params)
        conn.commit()
    conn.close()


def delete_group(group_id):
    conn = get_db()
    # move children up to this group's parent
    row = conn.execute("SELECT parent_id FROM groups WHERE id = ?", (group_id,)).fetchone()
    parent = row["parent_id"] if row else None
    conn.execute("UPDATE groups SET parent_id = ? WHERE parent_id = ?", (parent, group_id))
    conn.execute("UPDATE feeds SET group_id = NULL WHERE group_id = ?", (group_id,))
    conn.execute("DELETE FROM groups WHERE id = ?", (group_id,))
    conn.commit()
    conn.close()


def delete_feed(feed_id):
    conn = get_db()
    conn.execute("DELETE FROM articles WHERE feed_id = ?", (feed_id,))
    conn.execute("DELETE FROM feeds WHERE id = ?", (feed_id,))
    conn.commit()
    conn.close()


def get_descendant_group_ids(group_id):
    """Get all descendant group IDs (inclusive) via iterative BFS."""
    conn = get_db()
    result = [group_id]
    queue = [group_id]
    while queue:
        current = queue.pop(0)
        children = conn.execute(
            "SELECT id FROM groups WHERE parent_id = ?", (current,)
        ).fetchall()
        for c in children:
            result.append(c["id"])
            queue.append(c["id"])
    conn.close()
    return result


def build_group_tree():
    """Build nested tree structure for display. Returns list of root nodes."""
    groups = get_all_groups()
    feeds = get_all_feeds()

    by_id = {}
    for g in groups:
        g["children"] = []
        g["feeds"] = []
        by_id[g["id"]] = g

    for f in feeds:
        gid = f.get("group_id")
        if gid and gid in by_id:
            by_id[gid]["feeds"].append(f)

    roots = []
    ungrouped_feeds = [f for f in feeds if not f.get("group_id") or f["group_id"] not in by_id]

    for g in groups:
        pid = g["parent_id"]
        if pid and pid in by_id:
            by_id[pid]["children"].append(g)
        else:
            roots.append(g)

    return roots, ungrouped_feeds


# --- feeds ---

def ensure_feed(url, priority=5, group_id=None):
    conn = get_db()
    row = conn.execute("SELECT id FROM feeds WHERE url = ?", (url,)).fetchone()
    if row:
        updates = ["priority = ?"]
        params = [priority]
        if group_id is not None:
            updates.append("group_id = ?")
            params.append(group_id)
        params.append(row["id"])
        conn.execute(f"UPDATE feeds SET {', '.join(updates)} WHERE id = ?", params)
        conn.commit()
        feed_id = row["id"]
    else:
        cur = conn.execute(
            "INSERT INTO feeds (url, priority, group_id) VALUES (?, ?, ?)",
            (url, priority, group_id),
        )
        conn.commit()
        feed_id = cur.lastrowid
    conn.close()
    return feed_id


def get_feed(feed_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM feeds WHERE id = ?", (feed_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_all_feeds():
    conn = get_db()
    rows = conn.execute("SELECT * FROM feeds ORDER BY priority, title").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_feed_config(feed_id, title=None, priority=None, color_text=None, color_bg=None, group_id=None, clear_group=False):
    conn = get_db()
    updates = []
    params = []
    if title is not None:
        updates.append("title = ?")
        params.append(title)
    if priority is not None:
        updates.append("priority = ?")
        params.append(priority)
    if color_text is not None:
        updates.append("color_text = ?")
        params.append(color_text)
    if color_bg is not None:
        updates.append("color_bg = ?")
        params.append(color_bg)
    if clear_group:
        updates.append("group_id = NULL")
    elif group_id is not None:
        updates.append("group_id = ?")
        params.append(group_id)
    if updates:
        params.append(feed_id)
        conn.execute(f"UPDATE feeds SET {', '.join(updates)} WHERE id = ?", params)
        conn.commit()
    conn.close()


def update_feed_title(feed_id, title):
    conn = get_db()
    conn.execute(
        "UPDATE feeds SET title = ? WHERE id = ? AND title = ''", (title, feed_id)
    )
    conn.commit()
    conn.close()


def set_last_fetched(feed_id, ts=None):
    conn = get_db()
    conn.execute(
        "UPDATE feeds SET last_fetched = ? WHERE id = ?", (ts or time.time(), feed_id)
    )
    conn.commit()
    conn.close()


def feed_needs_refresh(feed_id):
    conn = get_db()
    row = conn.execute("SELECT last_fetched FROM feeds WHERE id = ?", (feed_id,)).fetchone()
    conn.close()
    if not row:
        return True
    return (time.time() - row["last_fetched"]) > CACHE_MAX_AGE


# --- articles ---

def upsert_articles(feed_id, articles):
    conn = get_db()
    now = time.time()
    for a in articles:
        conn.execute(
            """INSERT INTO articles (feed_id, title, link, timestamp, date_str, created_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(link) DO UPDATE SET
                   title = excluded.title,
                   timestamp = excluded.timestamp,
                   date_str = excluded.date_str
            """,
            (feed_id, a["title"], a["link"], a["timestamp"], a["date_str"], now),
        )
    conn.commit()
    conn.close()


def get_articles(feed_id=None, group_id=None, saved_only=False, sort_by="newest",
                  include_dismissed=False):
    conn = get_db()
    query = """
        SELECT a.*, f.title as feed_title, f.url as feed_url,
               f.priority, f.color_text, f.color_bg, f.id as fid,
               f.group_id, f.feed_type,
               COALESCE(s.keyword_score, 0) as keyword_score,
               COALESCE(s.llm_score, -1) as llm_score,
               COALESCE(s.llm_summary, '') as llm_summary,
               COALESCE(s.dismissed, 0) as dismissed
        FROM articles a
        JOIN feeds f ON a.feed_id = f.id
        LEFT JOIN article_scores s ON a.id = s.article_id
    """
    conditions = []
    params = []
    if feed_id:
        conditions.append("a.feed_id = ?")
        params.append(feed_id)
    elif group_id:
        group_ids = get_descendant_group_ids(group_id)
        placeholders = ",".join("?" * len(group_ids))
        conditions.append(f"f.group_id IN ({placeholders})")
        params.extend(group_ids)
    if saved_only:
        conditions.append("a.saved = 1")
    if not include_dismissed:
        conditions.append("(s.dismissed IS NULL OR s.dismissed = 0)")
    if conditions:
        query += " WHERE " + " AND ".join(conditions)

    date_desc = "DATE(a.timestamp, 'unixepoch') DESC"
    default_order = f"{date_desc}, f.priority ASC, a.timestamp DESC, a.title ASC"

    if sort_by == "newest":
        query += f" ORDER BY {default_order}"
    elif sort_by == "oldest":
        query += f" ORDER BY DATE(a.timestamp, 'unixepoch') ASC, f.priority ASC, a.timestamp ASC, a.title ASC"
    elif sort_by == "feed":
        query += f" ORDER BY f.title, {date_desc}, a.timestamp DESC, a.title ASC"
    elif sort_by == "priority":
        query += f" ORDER BY {default_order}"
    elif sort_by == "relevance":
        query += " ORDER BY COALESCE(s.keyword_score, 0) DESC, COALESCE(s.llm_score, -1) DESC, a.timestamp DESC"

    rows = conn.execute(query, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_article_by_link(link):
    conn = get_db()
    row = conn.execute(
        """SELECT a.*, f.title as feed_title, f.url as feed_url,
                  f.priority, f.color_text, f.color_bg, f.id as fid,
                  f.group_id, f.feed_type,
                  COALESCE(s.keyword_score, 0) as keyword_score,
                  COALESCE(s.llm_score, -1) as llm_score,
                  COALESCE(s.llm_summary, '') as llm_summary,
                  COALESCE(s.dismissed, 0) as dismissed
           FROM articles a
           JOIN feeds f ON a.feed_id = f.id
           LEFT JOIN article_scores s ON a.id = s.article_id
           WHERE a.link = ?""",
        (link,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def set_saved(link, saved):
    conn = get_db()
    conn.execute("UPDATE articles SET saved = ? WHERE link = ?", (1 if saved else 0, link))
    conn.commit()
    conn.close()


def save_manual(link, title=""):
    conn = get_db()
    manual = conn.execute("SELECT id FROM feeds WHERE url = '__manual__'").fetchone()
    feed_id = manual["id"]
    now = time.time()
    conn.execute(
        """INSERT INTO articles (feed_id, title, link, timestamp, date_str, saved, created_at)
           VALUES (?, ?, ?, ?, ?, 1, ?)
           ON CONFLICT(link) DO UPDATE SET saved = 1, title = CASE WHEN excluded.title != '' THEN excluded.title ELSE title END
        """,
        (feed_id, title or link, link, now, "", now),
    )
    conn.commit()
    conn.close()


def cleanup_old():
    conn = get_db()
    cutoff = time.time() - UNSAVED_TTL
    conn.execute(
        "DELETE FROM articles WHERE saved = 0 AND created_at < ?", (cutoff,)
    )
    conn.commit()
    conn.close()


# --- scraper configs ---

def get_scraper_config(feed_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM scraper_configs WHERE feed_id = ?", (feed_id,)).fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    d["config"] = json.loads(d["config_json"])
    return d


def save_scraper_config(feed_id, scraper_type, config=None, keywords="", refresh_interval=14400):
    conn = get_db()
    config_json = json.dumps(config or {})
    conn.execute(
        """INSERT INTO scraper_configs (feed_id, scraper_type, config_json, keywords, refresh_interval)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(feed_id) DO UPDATE SET
               scraper_type = excluded.scraper_type,
               config_json = excluded.config_json,
               keywords = excluded.keywords,
               refresh_interval = excluded.refresh_interval
        """,
        (feed_id, scraper_type, config_json, keywords, refresh_interval),
    )
    conn.commit()
    conn.close()


def update_scraper_keywords(feed_id, keywords):
    conn = get_db()
    conn.execute("UPDATE scraper_configs SET keywords = ? WHERE feed_id = ?", (keywords, feed_id))
    conn.commit()
    conn.close()


def scraper_feed_needs_refresh(feed_id):
    conn = get_db()
    feed = conn.execute("SELECT last_fetched FROM feeds WHERE id = ?", (feed_id,)).fetchone()
    sc = conn.execute("SELECT refresh_interval FROM scraper_configs WHERE feed_id = ?", (feed_id,)).fetchone()
    conn.close()
    if not feed:
        return True
    interval = sc["refresh_interval"] if sc else SCRAPER_CACHE_MAX_AGE
    return (time.time() - feed["last_fetched"]) > interval


def create_scraper_feed(url, title, scraper_type, config=None, keywords="", priority=5, group_id=None):
    """Create a new scraper-type feed with its config. Returns feed_id."""
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO feeds (url, title, priority, group_id, feed_type) VALUES (?, ?, ?, ?, 'scraper')",
        (url, title, priority, group_id),
    )
    feed_id = cur.lastrowid
    conn.commit()
    conn.close()
    save_scraper_config(feed_id, scraper_type, config=config, keywords=keywords)
    return feed_id


# --- article scores ---

def compute_keyword_score(title, keywords):
    if not keywords or not keywords.strip():
        return 0.0
    kws = [k.strip().lower() for k in keywords.split(",") if k.strip()]
    if not kws:
        return 0.0
    title_lower = title.lower()
    matches = sum(1 for kw in kws if kw in title_lower)
    return matches / len(kws)


def upsert_job_articles(feed_id, ads, keywords=""):
    """Upsert scraped job ads as articles and create/update their keyword scores."""
    conn = get_db()
    now = time.time()
    for ad in ads:
        if not ad.link:
            continue
        conn.execute(
            """INSERT INTO articles (feed_id, title, link, timestamp, date_str, created_at)
               VALUES (?, ?, ?, ?, '', ?)
               ON CONFLICT(link) DO UPDATE SET
                   title = excluded.title,
                   timestamp = excluded.timestamp
            """,
            (feed_id, ad.title, ad.link, now, now),
        )
        row = conn.execute("SELECT id FROM articles WHERE link = ?", (ad.link,)).fetchone()
        if row:
            score = compute_keyword_score(ad.title, keywords)
            conn.execute(
                """INSERT INTO article_scores (article_id, keyword_score)
                   VALUES (?, ?)
                   ON CONFLICT(article_id) DO UPDATE SET keyword_score = excluded.keyword_score
                """,
                (row["id"], score),
            )
    conn.commit()
    conn.close()


def dismiss_article(article_id):
    conn = get_db()
    conn.execute(
        """INSERT INTO article_scores (article_id, dismissed) VALUES (?, 1)
           ON CONFLICT(article_id) DO UPDATE SET dismissed = 1""",
        (article_id,),
    )
    conn.commit()
    conn.close()


def undismiss_article(article_id):
    conn = get_db()
    conn.execute("UPDATE article_scores SET dismissed = 0 WHERE article_id = ?", (article_id,))
    conn.commit()
    conn.close()


def get_unscored_articles(feed_id=None):
    """Get articles with llm_score = -1 (not yet LLM-scored)."""
    conn = get_db()
    query = """
        SELECT a.id, a.title, a.link, a.feed_id
        FROM articles a
        JOIN article_scores s ON a.id = s.article_id
        WHERE s.llm_score = -1.0
    """
    params = []
    if feed_id:
        query += " AND a.feed_id = ?"
        params.append(feed_id)
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_article_score(article_id, llm_score, llm_summary=""):
    conn = get_db()
    conn.execute(
        "UPDATE article_scores SET llm_score = ?, llm_summary = ? WHERE article_id = ?",
        (llm_score, llm_summary, article_id),
    )
    conn.commit()
    conn.close()


# --- settings ---

def get_setting(key, default=""):
    conn = get_db()
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default


def set_setting(key, value):
    conn = get_db()
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()
    conn.close()


# --- tts jobs ---

def create_tts_job(link, title=""):
    conn = get_db()
    now = time.time()
    try:
        cur = conn.execute(
            "INSERT OR IGNORE INTO tts_jobs (article_link, article_title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (link, title, now, now),
        )
        conn.commit()
        if cur.rowcount == 0:
            row = conn.execute("SELECT * FROM tts_jobs WHERE article_link = ?", (link,)).fetchone()
            conn.close()
            return dict(row) if row else None
        row = conn.execute("SELECT * FROM tts_jobs WHERE id = ?", (cur.lastrowid,)).fetchone()
        conn.close()
        return dict(row) if row else None
    except Exception:
        conn.close()
        return None


def get_tts_job_by_link(link):
    conn = get_db()
    row = conn.execute("SELECT * FROM tts_jobs WHERE article_link = ?", (link,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_pending_tts_jobs():
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM tts_jobs WHERE status = 'pending' ORDER BY created_at"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_tts_job_status(job_id, status, output_path="", error_message=""):
    conn = get_db()
    conn.execute(
        "UPDATE tts_jobs SET status = ?, output_path = ?, error_message = ?, updated_at = ? WHERE id = ?",
        (status, output_path, error_message, time.time(), job_id),
    )
    conn.commit()
    conn.close()


def get_all_tts_jobs(limit=50):
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM tts_jobs ORDER BY created_at DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def reset_tts_job(link):
    conn = get_db()
    conn.execute(
        "UPDATE tts_jobs SET status = 'pending', error_message = '', updated_at = ? WHERE article_link = ?",
        (time.time(), link),
    )
    conn.commit()
    conn.close()


# --- zotero items ---

def upsert_zotero_item(item):
    conn = get_db()
    conn.execute(
        """INSERT INTO zotero_items
             (key, version, title, creators, item_type, publication, date,
              abstract, url, doi, pdf_path, pdf_url, linked_urls, tags, collections,
              date_added, date_modified, fetched_at)
           VALUES (:key, :version, :title, :creators, :item_type, :publication, :date,
                   :abstract, :url, :doi, :pdf_path, :pdf_url, :linked_urls, :tags, :collections,
                   :date_added, :date_modified, :fetched_at)
           ON CONFLICT(key) DO UPDATE SET
             version = excluded.version,
             title = excluded.title,
             creators = excluded.creators,
             item_type = excluded.item_type,
             publication = excluded.publication,
             date = excluded.date,
             abstract = excluded.abstract,
             url = excluded.url,
             doi = excluded.doi,
             pdf_path = excluded.pdf_path,
             pdf_url = excluded.pdf_url,
             linked_urls = excluded.linked_urls,
             tags = excluded.tags,
             collections = excluded.collections,
             date_added = excluded.date_added,
             date_modified = excluded.date_modified,
             fetched_at = excluded.fetched_at
        """,
        item,
    )
    conn.commit()
    conn.close()


def get_zotero_items(sort_by="newest", limit=500):
    conn = get_db()
    order = "date_added DESC" if sort_by == "newest" else "date_added ASC"
    rows = conn.execute(
        f"SELECT * FROM zotero_items ORDER BY {order} LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_zotero_item(key):
    conn = get_db()
    row = conn.execute("SELECT * FROM zotero_items WHERE key = ?", (key,)).fetchone()
    conn.close()
    return dict(row) if row else None


def prune_zotero_items(keep_keys):
    """Delete zotero_items whose key not in keep_keys. Returns count removed."""
    conn = get_db()
    if not keep_keys:
        cur = conn.execute("DELETE FROM zotero_items")
    else:
        placeholders = ",".join("?" * len(keep_keys))
        cur = conn.execute(
            f"DELETE FROM zotero_items WHERE key NOT IN ({placeholders})",
            list(keep_keys),
        )
    n = cur.rowcount
    conn.commit()
    conn.close()
    return n


def delete_tts_job(job_id):
    """Delete a TTS job and return its output_path so the caller can remove the file."""
    conn = get_db()
    row = conn.execute("SELECT output_path FROM tts_jobs WHERE id = ?", (job_id,)).fetchone()
    output_path = row["output_path"] if row and row["output_path"] else None
    conn.execute("DELETE FROM tts_jobs WHERE id = ?", (job_id,))
    conn.commit()
    conn.close()
    return output_path
