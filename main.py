import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import feedparser
import httpx
from urllib.parse import quote_plus
from flask import Flask, render_template, request, redirect, url_for, send_file

import db
import zotero
from scrapers import get_scraper, get_default_config, SCRAPER_REGISTRY
from scoring import get_scorer

app = Flask(__name__)
app.jinja_env.filters["urlencode"] = quote_plus

# Voice samples for TTS. Keys are display names, values are absolute paths to .wav files.
# The first entry is the default.
VOICE_SAMPLES = {
    "Volition": "/Users/polya/storage/yt/volition_voice_sample.wav",
    "Kim": "/Users/polya/storage/yt/kim_voice_sample.wav",
}
DEFAULT_VOICE = next(iter(VOICE_SAMPLES))


@app.template_filter("timestamp_fmt")
def timestamp_fmt(ts):
    if not ts:
        return "never"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

FEEDS = [
    {"url": "https://hnrss.org/frontpage", "priority": 3, "group": "News"},
    {"url": "https://lobste.rs/rss", "priority": 2, "group": "News"},
    {"url": "https://geohot.github.io/blog/feed.xml", "priority": 1, "group": "Reading/Blogs"},
    {"url": "https://www.nature.com/natmachintell.rss", "priority": 2, "group": "Reading/Journals"},
]

DEFAULT_PANELS = [
    {"slot": "left", "group": "News"},
    {"slot": "right-top", "group": "Reading"},
    {"slot": "right-bottom", "group": "Arxiv"},
]


def init_feeds():
    for f in FEEDS:
        group_id = None
        group_path = f.get("group")
        if group_path:
            parent_id = None
            for part in group_path.split("/"):
                parent_id = db.ensure_group(part.strip(), parent_id=parent_id)
            group_id = parent_id
        db.ensure_feed(f["url"], f.get("priority", 5), group_id=group_id)
    # ensure panel default groups exist
    for p in DEFAULT_PANELS:
        db.ensure_group(p["group"])


def fetch_feed(feed_id, force=False):
    if not force and not db.feed_needs_refresh(feed_id):
        return
    feed_row = db.get_feed(feed_id)
    if not feed_row:
        return
    url = feed_row["url"]
    try:
        resp = httpx.get(
            url,
            headers={"User-Agent": "RSS Reader/1.0"},
            follow_redirects=True,
            timeout=10,
        )
        resp.raise_for_status()
        parsed = feedparser.parse(resp.text)
        feed_title = parsed.feed.get("title", url)
        db.update_feed_title(feed_id, feed_title)
        articles = []
        for entry in parsed.entries:
            pub = entry.get("published_parsed") or entry.get("updated_parsed")
            ts = time.mktime(pub) if pub else 0
            date_str = (
                datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
                if ts
                else ""
            )
            link = entry.get("link", "")
            if not link:
                continue
            articles.append({
                "title": entry.get("title", "No title"),
                "link": link,
                "timestamp": ts,
                "date_str": date_str,
            })
        db.upsert_articles(feed_id, articles)
        db.set_last_fetched(feed_id)
    except Exception as e:
        print(f"Error fetching {url}: {e}")


def fetch_scraper_feed(feed_id, force=False):
    if not force and not db.scraper_feed_needs_refresh(feed_id):
        return
    feed_row = db.get_feed(feed_id)
    if not feed_row:
        return
    sc = db.get_scraper_config(feed_id)
    if not sc:
        return
    try:
        scraper = get_scraper(sc["scraper_type"])
        ads = scraper.fetch(feed_row["url"], sc["config"])
        db.upsert_job_articles(feed_id, ads, keywords=sc["keywords"])
        db.set_last_fetched(feed_id)
        if not feed_row["title"]:
            db.update_feed_title(feed_id, f"{sc['scraper_type'].upper()} Jobs")
    except Exception as e:
        print(f"Error scraping {feed_row['url']}: {e}")


