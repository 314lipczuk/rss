"""Pull items from local Zotero instance via its HTTP API.

Requires Zotero running with `extensions.zotero.httpServer.localAPI.enabled = true`.
Endpoint: http://localhost:23119/api
"""

import json
import time
from datetime import datetime
from pathlib import Path

import httpx

import db

ZOTERO_BASE = "http://localhost:23119/api"
DEFAULT_STORAGE = str(Path.home() / "Zotero" / "storage")


def get_user_id():
    uid = db.get_setting("zotero_user_id", "")
    if uid:
        return uid
    try:
        resp = httpx.get(f"{ZOTERO_BASE}/users/0/items", params={"limit": 1}, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        if data:
            uid = str(data[0]["library"]["id"])
            db.set_setting("zotero_user_id", uid)
            return uid
    except Exception as e:
        print(f"Zotero get_user_id error: {e}")
    return None


def _parse_creators(creators):
    parts = []
    for c in creators or []:
        if c.get("name"):
            parts.append(c["name"])
            continue
        ln = (c.get("lastName") or "").strip()
        fn = (c.get("firstName") or "").strip()
        if ln and fn:
            parts.append(f"{ln}, {fn}")
        elif ln or fn:
            parts.append(ln or fn)
    return "; ".join(parts)


def _parse_ts(iso):
    if not iso:
        return 0.0
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def _resolve_pdf_path(item_key, filename):
    storage_dir = db.get_setting("zotero_storage_dir", DEFAULT_STORAGE)
    p = Path(storage_dir) / item_key / filename
    if p.exists():
        return str(p)
    return ""


def _fetch_all(uid, limit=100):
    items = []
    start = 0
    while True:
        resp = httpx.get(
            f"{ZOTERO_BASE}/users/{uid}/items",
            params={"format": "json", "limit": limit, "start": start,
                    "sort": "dateModified", "direction": "desc"},
            timeout=30,
        )
        resp.raise_for_status()
        batch = resp.json()
        if not batch:
            break
        items.extend(batch)
        if len(batch) < limit:
            break
        start += limit
    return items


def sync():
    """Pull items + children from Zotero. Persist parents to zotero_items.

    Returns count of parent items upserted.
    """
    uid = get_user_id()
    if not uid:
        return 0

    try:
        items = _fetch_all(uid)
    except Exception as e:
        print(f"Zotero sync error: {e}")
        return 0

    children_by_parent = {}
    parents = []
    for it in items:
        data = it.get("data", {}) or {}
        parent = data.get("parentItem")
        if parent:
            children_by_parent.setdefault(parent, []).append(data)
        else:
            parents.append(data)

    now = time.time()
    count = 0
    seen_keys = set()
    for data in parents:
        item_type = data.get("itemType", "")
        if item_type in ("note", "attachment"):
            continue
        key = data.get("key")
        if not key:
            continue

        pdf_path = ""
        pdf_url = ""
        linked_urls = []
        for cd in children_by_parent.get(key, []):
            if cd.get("itemType") != "attachment":
                continue
            link_mode = cd.get("linkMode", "")
            ckey = cd.get("key", "")
            content_type = cd.get("contentType", "")
            if link_mode in ("imported_file", "imported_url"):
                filename = cd.get("filename", "")
                if content_type == "application/pdf" or filename.lower().endswith(".pdf"):
                    if filename and not pdf_path:
                        local = _resolve_pdf_path(ckey, filename)
                        if local:
                            pdf_path = local
                    if not pdf_url:
                        pdf_url = f"{ZOTERO_BASE}/users/{uid}/items/{ckey}/file"
            elif link_mode == "linked_file":
                p_attr = cd.get("path", "")
                if p_attr and not pdf_path:
                    pdf_path = p_attr.replace("attachments:", "").strip()
            elif link_mode == "linked_url":
                u = cd.get("url", "")
                if u:
                    linked_urls.append(u)

        row = {
            "key": key,
            "version": data.get("version", 0),
            "title": data.get("title", "") or "(untitled)",
            "creators": _parse_creators(data.get("creators", [])),
            "item_type": item_type,
            "publication": data.get("publicationTitle", "") or data.get("bookTitle", "") or data.get("websiteTitle", ""),
            "date": data.get("date", ""),
            "abstract": data.get("abstractNote", ""),
            "url": data.get("url", ""),
            "doi": data.get("DOI", ""),
            "pdf_path": pdf_path,
            "pdf_url": pdf_url,
            "linked_urls": json.dumps(linked_urls),
            "tags": json.dumps([t.get("tag", "") for t in data.get("tags", []) if t.get("tag")]),
            "collections": json.dumps(data.get("collections", []) or []),
            "date_added": _parse_ts(data.get("dateAdded", "")),
            "date_modified": _parse_ts(data.get("dateModified", "")),
            "fetched_at": now,
        }
        db.upsert_zotero_item(row)
        seen_keys.add(key)
        count += 1

    removed = db.prune_zotero_items(seen_keys)
    if removed:
        print(f"Zotero sync: pruned {removed} stale item(s)")

    db.set_setting("zotero_last_sync", str(now))
    return count


def get_items(sort_by="newest", limit=500):
    rows = db.get_zotero_items(sort_by=sort_by, limit=limit)
    for r in rows:
        try:
            r["linked_urls"] = json.loads(r.get("linked_urls") or "[]")
        except Exception:
            r["linked_urls"] = []
        try:
            r["tags"] = json.loads(r.get("tags") or "[]")
        except Exception:
            r["tags"] = []
    return rows


def is_available():
    try:
        resp = httpx.get(f"{ZOTERO_BASE}/", timeout=2)
        return resp.status_code == 200
    except Exception:
        return False
