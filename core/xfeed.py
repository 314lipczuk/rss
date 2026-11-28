"""X posts for the main page's X panel (experimental).

Unlike other feeds, this does not read the ``articles`` table, which keeps only
titles and links. It asks the local RSSHub for each feed in the X group as JSON
Feed, with ``includeReplyContext`` so replies arrive with the posts they answer,
and shapes the result into threads:

* a reply to someone else carries its parents as ``context``;
* a reply to the account's own post that is also in the batch is folded under
  that post as a continuation, so self-threads read top to bottom.

RSSHub caches each route (``CACHE_EXPIRE`` in its .env), and we keep the shaped
result for a couple of minutes, so reloading the page is cheap.

The HTML RSSHub hands back is X content, so it is never rendered as-is: it is
reduced to text, image URLs and links, and re-escaped on the way out.
"""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime

import httpx
from bs4 import BeautifulSoup
from markupsafe import Markup, escape

from core import articles, feeds

GROUP_NAME = "X"
CACHE_TTL = 120  # seconds
TIMEOUT = 90  # a cold RSSHub route can take a while

_STATUS_RE = re.compile(r"x\.com/([^/]+)/status/(\d+)")
_URL_RE = re.compile(r"https?://[^\s<]+")
_TOKEN_RE = re.compile(r"(https?://[^\s<]+|@\w{1,15})")
_cache: dict[str, tuple[float, list]] = {}


@dataclass
class Post:
    id: str
    url: str
    handle: str
    name: str
    avatar: str = ""
    ts: float = 0.0
    text: str = ""
    replying_to: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    quote: dict | None = None
    context: list[dict] = field(default_factory=list)  # parents, oldest first
    reply_to_url: str = ""
    reply_to_handle: str = ""
    children: list["Post"] = field(default_factory=list)  # own continuations

    @property
    def is_reply(self) -> bool:
        return bool(self.reply_to_url)

    @property
    def is_self_thread(self) -> bool:
        return bool(self.children)

    @property
    def latest_ts(self) -> float:
        return max([self.ts] + [c.latest_ts for c in self.children])


# --- parsing --------------------------------------------------------------

def _text_of(node) -> str:
    for br in node.find_all("br"):
        br.replace_with("\n")
    return node.get_text().strip()


def _status(url: str) -> tuple[str, str]:
    m = _STATUS_RE.search(url or "")
    return (m.group(1), m.group(2)) if m else ("", "")


def _split_mentions(text: str) -> tuple[list[str], str]:
    """'Re @a @b hello' -> (['a', 'b'], 'hello')."""
    text = re.sub(r"^Re\s+", "", text)
    mentions = []
    while True:
        m = re.match(r"@(\w{1,15})\s*", text)
        if not m:
            break
        mentions.append(m.group(1))
        text = text[m.end():]
    return mentions, text


def _parse_item(item: dict) -> Post | None:
    url = item.get("url") or ""
    handle, sid = _status(url)
    if not sid:
        return None
    author = (item.get("authors") or [{}])[0]
    soup = BeautifulSoup(item.get("content_html") or "", "html.parser")

    context = []
    ctx = soup.find("div", class_="rsshub-reply-context")
    if ctx:
        for bq in ctx.find_all("blockquote"):
            a = bq.find("a")
            href = a.get("href", "") if a else ""
            p = bq.find("p")
            ctx_mentions, ctx_text = _split_mentions(_text_of(p) if p else "")
            context.append({
                "name": a.get_text().strip() if a else "",
                "handle": _status(href)[0],
                "id": _status(href)[1],
                "url": href,
                "replying_to": ctx_mentions,
                "text": ctx_text,
            })
        ctx.decompose()

    quote = None
    q = soup.find("div", class_="rsshub-quote")
    if q:
        qlink = next((a["href"] for a in q.find_all("a", href=True) if "/status/" in a["href"]), "")
        qimgs = [i["src"] for i in q.find_all("img", src=True)]
        for small in q.find_all("small"):
            small.decompose()
        for img in q.find_all("img"):
            img.decompose()
        qtext = _text_of(q)
        name, _, rest = qtext.partition(":")
        quote = {"name": name.strip(), "handle": _status(qlink)[0], "url": qlink,
                 "text": rest.strip(), "images": qimgs[:1]}
        q.decompose()
    for hr in soup.find_all("hr"):
        hr.decompose()

    images = [i["src"] for i in soup.find_all("img", src=True)
              if "pbs.twimg.com" in i["src"] and "profile_images" not in i["src"]]
    for i in soup.find_all(["img", "video"]):
        i.decompose()

    mentions, text = _split_mentions(_text_of(soup))

    reply_to = next((l["url"] for l in (item.get("_extra") or {}).get("links", [])
                     if l.get("type") == "reply"), "")
    if not reply_to and context:
        reply_to = context[-1]["url"]

    published = item.get("date_published") or ""
    try:
        ts = datetime.fromisoformat(published.replace("Z", "+00:00")).timestamp()
    except ValueError:
        ts = 0.0

    return Post(
        id=sid, url=url, handle=handle,
        name=author.get("name") or handle, avatar=author.get("avatar") or "",
        ts=ts, text=text, replying_to=mentions, images=images, quote=quote,
        context=context, reply_to_url=reply_to, reply_to_handle=_status(reply_to)[0],
    )