def score_pending_jobs():
    """Run LLM scoring on unscored job articles."""
    scorer_type = db.get_setting("scorer_type", "keyword_only")
    user_profile = db.get_setting("user_profile", "")
    if not user_profile:
        return
    try:
        scorer = get_scorer(scorer_type)
    except ValueError:
        return
    unscored = db.get_unscored_articles()
    for article in unscored:
        description = scorer.extract_description(article["link"])
        score, summary = scorer.score(article["title"], description, user_profile)
        db.update_article_score(article["id"], score, summary)


def refresh_all(force=False):
    for feed in db.get_all_feeds():
        if feed.get("feed_type") == "scraper":
            fetch_scraper_feed(feed["id"], force=force)
        else:
            fetch_feed(feed["id"], force=force)
    db.cleanup_old()
    try:
        score_pending_jobs()
    except Exception as e:
        print(f"LLM scoring error: {e}")


def _safe_filename(title):
    name = re.sub(r'[^\w\s-]', '', title).strip()
    name = re.sub(r'[\s]+', '_', name)
    return name[:120] if name else "untitled"


def _run_tts_batch():
    output_dir = Path(db.get_setting("tts_output_dir", "data/tts_audio"))
    if not output_dir.is_absolute():
        output_dir = Path(__file__).parent / output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    jobs = db.get_pending_tts_jobs()
    if not jobs:
        return
    print(f"TTS batch: processing {len(jobs)} job(s)")

    for job in jobs:
        db.update_tts_job_status(job["id"], "processing")
        try:
            text = extract_article_text(job["article_link"])
            if not text:
                db.update_tts_job_status(job["id"], "failed", error_message="Could not extract article text")
                continue

            safe_name = _safe_filename(job["article_title"])
            wav_path = str(output_dir / f"{safe_name}_{job['id']}.wav")
            mp3_path = str(output_dir / f"{safe_name}_{job['id']}.mp3")

            word_count = len(text.split())
            timeout = max(600, word_count * 3)  # ~3s per word
            voice_name = db.get_setting("tts_voice", DEFAULT_VOICE)
            voice_path = VOICE_SAMPLES.get(voice_name, VOICE_SAMPLES[DEFAULT_VOICE])
            cmd = ["q3-tts", "-o", wav_path, "-v", "-r", voice_path]
            result = subprocess.run(
                cmd,
                input=text, capture_output=True, text=True, timeout=timeout,
            )
            if result.returncode != 0:
                db.update_tts_job_status(job["id"], "failed", error_message=f"q3-tts error: {result.stderr[-2000:]}")
                continue

            result = subprocess.run(
                ["ffmpeg", "-y", "-i", wav_path, "-codec:a", "libmp3lame", "-qscale:a", "2", mp3_path],
                capture_output=True, text=True, timeout=120,
            )
            if result.returncode != 0:
                # ffmpeg failed, keep the wav
                db.update_tts_job_status(job["id"], "done", output_path=wav_path)
                print(f"TTS: ffmpeg failed for job {job['id']}, kept WAV")
                continue

            # remove intermediate wav
            try:
                os.remove(wav_path)
            except OSError:
                pass

            db.update_tts_job_status(job["id"], "done", output_path=mp3_path)
            print(f"TTS: completed job {job['id']} -> {mp3_path}")

        except subprocess.TimeoutExpired:
            db.update_tts_job_status(job["id"], "failed", error_message="TTS generation timed out")
        except Exception as e:
            db.update_tts_job_status(job["id"], "failed", error_message=str(e)[:500])


def _refresh_loop():
    tts_ran_date = None
    while True:
        try:
            refresh_all()
            print("Background refresh complete.")
        except Exception as e:
            print(f"Background refresh error: {e}")

        now = datetime.now()
        batch_hour = int(db.get_setting("tts_batch_hour", "1"))
        if now.hour == batch_hour and tts_ran_date != now.date():
            try:
                _run_tts_batch()
                tts_ran_date = now.date()
            except Exception as e:
                print(f"TTS batch error: {e}")

        time.sleep(3600)


def start_background_refresh():
    t = threading.Thread(target=_refresh_loop, daemon=True)
    t.start()


def common_context():
    tree, ungrouped = db.build_group_tree()
    groups = db.get_all_groups()
    return {"group_tree": tree, "ungrouped_feeds": ungrouped, "all_groups": groups}


