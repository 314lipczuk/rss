"""Reusable Playwright-based browser scraper.

This module provides two layers:

* :class:`BrowserSession` — a thin, reusable wrapper around a Playwright
  page. It launches a headless Chromium, exposes ergonomic helpers
  (``goto``, ``fill``, ``click``, ``check``, ``select_option``, ``wait``,
  ``query_all``, ``extract_listings`` …) and is meant to be used directly by
  any scraper that needs a real browser (e.g. to drive a JS-heavy career site
  or to click through filters).

* :class:`BrowserScraper` — a :class:`~scrapers.base.BaseScraper` subclass
  driven by a *declarative* config: a list of interaction steps plus CSS
  selectors for listings / titles / links. It needs no subclassing — you
  configure it via ``config_json`` in the feed.

Playwright is an optional dependency. Install it with::

    uv sync --extra browser
    uv run playwright install chromium

If Playwright is not installed, :class:`BrowserScraper` and
:class:`BrowserSession` raise a clear ``RuntimeError`` on first use so the
rest of the app keeps working.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Iterable, Optional
from urllib.parse import urljoin

from scrapers.base import Ad, BaseScraper, dedup, get_httpx_client, make_ad


# --------------------------------------------------------------------------- --
# Optional Playwright import
# --------------------------------------------------------------------------- --

try:  # pragma: no cover - import guard
    from playwright.sync_api import (
        Browser,
        BrowserContext,
        Error as PlaywrightError,
        Page,
        TimeoutError as PlaywrightTimeoutError,
        sync_playwright,
    )

    _HAS_PLAYWRIGHT = True
except ImportError:  # pragma: no cover
    sync_playwright = None  # type: ignore[assignment]
    Browser = BrowserContext = Page = PlaywrightError = PlaywrightTimeoutError = None  # type: ignore[assignment]
    _HAS_PLAYWRIGHT = False


def _require_playwright() -> None:
    if not _HAS_PLAYWRIGHT:
        raise RuntimeError(
            "Playwright is not installed. Install it with:\n"
            "    uv sync --extra browser\n"
            "    uv run playwright install chromium"
        )


# --------------------------------------------------------------------------- --
# Extracted listing
# --------------------------------------------------------------------------- --


@dataclass
class RawListing:
    title: str
    link: Optional[str]
    description: str = ""


# --------------------------------------------------------------------------- --
# BrowserSession — reusable, scriptable browser
# --------------------------------------------------------------------------- --


class BrowserSession:
    """A short-lived Playwright session.

    Use as a context manager::

        with BrowserSession() as s:
            s.goto(url).wait_selector(".job-item")
            for el in s.query_all(".job-item"):
                ...

    Args:
        headless: run without a visible window (default ``True``).
        user_agent: override the UA string.
        extra_headers: dict of extra HTTP headers applied to every request.
        viewport: ``{"width": 1280, "height": 800}`` etc.
        locale: browser locale, e.g. ``"en-US"``.
        slow_mo: ms to pause between Playwright calls (debug aid).
        default_timeout: default navigation/wait timeout in ms.
    """

    def __init__(
        self,
        *,
        headless: bool = True,
        user_agent: Optional[str] = None,
        extra_headers: Optional[dict[str, str]] = None,
        viewport: Optional[dict[str, int]] = None,
        locale: Optional[str] = None,
        slow_mo: int = 0,
        default_timeout: int = 30_000,
    ) -> None:
        _require_playwright()
        self._headless = headless
        self._user_agent = user_agent
        self._extra_headers = extra_headers or {}
        self._viewport = viewport
        self._locale = locale
        self._slow_mo = slow_mo
        self._default_timeout = default_timeout

        self._pw = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None

    # -- lifecycle ---------------------------------------------------------- --

    def __enter__(self) -> "BrowserSession":
        self._pw = sync_playwright().start()
        launcher = self._pw.chromium
        self._browser = launcher.launch(
            headless=self._headless, slow_mo=self._slow_mo
        )
        ctx_kwargs: dict[str, Any] = {}
        if self._user_agent:
            ctx_kwargs["user_agent"] = self._user_agent
        if self._viewport:
            ctx_kwargs["viewport"] = self._viewport
        if self._locale:
            ctx_kwargs["locale"] = self._locale
        if self._extra_headers:
            ctx_kwargs["extra_http_headers"] = self._extra_headers
        self._context = self._browser.new_context(**ctx_kwargs)
        self._page = self._context.new_page()
        self._page.set_default_timeout(self._default_timeout)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if self._context is not None:
                self._context.close()
        finally:
            try:
                if self._browser is not None:
                    self._browser.close()
            finally:
                if self._pw is not None:
                    self._pw.stop()

    @property
    def page(self) -> Page:
        if self._page is None:
            raise RuntimeError("BrowserSession used outside of `with` block")
        return self._page

    # -- navigation --------------------------------------------------------- --

    def goto(
        self,
        url: str,
        *,
        wait_until: str = "domcontentloaded",
        timeout: Optional[int] = None,
    ) -> "BrowserSession":
        kwargs: dict[str, Any] = {"wait_until": wait_until}
        if timeout is not None:
            kwargs["timeout"] = timeout
        self.page.goto(url, **kwargs)
        return self

    # -- interactions ------------------------------------------------------- --

    def wait_selector(
        self, selector: str, *, timeout: Optional[int] = None, state: str = "visible"
    ) -> "BrowserSession":
        kwargs: dict[str, Any] = {"state": state}
        if timeout is not None:
            kwargs["timeout"] = timeout
        self.page.wait_for_selector(selector, **kwargs)
        return self

    def wait_ms(self, ms: int) -> "BrowserSession":
        time.sleep(ms / 1000.0)
        return self

    def wait_idle(self, *, timeout: int = 30_000) -> "BrowserSession":
        """Wait for network idle (useful after AJAX-triggering clicks)."""
        try:
            self.page.wait_for_load_state("networkidle", timeout=timeout)
        except PlaywrightTimeoutError:
            pass
        return self

    def wait_for_url(self, substring: str, *, timeout: int = 30_000) -> "BrowserSession":
        try:
            self.page.wait_for_url(f"**{substring}**", timeout=timeout)
        except PlaywrightTimeoutError:
            pass
        return self

    def fill(self, selector: str, value: str) -> "BrowserSession":
        self.page.fill(selector, value)
        return self

    def click(self, selector: str) -> "BrowserSession":
        self.page.click(selector)
        return self

    def click_text(self, text: str, *, exact: bool = False) -> "BrowserSession":
        self.page.click(f"text={text}" if not exact else f"text={text!r}")
        return self

    def check(self, selector: str) -> "BrowserSession":
        """Ensure a checkbox is checked (idempotent)."""
        if not self.page.is_checked(selector):
            self.page.check(selector)
        return self

    def uncheck(self, selector: str) -> "BrowserSession":
        if self.page.is_checked(selector):
            self.page.uncheck(selector)
        return self

    def select_option(
        self, selector: str, value: Optional[str] = None, *, label: Optional[str] = None
    ) -> "BrowserSession":
        kwargs: dict[str, str] = {}
        if value is not None:
            kwargs["value"] = value
        if label is not None:
            kwargs["label"] = label
        self.page.select_option(selector, **kwargs)
        return self

    def press(self, selector: str, key: str) -> "BrowserSession":
        self.page.press(selector, key)
        return self

    def scroll_into_view(self, selector: str) -> "BrowserSession":
        self.page.eval_on_selector(
            selector, "el => el.scrollIntoView({block:'center'})"
        )
        return self

    def is_visible(self, selector: str) -> bool:
        try:
            return self.page.is_visible(selector)
        except PlaywrightError:
            return False

    def text_of(self, selector: str) -> str:
        el = self.page.query_selector(selector)
        return el.inner_text() if el else ""

    def query_all(self, selector: str) -> list:
        return self.page.query_selector_all(selector)

    # -- extraction --------------------------------------------------------- --

    def extract_listings(
        self,
        *,
        listing_selector: str,
        title_selector: str = "h3, h2, .title",
        link_selector: str = "a",
        link_attr: str = "href",
        description_selector: Optional[str] = None,
        base_url: Optional[str] = None,
    ) -> list[RawListing]:
        """Scrape listings from the current page.

        Args:
            listing_selector: CSS selector matching each job row/container.
            title_selector: selector (relative to the listing) for the title.
            link_selector: selector for the anchor; ``a`` by default.
            link_attr: attribute holding the URL (``href``).
            description_selector: optional extra text used for keyword
                filtering only (not stored on :class:`Ad`).
            base_url: base for resolving relative links (defaults to page URL).
        """
        page_url = base_url or self.page.url
        out: list[RawListing] = []
        for item in self.page.query_selector_all(listing_selector):
            # title: from title_selector, else the listing element's own text
            title = ""
            if title_selector:
                title_el = item.query_selector(title_selector)
                if title_el:
                    title = (title_el.inner_text() or "").strip()
            if not title:
                try:
                    title = (item.inner_text() or "").strip()
                except PlaywrightError:
                    title = ""
            if not title:
                continue

            link: Optional[str] = None
            if link_selector:
                link_el = item.query_selector(link_selector)
            else:
                # if the listing element itself is an anchor, use it
                link_el = item if item.evaluate("el => el.tagName === 'A'") else item.query_selector("a")
            if link_el:
                raw = link_el.get_attribute(link_attr)
                if raw:
                    link = urljoin(page_url, raw)

            desc = ""
            if description_selector:
                desc_el = item.query_selector(description_selector)
                if desc_el:
                    desc = (desc_el.inner_text() or "").strip()

            out.append(RawListing(title=title, link=link, description=desc))
        return out


# --------------------------------------------------------------------------- --
# BrowserScraper — declarative, no subclassing needed
# --------------------------------------------------------------------------- --


class BrowserScraper(BaseScraper):
    """Generic Playwright scraper driven by a config dict.

    Config keys (all optional unless marked):

        headless: bool               (default True)
        wait_until: str              (default "domcontentloaded")
        default_timeout: int ms      (default 30000)
        user_agent: str | None
        viewport: dict | None
        locale: str | None

        interactions: list[step]     steps run before scraping (see below)
        wait_selector: str           selector to wait for once interactions done
        wait_idle: bool              wait for network idle before scraping

        listing_selector: str       (default ".job-item")
        title_selector: str          (default "h3, h2, .title")
        link_selector: str          (default "a")
        link_attr: str               (default "href")
        description_selector: str | None  (optional, for keyword filtering)

        require_keywords: list[str] keep only listings whose title/description
                                     matches at least one keyword (substring,
                                     case-insensitive). Empty = keep all.
        require_all_keywords: bool   if True, ALL keywords must match
                                     (AND); else ANY (OR, default).

        next_button_selector: str | None  CSS for "next page" button
        max_pages: int              (default 1) cap on pagination

    Interaction step — a dict with a ``do`` key:

        {do: "goto", url: "..."}                 (default: feed url)
        {do: "wait", selector: "..."}            wait for selector (visible)
        {do: "wait", ms: 2000}                    sleep
        {do: "wait_idle"}                         wait for network idle
        {do: "fill", selector, value}
        {do: "click", selector}
        {do: "click_text", text, exact?: false}
        {do: "check", selector}
        {do: "uncheck", selector}
        {do: "select", selector, value?|label?}
        {do: "press", selector, key}
        {do: "scroll", selector}
        {do: "click_and_wait", selector, wait_selector}  click then wait
        {do: "click_and_idle", selector}          click then wait for idle
    """

    def fetch(self, url: str, config: dict) -> list[Ad]:
        cfg = config or {}
        session_kwargs = {
            "headless": cfg.get("headless", True),
            "user_agent": cfg.get("user_agent"),
            "extra_headers": cfg.get("extra_headers"),
            "viewport": cfg.get("viewport"),
            "locale": cfg.get("locale"),
            "default_timeout": int(cfg.get("default_timeout", 30_000)),
            "slow_mo": int(cfg.get("slow_mo", 0)),
        }
        # drop None values
        session_kwargs = {k: v for k, v in session_kwargs.items() if v is not None}

        wait_until = cfg.get("wait_until", "domcontentloaded")
        interactions = cfg.get("interactions") or []
        wait_selector = cfg.get("wait_selector")
        wait_idle = cfg.get("wait_idle", False)
        next_sel = cfg.get("next_button_selector")
        max_pages = max(1, int(cfg.get("max_pages", 1) or 1))

        require_kw = [str(k).strip() for k in (cfg.get("require_keywords") or []) if str(k).strip()]
        require_all = bool(cfg.get("require_all_keywords", False))

        extract_kwargs = {
            "listing_selector": cfg.get("listing_selector", ".job-item"),
            "title_selector": cfg.get("title_selector", "h3, h2, .title"),
            "link_selector": cfg.get("link_selector", "a"),
            "link_attr": cfg.get("link_attr", "href"),
            "description_selector": cfg.get("description_selector"),
        }

        raw: list[RawListing] = []
        with BrowserSession(**session_kwargs) as s:
            s.goto(url, wait_until=wait_until)
            _run_interactions(s, interactions)
            if wait_selector:
                s.wait_selector(wait_selector)
            if wait_idle:
                s.wait_idle()

            for _ in range(max_pages):
                raw.extend(s.extract_listings(base_url=url, **extract_kwargs))
                if not next_sel or max_pages <= 1:
                    break
                if not s.is_visible(next_sel):
                    break
                try:
                    s.click(next_sel)
                except PlaywrightError:
                    break
                # after navigation / AJAX reload, wait for results again
                if wait_selector:
                    try:
                        s.wait_selector(wait_selector)
                    except PlaywrightTimeoutError:
                        break
                if wait_idle:
                    s.wait_idle()

        ads = [_to_ad(r, require_kw, require_all) for r in raw]
        ads = [a for a in ads if a is not None]
        return dedup(ads)

    @classmethod
    def default_config(cls) -> dict:
        return {
            "headless": True,
            "wait_until": "domcontentloaded",
            "default_timeout": 30000,
            "interactions": [],
            "wait_selector": ".job-item",
            "wait_idle": False,
            "listing_selector": ".job-item",
            "title_selector": "h3, h2, .title",
            "link_selector": "a",
            "link_attr": "href",
            "description_selector": None,
            "require_keywords": [],
            "require_all_keywords": False,
            "next_button_selector": None,
            "max_pages": 1,
        }


# --------------------------------------------------------------------------- --
# interaction runner + helpers
# --------------------------------------------------------------------------- --

# Methods on BrowserSession that a step's ``do`` maps to (1:1, same args name).
_SIMPLE_DO_MAP = {
    "fill": "fill",
    "click": "click",
    "check": "check",
    "uncheck": "uncheck",
    "press": "press",
    "scroll": "scroll_into_view",
}


def _run_interactions(session: BrowserSession, steps: Iterable[dict]) -> None:
    for step in steps or []:
        if not isinstance(step, dict):
            continue
        do = step.get("do")
        if not do:
            continue
        _run_step(session, do, step)


def _run_step(session: BrowserSession, do: str, step: dict) -> None:
    if do == "goto":
        session.goto(step["url"], wait_until=step.get("wait_until", "domcontentloaded"))
        return
    if do == "wait":
        if "selector" in step:
            session.wait_selector(step["selector"], timeout=step.get("timeout"))
        elif "ms" in step:
            session.wait_ms(int(step["ms"]))
        else:
            session.wait_idle()
        return
    if do == "wait_idle":
        session.wait_idle(timeout=int(step.get("timeout", 30_000)))
        return
    if do == "click_text":
        session.click_text(step["text"], exact=bool(step.get("exact", False)))
        return
    if do == "select":
        session.select_option(
            step["selector"], value=step.get("value"), label=step.get("label")
        )
        return
    if do == "click_and_wait":
        session.click(step["selector"])
        session.wait_selector(step["wait_selector"], timeout=step.get("timeout"))
        return
    if do == "click_and_idle":
        session.click(step["selector"])
        session.wait_idle(timeout=int(step.get("timeout", 30_000)))
        return
    if do in _SIMPLE_DO_MAP:
        method = getattr(session, _SIMPLE_DO_MAP[do])
        method(step["selector"], **{k: v for k, v in step.items() if k not in ("do", "selector")})
        return
    raise ValueError(f"Unknown interaction step 'do': {do!r}")


def _to_ad(raw: RawListing, require_kw: list[str], require_all: bool) -> Optional[Ad]:
    if require_kw and not _matches_keywords(raw, require_kw, require_all):
        return None
    return make_ad(raw.title, raw.link)


def _matches_keywords(raw: RawListing, keywords: list[str], require_all: bool) -> bool:
    haystack = f"{raw.title} {raw.description}".lower()
    results = [kw.lower() in haystack for kw in keywords]
    return all(results) if require_all else any(results)
