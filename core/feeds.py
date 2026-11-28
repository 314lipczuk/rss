"""Feeds and the group tree they hang off.

Only RSS/Atom feeds live here now. Job boards moved to :mod:`core.jobs`.
"""

from __future__ import annotations

import time

from core.conn import cursor, one, rows
from core.models import Feed, Group, GroupNode

REFRESH_INTERVAL = 3600  # seconds; how stale a feed may get before a refetch
MANUAL_FEED_URL = "__manual__"  # container for links saved by hand


# --- groups ---------------------------------------------------------------

def create_group(name: str, parent_id: int | None = None, color_text: str = "#1a1a1a",
                 color_bg: str = "#dddddd", sort_order: int = 0) -> int:
    with cursor() as conn:
        return conn.execute(
            "INSERT INTO groups (name, parent_id, color_text, color_bg, sort_order) "
            "VALUES (?, ?, ?, ?, ?)",
            (name, parent_id, color_text, color_bg, sort_order),
        ).lastrowid


def ensure_group(name: str, parent_id: int | None = None) -> int:
    if parent_id:
        row = one("SELECT id FROM groups WHERE name = ? AND parent_id = ?", (name, parent_id))
    else:
        row = one("SELECT id FROM groups WHERE name = ? AND parent_id IS NULL", (name,))
    return row["id"] if row else create_group(name, parent_id=parent_id)


def get_group(group_id: int) -> Group | None:
    row = one("SELECT * FROM groups WHERE id = ?", (group_id,))
    return Group.from_row(row) if row else None


def all_groups() -> list[Group]:
    return Group.from_rows(rows("SELECT * FROM groups ORDER BY sort_order, name"))


def group_by_name(name: str) -> Group | None:
    row = one("SELECT * FROM groups WHERE name = ?", (name,))
    return Group.from_row(row) if row else None


def update_group(group_id: int, *, name=None, parent_id=None, color_text=None,
                 color_bg=None, sort_order=None, clear_parent=False) -> None:
    updates = {
        "name": name,
        "color_text": color_text,
        "color_bg": color_bg,
        "sort_order": sort_order,
    }
    sets = [f"{k} = ?" for k, v in updates.items() if v is not None]
    params = [v for v in updates.values() if v is not None]
    if clear_parent:
        sets.append("parent_id = NULL")
    elif parent_id is not None:
        sets.append("parent_id = ?")
        params.append(parent_id)
    if not sets:
        return
    params.append(group_id)
    with cursor() as conn:
        conn.execute(f"UPDATE groups SET {', '.join(sets)} WHERE id = ?", params)


def delete_group(group_id: int) -> None:
    with cursor() as conn:
        conn.execute("UPDATE feeds SET group_id = NULL WHERE group_id = ?", (group_id,))
        conn.execute("UPDATE groups SET parent_id = NULL WHERE parent_id = ?", (group_id,))
        conn.execute("DELETE FROM groups WHERE id = ?", (group_id,))


def descendant_group_ids(group_id: int) -> list[int]:
    """The group plus every group nested under it, breadth first."""
    children: dict[int | None, list[int]] = {}
    for g in all_groups():
        children.setdefault(g.parent_id, []).append(g.id)
    out, stack = [], [group_id]
    while stack:
        gid = stack.pop()
        out.append(gid)
        stack.extend(children.get(gid, []))
    return out


def group_tree() -> tuple[list[GroupNode], list[Feed]]:
    """Nested groups with their feeds, plus feeds that belong to no group."""
    groups = all_groups()
    by_group: dict[int | None, list[Feed]] = {}
    for f in all_feeds():
        by_group.setdefault(f.group_id, []).append(f)

    nodes = {g.id: GroupNode(group=g, feeds=by_group.get(g.id, [])) for g in groups}
    roots: list[GroupNode] = []
    for g in groups:
        parent = nodes.get(g.parent_id)
        (parent.children if parent else roots).append(nodes[g.id])
    return roots, by_group.get(None, [])


# --- feeds ----------------------------------------------------------------

def ensure_feed(url: str, priority: int = 5, group_id: int | None = None) -> int:
    row = one("SELECT id FROM feeds WHERE url = ?", (url,))
    if row:
        return row["id"]
    with cursor() as conn:
        return conn.execute(
            "INSERT INTO feeds (url, priority, group_id) VALUES (?, ?, ?)",
            (url, priority, group_id),
        ).lastrowid


def ensure_manual_feed() -> int:
    """The pseudo-feed that holds manually saved links."""
    row = one("SELECT id FROM feeds WHERE url = ?", (MANUAL_FEED_URL,))
    if row:
        return row["id"]
    with cursor() as conn:
        return conn.execute(
            "INSERT INTO feeds (url, title) VALUES (?, 'Saved')", (MANUAL_FEED_URL,)
        ).lastrowid


def get_feed(feed_id: int) -> Feed | None:
    row = one("SELECT * FROM feeds WHERE id = ?", (feed_id,))
    return Feed.from_row(row) if row else None


def all_feeds(include_manual: bool = True) -> list[Feed]:
    sql = "SELECT * FROM feeds"
    if not include_manual:
        sql += f" WHERE url != '{MANUAL_FEED_URL}'"
    return Feed.from_rows(rows(sql + " ORDER BY priority, title"))


def update_feed(feed_id: int, *, title=None, priority=None, color_text=None,
                color_bg=None, group_id=None, clear_group=False) -> None:
    updates = {
        "title": title,
        "priority": priority,
        "color_text": color_text,
        "color_bg": color_bg,
    }
    sets = [f"{k} = ?" for k, v in updates.items() if v is not None]
    params = [v for v in updates.values() if v is not None]
    if clear_group:
        sets.append("group_id = NULL")
    elif group_id is not None:
        sets.append("group_id = ?")
        params.append(group_id)
    if not sets:
        return
    params.append(feed_id)
    with cursor() as conn:
        conn.execute(f"UPDATE feeds SET {', '.join(sets)} WHERE id = ?", params)


def delete_feed(feed_id: int) -> None:
    with cursor() as conn:
        conn.execute("DELETE FROM articles WHERE feed_id = ?", (feed_id,))
        conn.execute("DELETE FROM feeds WHERE id = ?", (feed_id,))


def mark_fetched(feed_id: int, ts: float | None = None) -> None:
    with cursor() as conn:
        conn.execute("UPDATE feeds SET last_fetched = ? WHERE id = ?",
                     (ts if ts is not None else time.time(), feed_id))


def needs_refresh(feed_id: int, max_age: int = REFRESH_INTERVAL) -> bool:
    row = one("SELECT last_fetched FROM feeds WHERE id = ?", (feed_id,))
    if not row:
        return False
    return (time.time() - row["last_fetched"]) > max_age