@app.route("/article")
def article_page():
    link = request.args.get("link", "")
    if not link:
        return redirect(url_for("index"))
    article = db.get_article_by_link(link)
    tts_job = db.get_tts_job_by_link(link)
    ctx = common_context()
    return render_template("article.html", article=article, link=link, tts_job=tts_job, **ctx)


@app.route("/article/content")
def article_content():
    import trafilatura
    link = request.args.get("link", "")
    if not link:
        return "<p>No link provided.</p>", 400
    try:
        downloaded = trafilatura.fetch_url(link)
        content = trafilatura.extract(
            downloaded,
            include_comments=False,
            include_tables=True,
            output_format="html",
            favor_recall=True,
        ) if downloaded else None
    except Exception:
        content = None
    if not content:
        return (
            '<p style="color:#999;">Could not extract article content. '
            f'<a href="{link}" target="_blank" rel="noopener">Open in new tab ↗</a></p>'
        )
    return content


def extract_article_text(url):
    import trafilatura
    downloaded = trafilatura.fetch_url(url)
    if not downloaded:
        return None
    return trafilatura.extract(
        downloaded,
        include_comments=False,
        include_tables=True,
        output_format="txt",
        favor_recall=True,
    )


@app.route("/")
def index():
    ctx = common_context()
    all_groups = db.get_all_groups()
    group_by_name = {g["name"]: g for g in all_groups}
    panels = []
    for p in DEFAULT_PANELS:
        g = group_by_name.get(p["group"])
        panels.append({
            "slot": p["slot"],
            "group_id": g["id"] if g else None,
            "label": p["group"],
        })
    return render_template("index.html", panels=panels, **ctx)


@app.route("/panel/articles")
def panel_articles():
    group_id = request.args.get("group_id", type=int)
    sort_by = request.args.get("sort", "newest")
    if group_id:
        articles = db.get_articles(group_id=group_id, sort_by=sort_by)
    else:
        articles = []
    return render_template("panel_articles.html", articles=articles)


@app.route("/browse")
def browse():
    ctx = common_context()
    return render_template("browse.html", **ctx)


@app.route("/articles")
def articles():
    sort_by = request.args.get("sort", "newest")
    all_articles = db.get_articles(sort_by=sort_by)
    ctx = common_context()
    return render_template("articles.html", articles=all_articles, sort=sort_by, **ctx)


@app.route("/save", methods=["POST"])
def save():
    link = request.form["link"]
    db.set_saved(link, True)
    return render_template("save_button.html", link=link, saved=True)


@app.route("/unsave", methods=["POST"])
def unsave():
    link = request.form["link"]
    db.set_saved(link, False)
    return render_template("save_button.html", link=link, saved=False)


@app.route("/saved")
def saved():
    articles = db.get_articles(saved_only=True, sort_by="newest")
    ctx = common_context()
    return render_template("saved.html", articles=articles, **ctx)


@app.route("/save/manual", methods=["POST"])
def save_manual():
    link = request.form.get("link", "").strip()
    title = request.form.get("title", "").strip()
    if link:
        db.save_manual(link, title)
    return redirect(url_for("saved"))


# --- feed routes ---

@app.route("/feed/new")
def feed_new():
    ctx = common_context()
    return render_template("feed_new.html", **ctx)


@app.route("/feed/create", methods=["POST"])
def feed_create():
    url = request.form.get("url", "").strip()
    if not url:
        return redirect(url_for("feed_new"))
    priority = int(request.form.get("priority", 5))
    group_val = request.form.get("group_id", "")
    group_id = int(group_val) if group_val else None
    feed_id = db.ensure_feed(url, priority=priority, group_id=group_id)
    fetch_feed(feed_id, force=True)
    return redirect(url_for("feed_page", feed_id=feed_id))


@app.route("/feed/<int:feed_id>")
def feed_page(feed_id):
    feed = db.get_feed(feed_id)
    if not feed:
        return "Feed not found", 404
    scraper_config = None
    if feed.get("feed_type") == "scraper":
        scraper_config = db.get_scraper_config(feed_id)
    ctx = common_context()
    return render_template("feed_page.html", feed=feed, scraper_config=scraper_config, **ctx)


