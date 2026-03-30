from urllib.parse import urljoin

from bs4 import BeautifulSoup

from scrapers.base import Ad, BaseScraper, dedup, get_httpx_client, make_ad


class GenericScraper(BaseScraper):
    """Generic scraper using configurable CSS selectors.

    Config keys:
        listing_selector: CSS selector for each job listing container (default: ".job-item")
        title_selector: CSS selector for title within a listing (default: "h3, h2, .title")
        link_selector: CSS selector for link within a listing (default: "a")
        title_attr: attribute to get title from (default: text content)
        link_attr: attribute to get link from (default: "href")
    """

    def fetch(self, url: str, config: dict) -> list[Ad]:
        listing_sel = config.get("listing_selector", ".job-item")
        title_sel = config.get("title_selector", "h3, h2, .title")
        link_sel = config.get("link_selector", "a")
        link_attr = config.get("link_attr", "href")

        client = get_httpx_client()
        resp = client.get(url)
        resp.raise_for_status()
        client.close()

        soup = BeautifulSoup(resp.text, "html.parser")
        ads: list[Ad] = []

        listings = soup.select(listing_sel)
        if listings:
            for item in listings:
                title_el = item.select_one(title_sel)
                if not title_el:
                    continue
                title = title_el.get_text(strip=True)
                if not title:
                    continue

                link_el = item.select_one(link_sel)
                link = None
                if link_el:
                    raw = link_el.get(link_attr)
                    if raw:
                        link = urljoin(url, raw)
                ads.append(make_ad(title, link))
        else:
            # fallback: try to find any links with title-like children
            for a_tag in soup.select("a"):
                title_el = a_tag.select_one(title_sel)
                if title_el:
                    title = title_el.get_text(strip=True)
                    href = a_tag.get("href")
                    if title and href:
                        ads.append(make_ad(title, urljoin(url, href)))

        return dedup(ads)

    @classmethod
    def default_config(cls) -> dict:
        return {
            "listing_selector": ".job-item",
            "title_selector": "h3, h2, .title",
            "link_selector": "a",
            "link_attr": "href",
        }
