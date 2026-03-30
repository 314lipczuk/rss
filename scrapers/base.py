from abc import ABC, abstractmethod
from dataclasses import dataclass
from hashlib import sha256
from typing import Optional

import httpx


@dataclass(frozen=True)
class Ad:
    title: str
    link: Optional[str]
    name_hash: str


def make_ad(title: str, link: Optional[str]) -> Ad:
    name_hash = sha256(title.encode("utf-8")).hexdigest()
    return Ad(title=title, link=link, name_hash=name_hash)


def dedup(ads: list[Ad]) -> list[Ad]:
    seen: set[tuple[str, Optional[str]]] = set()
    out: list[Ad] = []
    for ad in ads:
        key = (ad.title, ad.link)
        if ad.title and key not in seen:
            seen.add(key)
            out.append(ad)
    return out


def get_httpx_client(**kwargs) -> httpx.Client:
    defaults = {
        "timeout": 30,
        "follow_redirects": True,
        "headers": {"User-Agent": "Mozilla/5.0 (RSS Reader Job Scraper)"},
    }
    defaults.update(kwargs)
    return httpx.Client(**defaults)


class BaseScraper(ABC):
    """Abstract base for job board scrapers.

    Subclass this, implement fetch() and default_config(), then register
    in scrapers/__init__.py.
    """

    @abstractmethod
    def fetch(self, url: str, config: dict) -> list[Ad]:
        """Scrape job listings from the given URL using scraper-specific config."""
        ...

    @classmethod
    @abstractmethod
    def default_config(cls) -> dict:
        """Return default config_json for this scraper type."""
        ...
