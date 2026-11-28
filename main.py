import json
import os
import subprocess
from datetime import datetime, timezone
from urllib.parse import quote_plus

from flask import Flask, render_template, request, redirect, url_for, send_file, jsonify

import extract
import zotero
from core import articles as article_store
from core import feeds as feed_store
from core import jobs as job_store
from core import library as zotero_store
from core import settings as settings_store
from core import tts as tts_store
from core import xfeed as x_store
from core import youtube as yt_store
from core.schema import init_db
from scrapers import get_default_config, SCRAPER_REGISTRY
from tasks import jobs as job_tasks
from tasks import rss as rss_tasks
from tasks import speech
from tasks import youtube as yt_task

app = Flask(__name__)
app.jinja_env.filters["urlencode"] = quote_plus

@app.template_filter("timestamp_fmt")
def timestamp_fmt(ts):
    if not ts:
        return "never"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

# The first panel fills the left half; the rest stack down the right half.
DEFAULT_PANELS = [
    {"slot": "left", "group": "Reading"},
    {"slot": "right-top", "group": "News"},
    # Experimental: X accounts with reply context, in place of the job posts
    # (which still have their own page at /jobs).
    {"slot": "right-bottom", "group": "X", "kind": "x"},
]


def refresh_all(force=False):
    """Kept for the manual refresh buttons; the schedule lives in cli.py."""
    rss_tasks.run(force=force)
    job_tasks.run(force=force)


@app.context_processor
def yt_badge():
    # every page includes the header, which flags downloads needing attention
    return {"yt_failed": yt_store.failed_count()}


def common_context():
    tree, ungrouped = feed_store.group_tree()
    groups = feed_store.all_groups()
    return {"group_tree": tree, "ungrouped_feeds": ungrouped, "all_groups": groups}


@app.route("/article")
def article_page():
    link = request.args.get("link", "")
    if not link:
        return redirect(url_for("index"))
    article = article_store.by_link(link)
    tts_job = tts_store.by_link(link)
    ctx = common_context()
    return render_template("article.html", article=article, link=link, tts_job=tts_job, **ctx)


@app.route("/article/content")
def article_content():
    link = request.args.get("link", "")
    if not link:
        return "<p>No link provided.</p>", 400
    content = extract.html(link)
    if not content:
        return (
            '<p style="color:#999;">Could not extract article content. '
            f'<a href="{link}" target="_blank" rel="noopener">Open in new tab \u2197</a></p>'
        )
    return content


@app.route("/")
def index():
    ctx = common_context()
    all_groups = feed_store.all_groups()
    group_by_name = {g.name: g for g in all_groups}
    panels = []
    for p in DEFAULT_PANELS:
        g = group_by_name.get(p["group"])
        panels.append({
            "slot": p["slot"],
            "group_id": g.id if g else None,
            "label": p["group"],
            "sort": p.get("sort", "newest"),
            "kind": p.get("kind", "articles"),
        })
    return render_template("index.html", panels=panels, **ctx)


@app.route("/panel/articles")
def panel_articles():
    group_id = request.args.get("group_id", type=int)
    sort_by = request.args.get("sort", "newest")
    if group_id:
        articles = article_store.query(group_id=group_id, sort_by=sort_by)
    else:
        articles = []
    return render_template("panel_articles.html", articles=articles)


@app.route("/panel/jobs")
def panel_jobs():
    sort_by = request.args.get("sort", "relevance")
    postings = job_store.query(sort_by=sort_by)
    return render_template("panel_jobs.html", postings=postings)


@app.route("/panel/x")
def panel_x():
    threads, handles, errors = x_store.load(force=bool(request.args.get("refresh")))
    threads, flags = x_store.with_flags(threads)
    return render_template("panel_x.html", threads=threads, handles=handles, errors=errors,
                           flags=flags, links_of=x_store.all_links,
                           linkify=x_store.linkify, ago=x_store.ago)


def _x_ensure():
    f = request.form
    link = f["link"]
    x_store.ensure_article(link, f.get("handle", ""), f.get("text", ""),
                           float(f.get("ts") or 0))
    return link


