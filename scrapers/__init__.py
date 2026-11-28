from scrapers.base import Ad, BaseScraper
from scrapers.ethz import EthzScraper
from scrapers.generic import GenericScraper
from scrapers.browser import BrowserScraper, BrowserSession, RawListing
from scrapers.unibas import UnibasScraper
from scrapers.unibe import UnibeScraper
from scrapers.unil import UnilScraper

SCRAPER_REGISTRY: dict[str, type[BaseScraper]] = {
    "ethz": EthzScraper,
    "unibas": UnibasScraper,
    "unibe": UnibeScraper,
    "unil": UnilScraper,
    "browser": BrowserScraper,
    "generic": GenericScraper,
}


def get_scraper(scraper_type: str) -> BaseScraper:
    cls = SCRAPER_REGISTRY.get(scraper_type)
    if cls is None:
        raise ValueError(f"Unknown scraper type: {scraper_type!r}. Available: {list(SCRAPER_REGISTRY)}")
    return cls()


def get_default_config(scraper_type: str) -> dict:
    cls = SCRAPER_REGISTRY.get(scraper_type)
    if cls is None:
        return {}
    return cls.default_config()