# --- fetching -------------------------------------------------------------

def _json_url(feed_url: str) -> str:
    base = feed_url.split("?")[0]
    if "includeReplyContext" not in base:
        base += "&includeReplyContext=true" if "=" in base.rsplit("/", 1)[-1] else "/includeReplyContext=true"
    return base + "?format=json"


def _fetch(feed_url: str) -> tuple[list[Post], str | None]:
    try:
        resp = httpx.get(_json_url(feed_url), timeout=TIMEOUT)
        resp.raise_for_status()
        items = resp.json().get("items", [])
    except Exception as e:  # one dead account must not blank the panel
        return [], f"{feed_url}: {e.__class__.__name__}"
    return [p for p in map(_parse_item, items) if p], None


def _thread(posts: list[Post]) -> list[Post]:
    """Fold each account's replies to itself under the post they continue."""
    by_id = {p.id: p for p in posts}
    top = []
    for p in sorted(posts, key=lambda p: p.ts):
        parent_id = _status(p.reply_to_url)[1]
        parent = by_id.get(parent_id)
        if parent and parent.handle.lower() == p.handle.lower():
            parent.children.append(p)
            p.context = []  # the parent is right above it
        else:
            top.append(p)
    # A post already shown as context under a later reply in the same
    # conversation need not also stand alone, provided its continuations are
    # in that context too.
    shown_as_context = {c["id"] for p in top for c in p.context}
    top = [p for p in top
           if not ({p.id} | {c.id for c in p.children}) <= shown_as_context]
    return sorted(top, key=lambda p: p.latest_ts, reverse=True)


def load(force: bool = False) -> tuple[list[Post], list[str], list[str]]:
    """(threads newest first, account handles, errors)."""
    group = feeds.group_by_name(GROUP_NAME)
    urls = [f.url for f in feeds.all_feeds() if group and f.group_id == group.id]
    key = "|".join(sorted(urls))
    hit = _cache.get(key)
    if hit and not force and time.time() - hit[0] < CACHE_TTL:
        return hit[1]

    posts, errors = [], []
    if urls:
        with ThreadPoolExecutor(max_workers=min(8, len(urls))) as pool:
            for got, err in pool.map(_fetch, urls):
                posts.extend(got)
                if err:
                    errors.append(err)
    seen, unique = set(), []
    for p in posts:
        if p.id not in seen:
            seen.add(p.id)
            unique.append(p)
    handles = sorted({p.handle for p in unique}, key=str.lower)
    result = (_thread(unique), handles, errors)
    if not errors:
        _cache[key] = (time.time(), result)
    return result


# --- save / dismiss ------------------------------------------------------
# X posts live in ``articles`` like any feed item (the hourly fetch stores
# them), so saving and dismissing reuse its flags. A post the fetch has not
# stored yet gets its row on first click, filed under its account's feed.

def feed_id_for(handle: str) -> int:
    needle = f"/twitter/user/{handle.lower()}/"
    for f in feeds.all_feeds():
        if needle in (f.url.lower() + "/"):
            return f.id
    return feeds.ensure_manual_feed()


def ensure_article(link: str, handle: str, text: str, ts: float) -> None:
    title = f"@{handle}: {' '.join(text.split())[:200]}" if text else link
    articles.ensure(feed_id_for(handle), link, title, ts)


def all_links(post: Post) -> list[str]:
    return [post.url] + [l for c in post.children for l in all_links(c)]


def with_flags(threads: list[Post]) -> tuple[list[Post], dict[str, dict]]:
    """Drop dismissed threads; return the rest with each link's flags."""
    flags = articles.flags([l for p in threads for l in all_links(p)])
    kept = [p for p in threads if not flags.get(p.url, {}).get("dismissed")]
    return kept, flags


# --- template helpers -----------------------------------------------------

def linkify(text: str) -> Markup:
    """Escape, then turn URLs and @handles into links."""
    out = []
    for part in _TOKEN_RE.split(text or ""):
        if not part:
            continue
        if _URL_RE.fullmatch(part):
            shown = re.sub(r"^https?://(www\.)?", "", part)
            shown = shown if len(shown) <= 40 else shown[:38] + "…"
            out.append(Markup('<a href="{0}" target="_blank" rel="noopener">{1}</a>').format(part, shown))
        elif part.startswith("@") and len(part) > 1:
            out.append(Markup('<a href="https://x.com/{0}" target="_blank" rel="noopener">{1}</a>')
                       .format(part[1:], part))
        else:
            out.append(escape(part))
    return Markup("").join(out)


def ago(ts: float) -> str:
    if not ts:
        return ""
    d = time.time() - ts
    if d < 60:
        return "now"
    if d < 3600:
        return f"{int(d // 60)}m"
    if d < 86400:
        return f"{int(d // 3600)}h"
    if d < 7 * 86400:
        return f"{int(d // 86400)}d"
    return datetime.fromtimestamp(ts).strftime("%b %-d")
