#!/usr/bin/env python3
"""Subscribe to X accounts through the self-hosted RSSHub.

    uv run scripts/add_x_feeds.py elonmusk karpathy
    uv run scripts/add_x_feeds.py --no-replies somebody

Each handle becomes an ordinary RSS feed in the "X" group, pointing at
RSSHub's user-timeline route. With replies on (the default) the feed carries
the account's posts and the replies it writes; RSSHub needs
``TWITTER_AUTH_TOKEN`` in ``../rsshub/.env`` for that. Feeds are keyed on
their URL, so running this again for a handle is a no-op.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import feeds
from core.schema import init_db
from tasks import rss

RSSHUB = "http://127.0.0.1:1200"


def feed_url(handle: str, replies: bool) -> str:
    params = "includeReplies=true" if replies else "includeReplies=false"
    return f"{RSSHUB}/twitter/user/{handle}/{params}"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("handles", nargs="+", help="X usernames, with or without @")
    ap.add_argument("--no-replies", action="store_true", help="posts only")
    ap.add_argument("--group", default="X", help="group to file the feeds under")
    ap.add_argument("--priority", type=int, default=5)
    args = ap.parse_args()

    init_db()
    group_id = feeds.ensure_group(args.group)
    for raw in args.handles:
        handle = raw.lstrip("@").strip()
        url = feed_url(handle, replies=not args.no_replies)
        feed_id = feeds.ensure_feed(url, priority=args.priority, group_id=group_id)
        feeds.update_feed(feed_id, title=f"@{handle}")
        rss.fetch_feed(feed_id, force=True)
        print(f"@{handle}: feed {feed_id} -> {url}")


if __name__ == "__main__":
    main()
