"""Zotero library mirror.

The Zotero API is the source of truth; this table is a local cache so the
reader can show and search the library without a network round trip.
"""

from __future__ import annotations

from core.conn import cursor, one, rows
from core.models import ZoteroItem

_FIELDS = (
    "key version title creators item_type publication date abstract url doi "
    "pdf_path pdf_url linked_urls tags collections date_added date_modified fetched_at"
).split()


def upsert(item: dict) -> None:
    columns = ", ".join(_FIELDS)
    placeholders = ", ".join(f":{f}" for f in _FIELDS)
    assignments = ", ".join(f"{f} = excluded.{f}" for f in _FIELDS if f != "key")
    with cursor() as conn:
        conn.execute(
            f"INSERT INTO zotero_items ({columns}) VALUES ({placeholders}) "
            f"ON CONFLICT(key) DO UPDATE SET {assignments}",
            {f: item.get(f) for f in _FIELDS},
        )


def query(sort_by: str = "newest", limit: int = 500) -> list[ZoteroItem]:
    order = "date_added DESC" if sort_by == "newest" else "date_added ASC"
    return ZoteroItem.from_rows(
        rows(f"SELECT * FROM zotero_items ORDER BY {order} LIMIT ?", (limit,))
    )


def by_key(key: str) -> ZoteroItem | None:
    row = one("SELECT * FROM zotero_items WHERE key = ?", (key,))
    return ZoteroItem.from_row(row) if row else None


def prune(keep_keys) -> int:
    """Delete cached items the remote library no longer has."""
    keep = list(keep_keys)
    with cursor() as conn:
        if not keep:
            cur = conn.execute("DELETE FROM zotero_items")
        else:
            cur = conn.execute(
                f"DELETE FROM zotero_items WHERE key NOT IN ({','.join('?' * len(keep))})", keep
            )
        return cur.rowcount
