"""Refresh RSS/Atom feeds into the ``articles`` table."""

from __future__ import annotations

import calendar
from datetime import datetime, timezone

import feedparser
import httpx

from core import articles, feeds

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/rss+xml, application/xml, text/xml, */*",
}


def _entry_to_item(entry) -> dict | None:
    link = entry.get("link", "")
    if not link:
        return None
    published = entry.get("published_parsed") or entry.get("updated_parsed")
    # feedparser hands back a UTC struct_time. timegm reads it as UTC; mktime
    # would read it as local time and blows up on out-of-range dates.
    ts = calendar.timegm(published) if published else 0
    return {
        "title": entry.get("title", "No title"),
        "link": link,
        "timestamp": ts,
        "date_str": (datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
                     if ts else ""),
    }


def fetch_feed(feed_id: int, force: bool = False) -> int:
    """Fetch one feed. Returns the number of items stored, -1 on error."""
    if not force and not feeds.needs_refresh(feed_id):
        return 0
    feed = feeds.get_feed(feed_id)
    if not feed or feed.url == feeds.MANUAL_FEED_URL:
        return 0
    try:
        resp = httpx.get(feed.url, headers=HEADERS, follow_redirects=True, timeout=10)
        resp.raise_for_status()
        parsed = feedparser.parse(resp.text)
    except Exception as e:
        print(f"  ! {feed.url}: {e}")
        return -1

    title = parsed.feed.get("title", "")
    if title and title != feed.title:
        feeds.update_feed(feed_id, title=title)

    items = [i for i in (_entry_to_item(e) for e in parsed.entries) if i]
    articles.upsert(feed_id, items)
    feeds.mark_fetched(feed_id)
    return len(items)


def run(force: bool = False, prune: bool = True) -> dict:
    stored = errors = 0
    for feed in feeds.all_feeds(include_manual=False):
        n = fetch_feed(feed.id, force=force)
        if n < 0:
            errors += 1
        else:
            stored += n
    pruned = articles.cleanup_old() if prune else 0
    return {"stored": stored, "errors": errors, "pruned": pruned}