@app.route("/feed/<int:feed_id>/articles")
def feed_articles(feed_id):
    sort_by = request.args.get("sort", "newest")
    articles = db.get_articles(feed_id=feed_id, sort_by=sort_by)
    ctx = common_context()
    return render_template("articles.html", articles=articles, sort=sort_by, feed_id=feed_id, **ctx)


@app.route("/feed/<int:feed_id>/refresh", methods=["POST"])
def feed_refresh(feed_id):
    feed = db.get_feed(feed_id)
    if feed and feed.get("feed_type") == "scraper":
        fetch_scraper_feed(feed_id, force=True)
    else:
        fetch_feed(feed_id, force=True)
    sort_by = request.args.get("sort", "newest")
    articles = db.get_articles(feed_id=feed_id, sort_by=sort_by)
    ctx = common_context()
    return render_template("articles.html", articles=articles, sort=sort_by, feed_id=feed_id, **ctx)


@app.route("/feed/<int:feed_id>/delete", methods=["POST"])
def feed_delete(feed_id):
    db.delete_feed(feed_id)
    return redirect(url_for("index"))


@app.route("/feed/<int:feed_id>/config", methods=["POST"])
def feed_config(feed_id):
    group_val = request.form.get("group_id", "")
    if group_val == "":
        db.update_feed_config(
            feed_id,
            title=request.form.get("title"),
            priority=int(request.form["priority"]) if request.form.get("priority") else None,
            color_text=request.form.get("color_text"),
            color_bg=request.form.get("color_bg"),
            clear_group=True,
        )
    else:
        db.update_feed_config(
            feed_id,
            title=request.form.get("title"),
            priority=int(request.form["priority"]) if request.form.get("priority") else None,
            color_text=request.form.get("color_text"),
            color_bg=request.form.get("color_bg"),
            group_id=int(group_val),
        )
    feed = db.get_feed(feed_id)
    ctx = common_context()
    return render_template("feed_config.html", feed=feed, **ctx)


# --- group routes ---

@app.route("/group/<int:group_id>")
def group_page(group_id):
    group = db.get_group(group_id)
    if not group:
        return "Group not found", 404
    ctx = common_context()
    return render_template("group_page.html", group=group, **ctx)


@app.route("/group/<int:group_id>/articles")
def group_articles(group_id):
    sort_by = request.args.get("sort", "newest")
    articles = db.get_articles(group_id=group_id, sort_by=sort_by)
    ctx = common_context()
    return render_template("articles.html", articles=articles, sort=sort_by, group_id=group_id, **ctx)


@app.route("/group/<int:group_id>/refresh", methods=["POST"])
def group_refresh(group_id):
    group_ids = db.get_descendant_group_ids(group_id)
    for feed in db.get_all_feeds():
        if feed.get("group_id") in group_ids:
            if feed.get("feed_type") == "scraper":
                fetch_scraper_feed(feed["id"], force=True)
            else:
                fetch_feed(feed["id"], force=True)
    sort_by = request.args.get("sort", "newest")
    articles = db.get_articles(group_id=group_id, sort_by=sort_by)
    ctx = common_context()
    return render_template("articles.html", articles=articles, sort=sort_by, group_id=group_id, **ctx)


@app.route("/group/<int:group_id>/config", methods=["POST"])
def group_config(group_id):
    parent_val = request.form.get("parent_id", "")
    db.update_group(
        group_id,
        name=request.form.get("name"),
        color_text=request.form.get("color_text"),
        color_bg=request.form.get("color_bg"),
        sort_order=int(request.form["sort_order"]) if request.form.get("sort_order") else None,
        parent_id=int(parent_val) if parent_val else None,
        clear_parent=(parent_val == ""),
    )
    group = db.get_group(group_id)
    ctx = common_context()
    return render_template("group_config.html", group=group, **ctx)


@app.route("/group/create", methods=["POST"])
def group_create():
    name = request.form.get("name", "New Group")
    parent_val = request.form.get("parent_id", "")
    parent_id = int(parent_val) if parent_val else None
    gid = db.create_group(name, parent_id=parent_id)
    return redirect(url_for("group_page", group_id=gid))


