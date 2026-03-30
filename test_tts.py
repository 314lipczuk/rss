from main import app
import db


def test_db_crud():
    db.init_db()

    job = db.create_tts_job("https://example.com/article1", "Test Article")
    assert job["status"] == "pending"
    assert job["article_title"] == "Test Article"

    job2 = db.get_tts_job_by_link("https://example.com/article1")
    assert job2["id"] == job["id"]

    # duplicate returns existing
    job3 = db.create_tts_job("https://example.com/article1", "Test Article")
    assert job3["id"] == job["id"]

    pending = db.get_pending_tts_jobs()
    assert len(pending) == 1

    db.update_tts_job_status(job["id"], "done", output_path="/tmp/test.mp3")
    job4 = db.get_tts_job_by_link("https://example.com/article1")
    assert job4["status"] == "done"
    assert job4["output_path"] == "/tmp/test.mp3"

    db.reset_tts_job("https://example.com/article1")
    job5 = db.get_tts_job_by_link("https://example.com/article1")
    assert job5["status"] == "pending"

    all_jobs = db.get_all_tts_jobs()
    assert len(all_jobs) >= 1

    # settings
    db.set_setting("tts_output_dir", "/tmp/tts_test")
    assert db.get_setting("tts_output_dir") == "/tmp/tts_test"
    assert db.get_setting("nonexistent", "fallback") == "fallback"

    # cleanup
    conn = db.get_db()
    conn.execute("DELETE FROM tts_jobs")
    conn.execute("DELETE FROM settings WHERE key LIKE 'tts_%'")
    conn.commit()
    conn.close()
    print("PASS test_db_crud")


def test_routes():
    client = app.test_client()

    # empty jobs page
    resp = client.get("/tts/jobs")
    assert resp.status_code == 200
    assert b"No TTS jobs yet" in resp.data

    # queue
    resp = client.post("/tts/queue", data={"link": "https://example.com/test", "title": "Test"})
    assert resp.status_code == 200
    assert b"Queued" in resp.data

    # status
    resp = client.get("/tts/status?link=https://example.com/test")
    assert resp.status_code == 200
    assert b"Queued" in resp.data

    # retry
    job = db.get_tts_job_by_link("https://example.com/test")
    db.update_tts_job_status(job["id"], "failed", error_message="test error")
    resp = client.post("/tts/retry", data={"link": "https://example.com/test"})
    assert resp.status_code == 200
    assert b"Queued" in resp.data

    # jobs page with data
    resp = client.get("/tts/jobs")
    assert resp.status_code == 200
    assert b"Test" in resp.data

    # settings
    resp = client.post("/tts/settings", data={"output_dir": "/tmp/tts", "batch_hour": "2"}, follow_redirects=True)
    assert resp.status_code == 200
    assert db.get_setting("tts_output_dir") == "/tmp/tts"
    assert db.get_setting("tts_batch_hour") == "2"

    # audio 404 for non-done job
    assert client.get(f"/tts/audio/{job['id']}").status_code == 404

    # article page with article in DB shows Generate Audio button
    client.post("/save/manual", data={"link": "https://example.com/real", "title": "Real Article"}, follow_redirects=True)
    resp = client.get("/article?link=https://example.com/real")
    assert resp.status_code == 200
    assert b"Generate Audio" in resp.data

    # queue from article context
    resp = client.post("/tts/queue", data={"link": "https://example.com/real", "title": "Real Article"})
    assert resp.status_code == 200
    assert b"Queued" in resp.data

    # cleanup
    conn = db.get_db()
    conn.execute("DELETE FROM tts_jobs")
    conn.execute("DELETE FROM settings WHERE key LIKE 'tts_%'")
    conn.execute("DELETE FROM articles WHERE link LIKE 'https://example.com/%'")
    conn.commit()
    conn.close()
    print("PASS test_routes")


if __name__ == "__main__":
    test_db_crud()
    test_routes()
    print("All tests passed!")
