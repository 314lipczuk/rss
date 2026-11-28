"""Key/value settings, the one place the app keeps user-level configuration."""

from __future__ import annotations

from core.conn import cursor


def get(key: str, default: str = "") -> str:
    with cursor() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default


def set(key: str, value: str) -> None:  # noqa: A001 - reads well as settings.set
    with cursor() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )


def all() -> dict[str, str]:  # noqa: A001
    with cursor() as conn:
        return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")}
