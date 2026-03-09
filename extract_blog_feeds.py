import asyncio
import re
from dataclasses import dataclass
from html import unescape
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx


INPUT_PATH = Path("/tmp/all_bookmarks.txt")
OUTPUT_PATH = Path("/Users/polya/workshop/rss/blog_bookmarks_with_rss.txt")


BLACKLIST_DOMAINS = {
    "google.com",
    "youtube.com",
    "reddit.com",
    "github.com",
    "openai.com",
    "lmarena.ai",
    "atlas.org",
    "perplexity.ai",
    "deepseek.com",
    "notebooklm.google.com",
    "aistudio.google.com",
    "openrouter.ai",
    "wikipedia.org",
    "mozilla.org",
    "support.mozilla.org",
    "opensuse.org",
    "ubuntu.com",
    "debian.org",
    "unibe.ch",
    "unifr.ch",
    "ethz.ch",
    "digitalocean.com",
    "stanford.edu",
    "nature.com",
    "mdn",
}


NEGATIVE_HINTS = [
    "docs",
    "documentation",
    "wiki",
    "course",
    "tutorial",
    "guide",
    "manual",
    "book",
    "library",
    "forum",
    "search",
    "news",
    "jobs",
    "calendar",
    "dashboard",
    "login",
    "download",
    "leaderboard",
]


POSITIVE_HINTS = [
    "blog",
    "posts",
    "post",
    "notes",
    "essays",
    "essay",
    "substack",
    "wordpress",
    "medium.com",
    "writing",
    "changelog",
    "archive",
]


COMMON_FEED_PATHS = [
    "feed",
    "rss",
    "atom.xml",
    "feed.xml",
    "rss.xml",
    "index.xml",
    "blog/feed",
    "posts/index.xml",
]


@dataclass(frozen=True)
class Bookmark:
    name: str
    url: str


def load_bookmarks(path: Path) -> list[Bookmark]:
    rows: list[Bookmark] = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if "|" not in line:
            continue
        url, name = line.split("|", 1)
        url = url.strip()
        name = unescape(name.strip())
        if not url.startswith("http"):
            continue
        if ".local" in url:
            continue
        rows.append(Bookmark(name=name, url=url))
    return rows


def is_blacklisted(host: str) -> bool:
    host = host.lower()
    return any(host == d or host.endswith(f".{d}") for d in BLACKLIST_DOMAINS)


def blog_score(b: Bookmark) -> int:
    parsed = urlparse(b.url)
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").lower()
    text = f"{b.name} {b.url}".lower()
    score = 0

    if is_blacklisted(host):
        return -100

    if "github.io" in host or "substack.com" in host or "wordpress.com" in host:
        score += 3
    if "medium.com" in host or host.startswith("blog."):
        score += 2
    if re.search(r"/20\d\d/\d\d/", path):
        score += 2
    if "/blog" in path or "/posts" in path or "/post/" in path:
        score += 2
    if any(h in text for h in POSITIVE_HINTS):
        score += 2
    if " | " in b.name and "blog" in b.name.lower():
        score += 1

    if any(n in text for n in NEGATIVE_HINTS):
        score -= 2
    if host.endswith(".gov") or host.endswith(".edu"):
        score -= 2
    if any(x in host for x in ["youtube", "reddit", "stackoverflow", "news", "forum"]):
        score -= 3

    return score


def pick_candidates(bookmarks: list[Bookmark]) -> list[Bookmark]:
    dedup: dict[str, Bookmark] = {}
    for b in bookmarks:
        if blog_score(b) >= 2:
            dedup.setdefault(b.url, b)
    return sorted(dedup.values(), key=lambda x: x.url.lower())


def extract_feed_links(base_url: str, html: str) -> list[str]:
    links: list[str] = []
    for m in re.finditer(r"<link[^>]+>", html, flags=re.IGNORECASE):
        tag = m.group(0)
        if "alternate" not in tag.lower():
            continue
        if (
            "application/rss+xml" not in tag.lower()
            and "application/atom+xml" not in tag.lower()
        ):
            continue
        href = re.search(r'href=["\']([^"\']+)["\']', tag, flags=re.IGNORECASE)
        if not href:
            continue
        links.append(urljoin(base_url, unescape(href.group(1))))
    return links


def looks_like_feed(text: str) -> bool:
    t = text.lower()
    return "<rss" in t or "<feed" in t or "http://www.w3.org/2005/atom" in t


async def fetch_text(client: httpx.AsyncClient, url: str) -> str | None:
    try:
        r = await client.get(url, follow_redirects=True)
        if r.status_code >= 400:
            return None
        return r.text[:300000]
    except Exception:
        return None


async def find_rss_for_url(client: httpx.AsyncClient, url: str) -> str:
    parsed = urlparse(url)
    root = f"{parsed.scheme}://{parsed.netloc}/"
    page_candidates = [url, root]

    for page in page_candidates:
        text = await fetch_text(client, page)
        if not text:
            continue
        if looks_like_feed(text):
            return page
        feed_links = extract_feed_links(page, text)
        if feed_links:
            return feed_links[0]

    for p in COMMON_FEED_PATHS:
        candidate = urljoin(root, p)
        text = await fetch_text(client, candidate)
        if not text:
            continue
        if looks_like_feed(text):
            return candidate

    return "not found"


async def process(candidates: list[Bookmark]) -> list[tuple[str, str, str]]:
    limits = httpx.Limits(max_keepalive_connections=20, max_connections=40)
    timeout = httpx.Timeout(10.0, connect=6.0)
    semaphore = asyncio.Semaphore(20)
    async with httpx.AsyncClient(
        timeout=timeout,
        limits=limits,
        headers={"User-Agent": "Mozilla/5.0 RSS bookmark scanner"},
    ) as client:

        async def one(b: Bookmark) -> tuple[str, str, str]:
            async with semaphore:
                rss = await find_rss_for_url(client, b.url)
                return b.name, b.url, rss

        tasks = [one(b) for b in candidates]
        return list(await asyncio.gather(*tasks))


def main() -> None:
    bookmarks = load_bookmarks(INPUT_PATH)
    candidates = pick_candidates(bookmarks)
    rows = asyncio.run(process(candidates))
    rows.sort(key=lambda r: r[0].lower())

    lines = ["Name | URL | RSS URL"]
    for name, url, rss in rows:
        lines.append(f"{name} | {url} | {rss}")

    OUTPUT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {len(rows)} entries to {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
