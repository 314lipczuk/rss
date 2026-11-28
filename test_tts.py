"""Smoke test for the speech queue and its routes.

Runs against a throwaway database: ``core.conn.connect`` reads ``DB_PATH`` at
call time, so pointing it somewhere else before anything imports the app keeps
the real library out of reach.
"""
import tempfile
from pathlib import Path

import core.conn

_tmp = tempfile.mkdtemp(prefix="rss-test-")
core.conn.DB_PATH = Path(_tmp) / "test.db"

from core import articles as article_store  # noqa: E402
from core import settings as settings_store  # noqa: E402
from core import tts as tts_store  # noqa: E402
from core.schema import init_db  # noqa: E402
from main import app  # noqa: E402


def test_db_crud():
    init_db()

    job = tts_store.enqueue("https://example.com/article1", "Test Article")
    assert job.status == "pending"
    assert job.article_title == "Test Article"

    job2 = tts_store.by_link("https://example.com/article1")
    assert job2.id == job.id

    # duplicate returns existing
    job3 = tts_store.enqueue("https://example.com/article1", "Test Article")
    assert job3.id == job.id

    pending = tts_store.pending()
    assert len(pending) == 1

    tts_store.set_status(job.id, "done", output_path="/tmp/test.mp3")
    job4 = tts_store.by_link("https://example.com/article1")
    assert job4.status == "done"
    assert job4.output_path == "/tmp/test.mp3"

    tts_store.retry("https://example.com/article1")
    job5 = tts_store.by_link("https://example.com/article1")
    assert job5.status == "pending"

    assert len(tts_store.query()) >= 1

    settings_store.set("tts_output_dir", "/tmp/tts_test")
    assert settings_store.get("tts_output_dir") == "/tmp/tts_test"
    assert settings_store.get("nonexistent", "fallback") == "fallback"
    print("PASS test_db_crud")


def test_routes():
    client = app.test_client()

    resp = client.post("/tts/queue", data={"link": "https://example.com/test", "title": "Test"})
    assert resp.status_code == 200
    assert b"Queued" in resp.data

    resp = client.get("/tts/status?link=https://example.com/test")
    assert resp.status_code == 200
    assert b"Queued" in resp.data

    job = tts_store.by_link("https://example.com/test")
    tts_store.set_status(job.id, "failed", error_message="test error")
    resp = client.post("/tts/retry", data={"link": "https://example.com/test"})
    assert resp.status_code == 200
    assert b"Queued" in resp.data

    resp = client.get("/tts/jobs")
    assert resp.status_code == 200
    assert b"Test" in resp.data

    resp = client.post("/tts/settings",
                       data={"output_dir": "/tmp/tts", "batch_hour": "2"},
                       follow_redirects=True)
    assert resp.status_code == 200
    assert settings_store.get("tts_output_dir") == "/tmp/tts"
    assert settings_store.get("tts_batch_hour") == "2"

    # audio is only served once the job is done
    assert client.get(f"/tts/audio/{job.id}").status_code == 404

    article_store.save_manual("https://example.com/real", "Real Article")
    resp = client.get("/article?link=https://example.com/real")
    assert resp.status_code == 200
    assert b"Generate Audio" in resp.data

    resp = client.post("/tts/queue",
                       data={"link": "https://example.com/real", "title": "Real Article"})
    assert resp.status_code == 200
    assert b"Queued" in resp.data
    print("PASS test_routes")


if __name__ == "__main__":
    test_db_crud()
    test_routes()
    print("All tests passed!")
