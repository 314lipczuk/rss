"""Queue of YouTube downloads, fed by the browser userscript.

A row moves ``pending -> downloaded -> done``. A playlist row is only a
placeholder: the runner expands it into one video row per entry, then marks it
done. ``attempts`` counts failures in the current stage and resets when a stage
succeeds; once it reaches the limit the row goes to ``failed`` and waits for
the user, who sees it flagged in the reader's header.
"""

from __future__ import annotations

import re
import time
from urllib.parse import parse_qs, urlparse

from core.conn import cursor, one, rows, scalar
from core.models import YtJob

PENDING, DOWNLOADING, DOWNLOADED, UPLOADING, DONE, FAILED = (
    "pending", "downloading", "downloaded", "uploading", "done", "failed",
)
VIDEO, PLAYLIST = "video", "playlist"

_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}
_ID = re.compile(r"^[\w-]{6,64}$")


def parse(url: str, kind: str = VIDEO) -> tuple[str, str, str] | None:
    """Turn whatever URL the browser had into ``(source_key, canonical_url, kind)``.

    Only IDs matching a strict pattern survive, and the URL handed to yt-dlp is
    rebuilt from them, so nothing the page sent reaches the command line as-is.
    """
    u = urlparse(url)
    if u.scheme not in ("http", "https") or u.hostname not in _HOSTS:
        return None
    q = parse_qs(u.query)
    list_id = (q.get("list") or [""])[0]
    if kind == PLAYLIST and _ID.match(list_id):
        return f"list:{list_id}", f"https://www.youtube.com/playlist?list={list_id}", PLAYLIST

    if u.hostname == "youtu.be":
        vid = u.path.lstrip("/").split("/")[0]
    elif u.path.startswith(("/shorts/", "/live/")):
        vid = u.path.split("/")[2]
    else:
        vid = (q.get("v") or [""])[0]
    if _ID.match(vid):
        return vid, f"https://www.youtube.com/watch?v={vid}", VIDEO
    return None


def enqueue(source_key: str, url: str, kind: str = VIDEO, title: str = "",
            playlist_title: str = "") -> tuple[YtJob, bool]:
    """Queue an item. Returns ``(job, created)``.

    Sending something that already failed counts as asking for a retry.
    """
    now = time.time()
    with cursor() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO yt_jobs (source_key, kind, url, title, playlist_title, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (source_key, kind, url, title, playlist_title, now, now),
        )
        created = cur.rowcount > 0
    job = by_key(source_key)
    if not created and job.status == FAILED:
        retry(job.id)
        job = by_id(job.id)
    return job, created


def by_key(source_key: str) -> YtJob | None:
    row = one("SELECT * FROM yt_jobs WHERE source_key = ?", (source_key,))
    return YtJob.from_row(row) if row else None


def by_id(job_id: int) -> YtJob | None:
    row = one("SELECT * FROM yt_jobs WHERE id = ?", (job_id,))
    return YtJob.from_row(row) if row else None


def next_due() -> YtJob | None:
    row = one(
        "SELECT * FROM yt_jobs WHERE status IN (?, ?) AND next_attempt_at <= ? "
        "ORDER BY kind = 'video', created_at LIMIT 1",  # expand playlists first
        (PENDING, DOWNLOADED, time.time()),
    )
    return YtJob.from_row(row) if row else None


def query(limit: int = 200) -> list[YtJob]:
    return YtJob.from_rows(rows(
        "SELECT * FROM yt_jobs ORDER BY status = 'failed' DESC, created_at DESC LIMIT ?",
        (limit,),
    ))


def failed_count() -> int:
    return scalar("SELECT COUNT(*) FROM yt_jobs WHERE status = ?", (FAILED,)) or 0


def update(job_id: int, **fields) -> None:
    fields["updated_at"] = time.time()
    cols = ", ".join(f"{k} = ?" for k in fields)
    with cursor() as conn:
        conn.execute(f"UPDATE yt_jobs SET {cols} WHERE id = ?", (*fields.values(), job_id))


def recover_interrupted() -> None:
    """A runner killed mid-job leaves a row in a transient state; put it back."""
    with cursor() as conn:
        conn.execute("UPDATE yt_jobs SET status = ? WHERE status = ?", (PENDING, DOWNLOADING))
        conn.execute("UPDATE yt_jobs SET status = ? WHERE status = ?", (DOWNLOADED, UPLOADING))


def retry(job_id: int) -> None:
    """Back to the queue, resuming at upload if the file is already on disk."""
    job = by_id(job_id)
    if not job:
        return
    status = DOWNLOADED if job.local_path else PENDING
    update(job_id, status=status, attempts=0, next_attempt_at=0, error_message="")


def delete(job_id: int) -> str | None:
    """Remove a row, returning its local file so the caller may delete it."""
    job = by_id(job_id)
    with cursor() as conn:
        conn.execute("DELETE FROM yt_jobs WHERE id = ?", (job_id,))
    return job.local_path if job and job.local_path else None
