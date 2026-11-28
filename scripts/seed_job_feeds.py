#!/usr/bin/env python3
"""Seed the database with Swiss university job sources.

``jobs.create_source`` upserts on the URL, so running this repeatedly is safe
and is also how you edit a source's keywords or priority: change the entry
below and run it again.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import jobs
from core.schema import init_db
from scrapers import get_default_config

JOB_SOURCES = [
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
    init_db()
    for source in JOB_SOURCES:
        source_id = jobs.create_source(
            source["url"],
            source["title"],
            source["scraper_type"],
            config=get_default_config(source["scraper_type"]),
            keywords=source.get("keywords", ""),
            priority=source.get("priority", 5),
        )
        print(f"  {source['title']} (id={source_id})")
    print("Done.")


if __name__ == "__main__":
    main()
