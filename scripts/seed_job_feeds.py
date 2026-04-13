#!/usr/bin/env python3
"""Seed the database with Swiss university job feeds under a 'Jobs' group."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db
from scrapers import get_default_config

JOB_FEEDS = [
    {
        "url": "https://jobs.ethz.ch/",
        "title": "ETH Jobs",
        "scraper_type": "ethz",
        "keywords": "software, data, machine learning",
        "priority": 3,
    },
    {
        "url": "https://jobs.unibas.ch/?lang=en",
        "title": "Unibas Jobs",
        "scraper_type": "unibas",
        "keywords": "software, data, machine learning",
        "priority": 3,
    },
    {
        "url": "https://ohws.prospective.ch/public/v1/medium/1001892/",
        "title": "Unibe Jobs",
        "scraper_type": "unibe",
        "keywords": "software, data, machine learning",
        "priority": 3,
    },
]


def main():
    db.init_db()
    group_id = db.ensure_group("Jobs")

    for jf in JOB_FEEDS:
        conn = db.get_db()
        row = conn.execute("SELECT id FROM feeds WHERE url = ?", (jf["url"],)).fetchone()
        conn.close()

        if row:
            # already exists — just ensure it has the Jobs group
            feed = db.get_feed(row["id"])
            if not feed.get("group_id"):
                db.update_feed_config(row["id"], group_id=group_id)
            print(f"  exists: {jf['title']} (id={row['id']}), ensured group=Jobs")
            continue

        config = get_default_config(jf["scraper_type"])
        feed_id = db.create_scraper_feed(
            url=jf["url"],
            title=jf["title"],
            scraper_type=jf["scraper_type"],
            config=config,
            keywords=jf.get("keywords", ""),
            priority=jf.get("priority", 5),
            group_id=group_id,
        )
        print(f"  created: {jf['title']} (id={feed_id})")

    print("Done.")


if __name__ == "__main__":
    main()
