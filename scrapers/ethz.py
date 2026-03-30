from urllib.parse import urljoin

from bs4 import BeautifulSoup

from scrapers.base import Ad, BaseScraper, dedup, get_httpx_client, make_ad


class EthzScraper(BaseScraper):
    """Scraper for ETH Zurich job board (jobs.ethz.ch)."""

    def fetch(self, url: str, config: dict) -> list[Ad]:
        jobtype_ids = config.get("jobtype_ids", [6, 9, 10, 5])

        client = get_httpx_client()
        base_resp = client.get(url)
        base_resp.raise_for_status()
        csrf = self._extract_csrf(base_resp.text)

        all_ads: list[Ad] = []
        for jobtype_id in jobtype_ids:
            data: dict[str, str] = {}
            if csrf:
                data["_csrf-frontend"] = csrf
            data["JobSearch[jobtype_id]"] = str(jobtype_id)
            resp = client.post(url, data=data)
            resp.raise_for_status()
            all_ads.extend(self._extract_ads(resp.text, url))

        client.close()
        return dedup(all_ads)

    @classmethod
    def default_config(cls) -> dict:
        return {"jobtype_ids": [6, 9, 10, 5]}

    @staticmethod
    def _extract_csrf(html: str) -> str | None:
        soup = BeautifulSoup(html, "html.parser")
        token = soup.find("input", {"name": "_csrf-frontend"})
        if token and token.get("value"):
            return token["value"]
        meta = soup.find("meta", {"name": "csrf-token"})
        if meta and meta.get("content"):
            return meta["content"]
        return None

    @staticmethod
    def _extract_ads(html: str, base_url: str) -> list[Ad]:
        soup = BeautifulSoup(html, "html.parser")
        ads = []
        for link in soup.select("a.job-ad__item__link"):
            name = link.select_one("h3.job-ad__item__title")
            title = name.get_text(strip=True) if name else link.get_text(strip=True)
            href = link.get("href")
            if not title:
                continue
            full_url = urljoin(base_url, href) if href else None
            ads.append(make_ad(title, full_url))
        return ads