@app.route("/x/save", methods=["POST"])
def x_save():
    link = _x_ensure()
    article_store.set_saved(link, True)
    return render_template("x_save_button.html", saved=True, **request.form)


@app.route("/x/unsave", methods=["POST"])
def x_unsave():
    link = request.form["link"]
    article_store.set_saved(link, False)
    return render_template("x_save_button.html", saved=False, **request.form)


@app.route("/x/dismiss", methods=["POST"])
def x_dismiss():
    """Dismiss a whole card: the post and its own continuations."""
    links = request.form.getlist("links")
    for link in links:
        if link == request.form.get("link"):
            _x_ensure()
    article_store.set_dismissed_links(links, True)
    return "", 204


@app.route("/x/undismiss", methods=["POST"])
def x_undismiss():
    article_store.set_dismissed_links(request.form.getlist("links"), False)
    return "", 204


@app.route("/browse")
def browse():
    ctx = common_context()
    return render_template("browse.html", **ctx)


@app.route("/articles")
def articles():
    sort_by = request.args.get("sort", "newest")
    all_articles = article_store.query(sort_by=sort_by)
    ctx = common_context()
    return render_template("articles.html", articles=all_articles, sort=sort_by, **ctx)


@app.route("/save", methods=["POST"])
def save():
    link = request.form["link"]
    article_store.set_saved(link, True)
    return render_template("save_button.html", link=link, saved=True)


@app.route("/unsave", methods=["POST"])
def unsave():
    link = request.form["link"]
    article_store.set_saved(link, False)
    return render_template("save_button.html", link=link, saved=False)


@app.route("/saved")
def saved():
    articles = article_store.query(saved_only=True, sort_by="newest")
    ctx = common_context()
    return render_template("saved.html", articles=articles, **ctx)


@app.route("/save/manual", methods=["POST"])
def save_manual():
    link = request.form.get("link", "").strip()
    title = request.form.get("title", "").strip()
    if link:
        article_store.save_manual(link, title)
    return redirect(url_for("saved"))


@app.route("/services/yt/watchlog", methods=["POST","OPTIONS"])
def save_youtube_watch():
    if request.method == 'OPTIONS':
        resp = app.make_default_options_response()
        resp.headers['Access-Control-Allow-Origin'] = 'https://www.youtube.com'
        resp.headers['Access-Control-Allow-Methods'] = 'POST'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type'
        return resp

    data = request.get_json(force=True)
    print('watch logged:', data)
    # TODO: write those to db.
    # and do the code for doing some censorship 

    resp = jsonify({'status': 'ok'})
    resp.headers['Access-Control-Allow-Origin'] = 'https://www.youtube.com'
    return resp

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
    feed_id = feed_store.ensure_feed(url, priority=priority, group_id=group_id)
    rss_tasks.fetch_feed(feed_id, force=True)
    return redirect(url_for("feed_page", feed_id=feed_id))


@app.route("/feed/<int:feed_id>")
def feed_page(feed_id):
    feed = feed_store.get_feed(feed_id)
    if not feed:
        return "Feed not found", 404
    ctx = common_context()
    return render_template("feed_page.html", feed=feed, **ctx)


@app.route("/feed/<int:feed_id>/articles")
def feed_articles(feed_id):
    sort_by = request.args.get("sort", "newest")
    articles = article_store.query(feed_id=feed_id, sort_by=sort_by)
    ctx = common_context()
    return render_template("articles.html", articles=articles, sort=sort_by, feed_id=feed_id, **ctx)


@app.route("/feed/<int:feed_id>/refresh", methods=["POST"])
def feed_refresh(feed_id):
    rss_tasks.fetch_feed(feed_id, force=True)
    sort_by = request.args.get("sort", "newest")
    articles = article_store.query(feed_id=feed_id, sort_by=sort_by)
    ctx = common_context()
    return render_template("articles.html", articles=articles, sort=sort_by, feed_id=feed_id, **ctx)


@app.route("/feed/<int:feed_id>/delete", methods=["POST"])
def feed_delete(feed_id):
    feed_store.delete_feed(feed_id)
    return redirect(url_for("index"))


