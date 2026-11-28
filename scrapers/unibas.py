import re
from typing import Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from scrapers.base import Ad, BaseScraper, dedup, get_httpx_client, make_ad


class UnibasScraper(BaseScraper):
    """Scraper for University of Basel job board (jobs.unibas.ch)."""

    def fetch(self, url: str, config: dict) -> list[Ad]:
        filter_ids = config.get("filter_ids", [1122727, 1083156, 1083160])
        limit = config.get("limit", 10)

        # httpx >=0.28 no longer accepts a list of tuples for form data (it
        # treats each tuple as a raw body chunk). Use a dict; a list value
        # emits the repeated "filter_20" key.
        data = {
            "offset": "0",
            "limit": str(limit),
            "lang": "en",
            "query": "",
            "filter_20": [str(fid) for fid in filter_ids],
        }

        client = get_httpx_client()
        resp = client.post(
            url,
            data=data,
            headers={
                "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "content-type": "application/x-www-form-urlencoded",
            },
        )
        resp.raise_for_status()
        client.close()

        return self._extract_ads(resp.text, url)

    @classmethod
    def default_config(cls) -> dict:
        return {"filter_ids": [1122727, 1083156, 1083160], "limit": 10}

    @staticmethod
    def _normalize_link(raw: Optional[object]) -> Optional[str]:
        if raw is None:
            return None
        if isinstance(raw, str):
            return raw
        if isinstance(raw, (list, tuple)) and raw:
            return str(raw[0])
        return str(raw)

    @classmethod
    def _extract_ads(cls, html: str, base_url: str) -> list[Ad]:
        soup = BeautifulSoup(html, "html.parser")

        selectors = [
            ".joblist-item .title", ".joblist-item h2", ".joblist-item h3",
            ".job-item .title", ".job-item h2", ".job-item h3",
            ".job .title", ".job h2", ".job h3",
            ".listing .title", ".listing h2", ".listing h3",
        ]

        pairs: list[tuple[str, Optional[str]]] = []
        for sel in selectors:
            for el in soup.select(sel):
                title = el.get_text(strip=True)
                if not title:
                    continue
                link_el = el if el.name == "a" else el.find("a")
                link = cls._normalize_link(link_el.get("href") if link_el else None)
                if link:
                    link = urljoin(base_url, link)
                pairs.append((title, link))
        if pairs:
            return _dedup_pairs(pairs)

        # fallback: regex class names
        jobish = soup.find_all(class_=re.compile(r"job|stelle|position", re.I))
        fallback: list[tuple[str, Optional[str]]] = []
        for node in jobish:
            title_el = node.find(["h2", "h3", "a"])
            if title_el:
                text = title_el.get_text(strip=True)
                if text:
                    link_el = title_el if title_el.name == "a" else title_el.find("a")
                    link = cls._normalize_link(link_el.get("href") if link_el else None)
                    if link:
                        link = urljoin(base_url, link)
                    fallback.append((text, link))
        if fallback:
            return _dedup_pairs(fallback)

        # last resort: h2/h3 titles
        titles = [el.get_text(strip=True) for el in soup.find_all(["h2", "h3"])]
        seen: set[str] = set()
        ads = []
        for t in titles:
            if t and t not in seen:
                seen.add(t)
                ads.append(make_ad(t, None))
        return ads


def _dedup_pairs(pairs: list[tuple[str, Optional[str]]]) -> list[Ad]:
    seen: set[tuple[str, Optional[str]]] = set()
    out: list[Ad] = []
    for name, link in pairs:
        key = (name, link)
        if name and key not in seen:
            seen.add(key)
            out.append(make_ad(name, link))
    return out
