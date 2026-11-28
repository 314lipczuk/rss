#!/usr/bin/env python3
"""Command line entry points. Everything the app does on a schedule lives here.

There is no background thread and no daemon: each command runs once, updates
the database and exits, so the scheduler can be cron. A reasonable crontab::

    0  * * * * cd /path/to/rss && uv run ./cli.py rss
    15 */4 * * * cd /path/to/rss && uv run ./cli.py jobs
    30 3 * * * cd /path/to/rss && uv run ./cli.py zotero
    0  1 * * * cd /path/to/rss && uv run ./cli.py tts

``auto`` is what the scheduler actually calls: fired hourly, it runs whatever
is due and nothing else. ``serve`` is the other long-lived one; it stays up and
serves the reader, but it only ever reads what the commands above wrote.
"""

from __future__ import annotations

import argparse
import time

from core import articles, feeds, jobs, library, settings, tts, youtube
from core.schema import init_db
from tasks import jobs as job_tasks
from tasks import rss, speech, zotero_sync
from tasks import youtube as yt_task


def _report(name: str, result: dict, started: float) -> None:
    body = ", ".join(f"{k}={v}" for k, v in result.items())
    print(f"[{name}] {body} ({time.time() - started:.1f}s)")


def cmd_rss(args) -> int:
    started = time.time()
    _report("rss", rss.run(force=args.force), started)
    return 0


def cmd_jobs(args) -> int:
    started = time.time()
    _report("jobs", job_tasks.run(force=args.force, do_analyse=not args.no_analyse), started)
    return 0


def cmd_analyse(args) -> int:
    started = time.time()
    _report("analyse", job_tasks.analyse(limit=args.limit), started)
    _report("translate", job_tasks.translate(limit=args.limit), started)
    return 0


def cmd_zotero(args) -> int:
    started = time.time()
    _report("zotero", zotero_sync.run(), started)
    return 0


def cmd_tts(args) -> int:
    started = time.time()
    _report("tts", speech.run(), started)
    return 0


def cmd_yt(args) -> int:
    started = time.time()
    _report("yt", yt_task.run(), started)
    return 0


def cmd_all(args) -> int:
    for fn, name in ((cmd_rss, "rss"), (cmd_jobs, "jobs"), (cmd_zotero, "zotero")):
        try:
            fn(args)
        except Exception as e:
            print(f"[{name}] failed: {e}")
    return 0


#: Zotero has no staleness check of its own, so `auto` gives it one. Under a
#: full day, so an hourly tick never skips a day by drifting a few minutes.
ZOTERO_INTERVAL = 20 * 3600


def cmd_auto(args) -> int:
    """One scheduled tick, meant to be fired every hour.

    Each piece decides for itself whether it is due, so firing this hourly does
    not over-fetch: feeds carry a one-hour interval and job sources a four-hour
    one, both checked per source. Zotero and speech are the two that cannot
    judge for themselves, so they are gated here.
    """
    started = time.time()
    _report("rss", rss.run(), started)
    _report("jobs", job_tasks.run(), started)

    last_sync = settings.get("zotero_last_sync", "")
    try:
        age = time.time() - float(last_sync)
    except ValueError:
        age = ZOTERO_INTERVAL
    if age >= ZOTERO_INTERVAL:
        _report("zotero", zotero_sync.run(), started)

    # `tts_batch_hour` is the setting the reader already exposes; synthesis is
    # slow and noisy, so it runs on the one hour the user picked.
    try:
        batch_hour = int(settings.get("tts_batch_hour", "1"))
    except ValueError:
        batch_hour = 1
    if time.localtime().tm_hour == batch_hour:
        _report("tts", speech.run(), started)

    # Submissions spawn their own runner; this only picks up retries whose
    # backoff has expired, and anything a crashed runner left behind.
    _report("yt", yt_task.run(), started)
    return 0


def cmd_serve(args) -> int:
    """Serve the reader with waitress. No reloader, no debugger, no threads
    beyond the request pool, so an idle server costs nothing."""
    from waitress import serve

    from main import app

    print(f"reader on http://127.0.0.1:{args.port}")
    serve(app, host=args.host, port=args.port, threads=args.threads)
    return 0


def cmd_status(args) -> int:
    print(f"articles     : {len(articles.query(limit=100000))} visible")
    print(f"feeds        : {len(feeds.all_feeds(include_manual=False))}")
    print(f"job sources  : {len(jobs.all_sources())}")
    print(f"job postings : {len(jobs.query())} visible, "
          f"{len(jobs.statuses(jobs.DISMISSED))} dismissed, "
          f"{len(jobs.statuses(jobs.APPLIED))} applied")
    print(f"             : {len(jobs.unanalysed())} unanalysed, "
          f"{len(jobs.untranslated())} awaiting translation")
    print(f"zotero items : {len(library.query(limit=100000))}")
    print(f"tts queue    : {len(tts.pending())} pending")
    print(f"yt failed    : {youtube.failed_count()}")
    for key, value in sorted(settings.all().items()):
        print(f"  {key:18s}= {value[:60]}")
    return 0


COMMANDS = {
    "rss": (cmd_rss, "fetch RSS/Atom feeds"),
    "jobs": (cmd_jobs, "scrape job boards, then analyse and translate new postings"),
    "analyse": (cmd_analyse, "analyse postings the model has not seen, then translate them"),
    "zotero": (cmd_zotero, "sync the Zotero library mirror"),
    "tts": (cmd_tts, "drain the text-to-speech queue"),
    "yt": (cmd_yt, "download queued YouTube audio and upload it to the music server"),
    "all": (cmd_all, "rss, then jobs, then zotero"),
    "auto": (cmd_auto, "one scheduled tick: whatever is due right now"),
    "serve": (cmd_serve, "serve the reader over HTTP"),
    "status": (cmd_status, "print what is in the database"),
}


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="cli.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, (fn, help_text) in COMMANDS.items():
        sub = subparsers.add_parser(name, help=help_text)
        sub.set_defaults(fn=fn, force=False, no_analyse=False, limit=None)
        if name in ("rss", "jobs", "all"):
            sub.add_argument("--force", action="store_true",
                             help="refresh even if the source is not stale yet")
        if name == "jobs":
            sub.add_argument("--no-analyse", action="store_true", help="scrape only")
        if name == "analyse":
            sub.add_argument("--limit", type=int, help="handle at most this many postings")
        if name == "serve":
            sub.add_argument("--host", default="127.0.0.1", help="interface to bind")
            sub.add_argument("--port", type=int, default=5050, help="port to bind")
            sub.add_argument("--threads", type=int, default=4, help="request worker threads")

    args = parser.parse_args()
    init_db()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