@app.route("/group/<int:group_id>/delete", methods=["POST"])
def group_delete(group_id):
    db.delete_group(group_id)
    return redirect(url_for("index"))


# --- job feed routes ---

@app.route("/job-feed/new")
def job_feed_new():
    ctx = common_context()
    scraper_types = list(SCRAPER_REGISTRY.keys())
    return render_template("job_feed_new.html", scraper_types=scraper_types, **ctx)


@app.route("/job-feed/create", methods=["POST"])
def job_feed_create():
    url = request.form.get("url", "").strip()
    scraper_type = request.form.get("scraper_type", "generic")
    title = request.form.get("title", "").strip() or f"{scraper_type.upper()} Jobs"
    keywords = request.form.get("keywords", "").strip()
    priority = int(request.form.get("priority", 5))
    group_val = request.form.get("group_id", "")
    group_id = int(group_val) if group_val else None

    config = get_default_config(scraper_type)
    # merge any custom config from the form
    custom_config = request.form.get("config_json", "").strip()
    if custom_config:
        try:
            config.update(json.loads(custom_config))
        except json.JSONDecodeError:
            pass

    feed_id = db.create_scraper_feed(
        url=url, title=title, scraper_type=scraper_type,
        config=config, keywords=keywords, priority=priority, group_id=group_id,
    )
    fetch_scraper_feed(feed_id, force=True)
    return redirect(url_for("feed_page", feed_id=feed_id))


@app.route("/job-feed/<int:feed_id>/config", methods=["POST"])
def job_feed_config(feed_id):
    keywords = request.form.get("keywords", "").strip()
    db.update_scraper_keywords(feed_id, keywords)
    # also update standard feed config
    group_val = request.form.get("group_id", "")
    if group_val == "":
        db.update_feed_config(
            feed_id,
            title=request.form.get("title"),
            priority=int(request.form["priority"]) if request.form.get("priority") else None,
            color_text=request.form.get("color_text"),
            color_bg=request.form.get("color_bg"),
            clear_group=True,
        )
    else:
        db.update_feed_config(
            feed_id,
            title=request.form.get("title"),
            priority=int(request.form["priority"]) if request.form.get("priority") else None,
            color_text=request.form.get("color_text"),
            color_bg=request.form.get("color_bg"),
            group_id=int(group_val),
        )
    # re-score articles with new keywords if keywords changed
    if keywords:
        sc = db.get_scraper_config(feed_id)
        if sc:
            articles = db.get_articles(feed_id=feed_id, include_dismissed=True)
            conn = db.get_db()
            for a in articles:
                score = db.compute_keyword_score(a["title"], keywords)
                conn.execute(
                    """INSERT INTO article_scores (article_id, keyword_score)
                       VALUES (?, ?)
                       ON CONFLICT(article_id) DO UPDATE SET keyword_score = excluded.keyword_score""",
                    (a["id"], score),
                )
            conn.commit()
            conn.close()
    feed = db.get_feed(feed_id)
    scraper_config = db.get_scraper_config(feed_id)
    ctx = common_context()
    return render_template("feed_config.html", feed=feed, scraper_config=scraper_config, **ctx)


@app.route("/dismiss", methods=["POST"])
def dismiss():
    article_id = int(request.form["article_id"])
    db.dismiss_article(article_id)
    return render_template("dismiss_button.html", article_id=article_id, dismissed=True)


@app.route("/undismiss", methods=["POST"])
def undismiss():
    article_id = int(request.form["article_id"])
    db.undismiss_article(article_id)
    return render_template("dismiss_button.html", article_id=article_id, dismissed=False)


# --- tts routes ---

@app.route("/zotero")
def zotero_feed():
    sort_by = request.args.get("sort", "newest")
    items = zotero.get_items(sort_by=sort_by)
    last_sync = db.get_setting("zotero_last_sync", "")
    last_sync_ts = float(last_sync) if last_sync else 0
    available = zotero.is_available()
    ctx = common_context()
    return render_template(
        "zotero.html", items=items, sort=sort_by,
        last_sync=last_sync_ts, available=available, **ctx,
    )


