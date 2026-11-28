from urllib.parse import urlencode, urljoin

from scrapers.base import Ad, BaseScraper, dedup, get_httpx_client, make_ad


# Facet 10 on the prospective.ch API is the job category. Its values are
# nested: 1160345 is "Administration / Support" and 1160352 is "Research and
# Teaching"; the ids below are leaves under those two. Passing a parent id
# selects everything beneath it.
CATEGORY_IDS = {
    "admin_projects": 1160346,
    "technical": 1160347,
    "laboratory": 1160348,
    "student_admin": 1160350,
    "apprentice": 1160351,
    "student_research": 1160353,
    "doctoral": 1160354,
    "postdoc": 1160355,
    "scientific_employee": 1160356,
    "professorship": 1160357,
}

DEFAULT_CATEGORIES = [
    CATEGORY_IDS["doctoral"],
    CATEGORY_IDS["postdoc"],
    CATEGORY_IDS["scientific_employee"],
    CATEGORY_IDS["student_research"],
    CATEGORY_IDS["student_admin"],
    CATEGORY_IDS["apprentice"],
]

# The endpoint has no cursor, so this is the whole page size, not a page size.
# Bern lists well under a hundred openings at a time.
DEFAULT_LIMIT = 100


class UnibeScraper(BaseScraper):
    """Scraper for University of Bern job board (via prospective.ch API)."""

    def fetch(self, url: str, config: dict) -> list[Ad]:
        filter_ids = config.get("filter_ids", DEFAULT_CATEGORIES)
        limit = config.get("limit", DEFAULT_LIMIT)
        cookie = config.get("cookie")

        client = get_httpx_client()
        if cookie:
            client.headers["Cookie"] = cookie

        params: dict[str, str] = {
            "lang": "de",
            "offset": "0",
            "limit": str(limit),
        }
        if filter_ids:
            params["f"] = "10:" + ",".join(str(fid) for fid in filter_ids)

        jobs_url = urljoin(url.rstrip("/") + "/", "jobs")
        if params:
            jobs_url = jobs_url + "?" + urlencode(params, doseq=True)

        resp = client.get(jobs_url)
        client.close()

        if resp.status_code != 200:
            raise RuntimeError(
                f"Unibe jobs API returned {resp.status_code}. "
                "May need a session cookie in config."
            )

        payload = resp.json()
        items = self._extract_items(payload)
        return self._make_ads(items, url)

    @classmethod
    def default_config(cls) -> dict:
        return {
            "filter_ids": DEFAULT_CATEGORIES,
            "limit": DEFAULT_LIMIT,
        }

    @staticmethod
    def _extract_items(payload: object) -> list[dict]:
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict):
            for key in ["jobs", "items", "data", "results", "entries"]:
                value = payload.get(key)
                if isinstance(value, list):
                    return [item for item in value if isinstance(item, dict)]
        return []

    @staticmethod
    def _make_ads(items: list[dict], base_url: str) -> list[Ad]:
        ads = []
        for item in items:
            title = item.get("title") or item.get("name") or item.get("position")
            link = item.get("link") or item.get("url") or item.get("detailUrl")
            if not link:
                links = item.get("links")
                if isinstance(links, dict):
                    link = links.get("directlink") or links.get("publiclink")
            if link and not link.startswith("http"):
                link = urljoin(base_url, link)
            if title:
                ads.append(make_ad(str(title), str(link) if link else None))
        return dedup(ads)
