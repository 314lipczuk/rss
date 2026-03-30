from urllib.parse import urlencode, urljoin

from scrapers.base import Ad, BaseScraper, dedup, get_httpx_client, make_ad


class UnibeScraper(BaseScraper):
    """Scraper for University of Bern job board (via prospective.ch API)."""

    def fetch(self, url: str, config: dict) -> list[Ad]:
        filter_ids = config.get("filter_ids", [1160349, 1160350, 1160353, 1160351, 1160356])
        limit = config.get("limit", 6)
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
            "filter_ids": [1160349, 1160350, 1160353, 1160351, 1160356],
            "limit": 6,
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