@app.route("/zotero/refresh", methods=["POST"])
def zotero_refresh():
    count = zotero.sync()
    print(f"Zotero sync: {count} items")
    return redirect(url_for("zotero_feed"))


@app.route("/zotero/pdf/<key>")
def zotero_pdf(key):
    item = db.get_zotero_item(key)
    if not item or not item.get("pdf_path"):
        return "PDF not found", 404
    path = item["pdf_path"]
    if not os.path.isfile(path):
        return "PDF file missing on disk", 404
    return send_file(path, mimetype="application/pdf")


@app.route("/zotero/reveal/<key>", methods=["POST"])
def zotero_reveal(key):
    item = db.get_zotero_item(key)
    if not item or not item.get("pdf_path"):
        return "", 204
    path = item["pdf_path"]
    if not os.path.isfile(path):
        return "", 204
    try:
        subprocess.Popen(["open", "-R", path])
    except Exception as e:
        print(f"reveal error: {e}")
    return "", 204


@app.route("/tts/queue", methods=["POST"])
def tts_queue():
    link = request.form.get("link", "")
    title = request.form.get("title", "")
    if link:
        db.create_tts_job(link, title)
    tts_job = db.get_tts_job_by_link(link)
    return render_template("tts_button.html", tts_job=tts_job, link=link)


@app.route("/tts/retry", methods=["POST"])
def tts_retry():
    link = request.form.get("link", "")
    if link:
        db.reset_tts_job(link)
    tts_job = db.get_tts_job_by_link(link)
    return render_template("tts_button.html", tts_job=tts_job, link=link)


@app.route("/tts/status")
def tts_status():
    link = request.args.get("link", "")
    tts_job = db.get_tts_job_by_link(link)
    return render_template("tts_button.html", tts_job=tts_job, link=link)


@app.route("/tts/jobs")
def tts_jobs():
    jobs = db.get_all_tts_jobs()
    output_dir = db.get_setting("tts_output_dir", "data/tts_audio")
    batch_hour = db.get_setting("tts_batch_hour", "1")
    current_voice = db.get_setting("tts_voice", DEFAULT_VOICE)
    ctx = common_context()
    return render_template("tts_jobs.html", jobs=jobs, output_dir=output_dir,
                           batch_hour=batch_hour, voice_samples=VOICE_SAMPLES,
                           current_voice=current_voice, **ctx)


@app.route("/tts/settings", methods=["POST"])
def tts_settings():
    output_dir = request.form.get("output_dir", "").strip()
    batch_hour = request.form.get("batch_hour", "").strip()
    voice = request.form.get("voice", "").strip()
    if output_dir:
        db.set_setting("tts_output_dir", output_dir)
    if batch_hour:
        db.set_setting("tts_batch_hour", batch_hour)
    if voice and voice in VOICE_SAMPLES:
        db.set_setting("tts_voice", voice)
    return redirect(url_for("tts_jobs"))


@app.route("/tts/audio/<int:job_id>")
def tts_audio(job_id):
    conn = db.get_db()
    row = conn.execute("SELECT * FROM tts_jobs WHERE id = ?", (job_id,)).fetchone()
    conn.close()
    if not row or row["status"] != "done" or not row["output_path"]:
        return "Not found", 404
    path = row["output_path"]
    if not os.path.isfile(path):
        return "File not found", 404
    mime = "audio/mpeg" if path.endswith(".mp3") else "audio/wav"
    return send_file(path, mimetype=mime)


@app.route("/tts/delete/<int:job_id>", methods=["POST"])
def tts_delete(job_id):
    output_path = db.delete_tts_job(job_id)
    if output_path:
        try:
            os.remove(output_path)
        except OSError:
            pass
    return redirect(url_for("tts_jobs"))


@app.route("/tts/run-batch", methods=["POST"])
def tts_run_batch():
    _run_tts_batch()
    return redirect(url_for("tts_jobs"))


with app.app_context():
    db.init_db()
    init_feeds()
    start_background_refresh()


if __name__ == "__main__":
    app.run(debug=True, port=5050)
