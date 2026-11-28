"""Single place that knows where the database lives and how to talk to it.

:func:`connect` hands back a plain ``sqlite3`` connection with rows as
``sqlite3.Row``. Every write path and every repository module goes through it.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "data" / "rss.db"
DB_PATH.parent.mkdir(exist_ok=True)

def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def cursor() -> Iterator[sqlite3.Connection]:
    """Open a connection, commit on success, always close.

    Every repository function in ``core`` goes through this, which is why none
    of them leak a connection when a query raises.
    """
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def rows(sql: str, params: tuple | list = ()) -> list[dict]:
    with cursor() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def one(sql: str, params: tuple | list = ()) -> dict | None:
    with cursor() as conn:
        row = conn.execute(sql, params).fetchone()
        return dict(row) if row else None


def scalar(sql: str, params: tuple | list = ()):
    with cursor() as conn:
        row = conn.execute(sql, params).fetchone()
        return row[0] if row else None


def execute(sql: str, params: tuple | list = ()) -> int:
    """Run a single statement, return ``lastrowid``."""
    with cursor() as conn:
        return conn.execute(sql, params).lastrowid

