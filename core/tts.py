"""Queue of article-to-speech jobs, drained by the ``tts`` cron task."""

from __future__ import annotations

import time

from core.conn import cursor, one, rows
from core.models import TtsJob

PENDING, PROCESSING, DONE, FAILED = "pending", "processing", "done", "failed"


def enqueue(link: str, title: str = "") -> TtsJob | None:
    """Queue a link, or return the existing job if it is already queued."""
    now = time.time()
    with cursor() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO tts_jobs (article_link, article_title, created_at, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (link, title, now, now),
        )
    return by_link(link)


def by_link(link: str) -> TtsJob | None:
    row = one("SELECT * FROM tts_jobs WHERE article_link = ?", (link,))
    return TtsJob.from_row(row) if row else None


def by_id(job_id: int) -> TtsJob | None:
    row = one("SELECT * FROM tts_jobs WHERE id = ?", (job_id,))
    return TtsJob.from_row(row) if row else None


def pending() -> list[TtsJob]:
    return TtsJob.from_rows(
        rows("SELECT * FROM tts_jobs WHERE status = ? ORDER BY created_at", (PENDING,))
    )


def query(limit: int = 50) -> list[TtsJob]:
    return TtsJob.from_rows(
        rows("SELECT * FROM tts_jobs ORDER BY created_at DESC LIMIT ?", (limit,))
    )


def set_status(job_id: int, status: str, output_path: str = "", error_message: str = "") -> None:
    with cursor() as conn:
        conn.execute(
            "UPDATE tts_jobs SET status = ?, output_path = ?, error_message = ?, updated_at = ? "
            "WHERE id = ?",
            (status, output_path, error_message, time.time(), job_id),
        )


def retry(link: str) -> None:
    with cursor() as conn:
        conn.execute(
            "UPDATE tts_jobs SET status = ?, error_message = '', updated_at = ? "
            "WHERE article_link = ?",
            (PENDING, time.time(), link),
        )


def delete(job_id: int) -> str | None:
    """Remove a job, returning its output path so the caller can delete the file."""
    job = by_id(job_id)
    with cursor() as conn:
        conn.execute("DELETE FROM tts_jobs WHERE id = ?", (job_id,))
    return job.output_path if job and job.output_path else None