@app.route("/feed/<int:feed_id>/config", methods=["POST"])
def feed_config(feed_id):
    group_val = request.form.get("group_id", "")
    if group_val == "":
        feed_store.update_feed(
            feed_id,
            title=request.form.get("title"),
            priority=int(request.form["priority"]) if request.form.get("priority") else None,
            color_text=request.form.get("color_text"),
            color_bg=request.form.get("color_bg"),
            clear_group=True,
        )
    else:
        feed_store.update_feed(
            feed_id,
            title=request.form.get("title"),
            priority=int(request.form["priority"]) if request.form.get("priority") else None,
            color_text=request.form.get("color_text"),
            color_bg=request.form.get("color_bg"),
            group_id=int(group_val),
        )
    feed = feed_store.get_feed(feed_id)
    ctx = common_context()
    return render_template("feed_config.html", feed=feed, **ctx)


# --- group routes ---

@app.route("/group/<int:group_id>")
def group_page(group_id):
    group = feed_store.get_group(group_id)
    if not group:
        return "Group not found", 404
    ctx = common_context()
    return render_template("group_page.html", group=group, **ctx)


@app.route("/group/<int:group_id>/articles")
def group_articles(group_id):
    sort_by = request.args.get("sort", "newest")
    articles = article_store.query(group_id=group_id, sort_by=sort_by)
    ctx = common_context()
    return render_template("articles.html", articles=articles, sort=sort_by, group_id=group_id, **ctx)


@app.route("/group/<int:group_id>/refresh", methods=["POST"])
def group_refresh(group_id):
    group_ids = feed_store.descendant_group_ids(group_id)
    for feed in feed_store.all_feeds(include_manual=False):
        if feed.group_id in group_ids:
            rss_tasks.fetch_feed(feed.id, force=True)
    sort_by = request.args.get("sort", "newest")
    articles = article_store.query(group_id=group_id, sort_by=sort_by)
    ctx = common_context()
    return render_template("articles.html", articles=articles, sort=sort_by, group_id=group_id, **ctx)


@app.route("/group/<int:group_id>/config", methods=["POST"])
def group_config(group_id):
    parent_val = request.form.get("parent_id", "")
    feed_store.update_group(
        group_id,
        name=request.form.get("name"),
        color_text=request.form.get("color_text"),
        color_bg=request.form.get("color_bg"),
        sort_order=int(request.form["sort_order"]) if request.form.get("sort_order") else None,
        parent_id=int(parent_val) if parent_val else None,
        clear_parent=(parent_val == ""),
    )
    group = feed_store.get_group(group_id)
    ctx = common_context()
    return render_template("group_config.html", group=group, **ctx)


@app.route("/group/create", methods=["POST"])
def group_create():
    name = request.form.get("name", "New Group")
    parent_val = request.form.get("parent_id", "")
    parent_id = int(parent_val) if parent_val else None
    gid = feed_store.create_group(name, parent_id=parent_id)
    return redirect(url_for("group_page", group_id=gid))


@app.route("/group/<int:group_id>/delete", methods=["POST"])
def group_delete(group_id):
    feed_store.delete_group(group_id)
    return redirect(url_for("index"))


# --- job feed routes ---

@app.route("/jobs")
def jobs_page():
    sort_by = request.args.get("sort", "relevance")
    ctx = common_context()
    return render_template(
        "jobs.html",
        sources=job_store.all_sources(),
        postings=job_store.query(sort_by=sort_by),
        sort=sort_by,
        **ctx,
    )


@app.route("/job-source/new")
def job_source_new():
    ctx = common_context()
    return render_template("job_feed_new.html", scraper_types=list(SCRAPER_REGISTRY), **ctx)


@app.route("/job-source/create", methods=["POST"])
def job_source_create():
    url = request.form.get("url", "").strip()
    scraper_type = request.form.get("scraper_type", "generic")
    title = request.form.get("title", "").strip() or f"{scraper_type.upper()} Jobs"

    config = get_default_config(scraper_type)
    override = request.form.get("config_json", "").strip()
    if override:
        try:
            config.update(json.loads(override))
        except json.JSONDecodeError:
            pass

    source_id = job_store.create_source(
        url, title, scraper_type,
        config=config,
        keywords=request.form.get("keywords", "").strip(),
        priority=int(request.form.get("priority", 5)),
    )
    job_tasks.scrape_source(source_id, force=True)
    return redirect(url_for("jobs_page"))


@app.route("/job-source/<int:source_id>/config", methods=["POST"])
def job_source_config(source_id):
    keywords = request.form.get("keywords", "").strip()
    job_store.update_source(
        source_id,
        title=request.form.get("title") or None,
        keywords=keywords,
        priority=int(request.form["priority"]) if request.form.get("priority") else None,
    )
    if keywords:
        # keywords changed, so every stored posting's keyword score is stale
        for posting in job_store.query(source_id=source_id, include_dismissed=True):
            job_store.set_score(posting.id, posting.llm_score, posting.llm_summary)
    return redirect(url_for("jobs_page"))


@app.route("/job-source/<int:source_id>/refresh", methods=["POST"])
def job_source_refresh(source_id):
    job_tasks.scrape_source(source_id, force=True)
    return redirect(url_for("jobs_page"))


@app.route("/job-source/<int:source_id>/delete", methods=["POST"])
def job_source_delete(source_id):
    job_store.delete_source(source_id)
    return redirect(url_for("jobs_page"))


@app.route("/dismiss", methods=["POST"])
def dismiss():
    article_id = int(request.form["article_id"])
    article_store.set_dismissed(article_id, True)
    return render_template("dismiss_button.html", article_id=article_id, dismissed=True)


@app.route("/undismiss", methods=["POST"])
def undismiss():
    article_id = int(request.form["article_id"])
    article_store.set_dismissed(article_id, False)
    return render_template("dismiss_button.html", article_id=article_id, dismissed=False)


@app.route("/job/dismiss", methods=["POST"])
def job_dismiss():
    job_store.dismiss(int(request.form["posting_id"]))
    return ""  # row is removed from the DOM


@app.route("/job/undismiss", methods=["POST"])
def job_undismiss():
    name_hash = request.form.get("name_hash", "")
    if name_hash:
        job_store.clear_status(name_hash)
    return ""


@app.route("/job/applied", methods=["POST"])
def job_applied():
    posting_id = int(request.form["posting_id"])
    posting = job_store.by_id(posting_id)
    # keep the ad text; it is what a future scorer learns the user's taste from
    note = (posting.description or extract.text(posting.link)) if posting else ""
    name_hash = job_store.mark_applied(posting_id, note)
    return render_template("job_applied_button.html", posting_id=posting_id,
                           name_hash=name_hash, applied=True)


@app.route("/job/unapplied", methods=["POST"])
def job_unapplied():
    name_hash = request.form.get("name_hash", "")
    if name_hash:
        job_store.clear_status(name_hash)
    return render_template("job_applied_button.html", posting_id=0,
                           name_hash=name_hash, applied=False)


# --- tts routes ---

@app.route("/zotero")
def zotero_feed():
    sort_by = request.args.get("sort", "newest")
    items = zotero.get_items(sort_by=sort_by)
    last_sync = settings_store.get("zotero_last_sync", "")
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
    item = zotero_store.by_key(key)
    if not item or not item.has_pdf:
        return "PDF not found", 404
    path = item.pdf_path
    if not os.path.isfile(path):
        return "PDF file missing on disk", 404
    return send_file(path, mimetype="application/pdf")


@app.route("/zotero/reveal/<key>", methods=["POST"])
def zotero_reveal(key):
    item = zotero_store.by_key(key)
    if not item or not item.has_pdf:
        return "", 204
    path = item.pdf_path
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
        tts_store.enqueue(link, title)
    tts_job = tts_store.by_link(link)
    return render_template("tts_button.html", tts_job=tts_job, link=link)


@app.route("/tts/retry", methods=["POST"])
def tts_retry():
    link = request.form.get("link", "")
    if link:
        tts_store.retry(link)
    tts_job = tts_store.by_link(link)
    return render_template("tts_button.html", tts_job=tts_job, link=link)


@app.route("/tts/status")
def tts_status():
    link = request.args.get("link", "")
    tts_job = tts_store.by_link(link)
    return render_template("tts_button.html", tts_job=tts_job, link=link)


@app.route("/tts/jobs")
def tts_jobs():
    jobs = tts_store.query()
    output_dir = settings_store.get("tts_output_dir", "data/tts_audio")
    batch_hour = settings_store.get("tts_batch_hour", "1")
    voice_samples = speech.voices()
    current_voice = settings_store.get("tts_voice", "")
    ctx = common_context()
    return render_template("tts_jobs.html", jobs=jobs, output_dir=output_dir,
                           batch_hour=batch_hour, voice_samples=voice_samples,
                           current_voice=current_voice, **ctx)


@app.route("/tts/settings", methods=["POST"])
def tts_settings():
    output_dir = request.form.get("output_dir", "").strip()
    batch_hour = request.form.get("batch_hour", "").strip()
    voice = request.form.get("voice", "").strip()
    if output_dir:
        settings_store.set("tts_output_dir", output_dir)
    if batch_hour:
        settings_store.set("tts_batch_hour", batch_hour)
    if voice and voice in speech.voices():
        settings_store.set("tts_voice", voice)
    return redirect(url_for("tts_jobs"))


@app.route("/tts/audio/<int:job_id>")
def tts_audio(job_id):
    job = tts_store.by_id(job_id)
    if not job or not job.is_done:
        return "Not found", 404
    path = job.output_path
    if not os.path.isfile(path):
        return "File not found", 404
    mime = "audio/mpeg" if path.endswith(".mp3") else "audio/wav"
    return send_file(path, mimetype=mime)


@app.route("/tts/delete/<int:job_id>", methods=["POST"])
def tts_delete(job_id):
    output_path = tts_store.delete(job_id)
    if output_path:
        try:
            os.remove(output_path)
        except OSError:
            pass
    return redirect(url_for("tts_jobs"))


@app.route("/tts/run-batch", methods=["POST"])
def tts_run_batch():
    speech.run()
    return redirect(url_for("tts_jobs"))


# --- youtube routes ---

YT_SETTINGS = ("yt_output_dir", "yt_remote", "yt_audio_format", "yt_max_attempts",
               "yt_cookies_browser", "yt_delete_after_upload")


@app.route("/yt/add", methods=["POST"])
def yt_add():
    """Called by the userscript. JSON only: a page on another origin cannot
    send ``application/json`` here without a CORS preflight, which this app
    never answers, so random sites cannot fill the queue."""
    if not request.is_json:
        return jsonify(error="expected JSON"), 415
    body = request.get_json(silent=True) or {}
    parsed = yt_store.parse(str(body.get("url", "")), str(body.get("kind", "video")))
    if not parsed:
        return jsonify(error="not a YouTube video or playlist URL"), 400
    key, url, kind = parsed
    job, created = yt_store.enqueue(key, url, kind, title=str(body.get("title", ""))[:300])
    if job.status != yt_store.DONE:
        yt_task.spawn()
    return jsonify(id=job.id, kind=kind, status=job.status, created=created)


@app.route("/yt")
def yt_jobs():
    current = {k: settings_store.get(k, "") for k in YT_SETTINGS}
    return render_template("yt_jobs.html", jobs=yt_store.query(), s=current,
                           methods=[m for m, _ in yt_task.methods()], **common_context())


@app.route("/yt/settings", methods=["POST"])
def yt_settings():
    for key in YT_SETTINGS:
        if key in request.form:
            settings_store.set(key, request.form[key].strip())
    return redirect(url_for("yt_jobs"))


@app.route("/yt/retry/<int:job_id>", methods=["POST"])
def yt_retry(job_id):
    yt_store.retry(job_id)
    yt_task.spawn()
    return redirect(url_for("yt_jobs"))


@app.route("/yt/delete/<int:job_id>", methods=["POST"])
def yt_delete(job_id):
    path = yt_store.delete(job_id)
    if path and request.form.get("with_file"):
        try:
            os.remove(path)
        except OSError:
            pass
    return redirect(url_for("yt_jobs"))


@app.route("/yt/run", methods=["POST"])
def yt_run():
    yt_task.spawn()
    return redirect(url_for("yt_jobs"))


with app.app_context():
    init_db()


if __name__ == "__main__":
    # Development only. `./cli.py serve` is what runs in the background.
    app.run(debug=True, port=5050)
