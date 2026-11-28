"""Drain the YouTube queue: download audio locally, then push it to the music server.

Each attempt walks through a list of download methods (different YouTube
player clients, then browser cookies if configured) and stops at the first
that works. A failed attempt is retried on a later run with exponential
backoff; after ``yt_max_attempts`` the row is marked failed for the user.

The upload target is ``yt_remote`` in settings, an scp-style ``host:/path``
where ``host`` is anything ``ssh`` resolves (e.g. a ``~/.ssh/config`` alias).
Leave it empty to keep files local only.

Only one runner at a time: the server spawns one per submission, the hourly
tick spawns another, and whichever loses the lock exits immediately.
"""

from __future__ import annotations

import fcntl
import json
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

from core import settings
from core import youtube as yt
from core.conn import PROJECT_ROOT

DEFAULT_OUTPUT_DIR = "data/youtube"
DEFAULT_SUBDIR = "YouTube"
LOCK_PATH = PROJECT_ROOT / "data" / "youtube.lock"
LOG_PATH = PROJECT_ROOT / "data" / "youtube.log"
DOWNLOAD_TIMEOUT = 30 * 60
BACKOFF_BASE = 20 * 60  # 20 min, 40 min, 80 min, ...

YTDLP = [sys.executable, "-m", "yt_dlp"]


def _resolve(path_str: str) -> Path:
    path = Path(path_str).expanduser()
    return path if path.is_absolute() else PROJECT_ROOT / path


def _int_setting(key: str, default: int) -> int:
    try:
        return int(settings.get(key, str(default)))
    except ValueError:
        return default


def _safe(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip(" .") or DEFAULT_SUBDIR


def methods() -> list[tuple[str, list[str]]]:
    """Download strategies, cheapest first."""
    found = [
        ("default", []),
        ("tv-client", ["--extractor-args", "youtube:player_client=tv,web_safari"]),
        ("mweb-client", ["--extractor-args", "youtube:player_client=mweb"]),
    ]
    browser = settings.get("yt_cookies_browser", "").strip()
    if browser:
        found.append((f"cookies:{browser}", ["--cookies-from-browser", browser]))
    return found


def _fail(job: yt.YtJob, message: str, back: str | None = None) -> None:
    attempts = job.attempts + 1
    if attempts >= _int_setting("yt_max_attempts", 4):
        yt.update(job.id, status=yt.FAILED, attempts=attempts, error_message=message)
    else:
        if back is None:
            back = yt.DOWNLOADED if job.local_path else yt.PENDING
        yt.update(job.id, status=back, attempts=attempts, error_message=message,
                  next_attempt_at=time.time() + BACKOFF_BASE * 2 ** (attempts - 1))


def _adopt(video: yt.YtJob, playlist_title: str) -> None:
    """A song first sent on its own, now part of a playlist: move it into the
    playlist's folder so the album is complete. If it was already uploaded,
    send it again into the playlist's folder on the remote."""
    fields: dict = {"playlist_title": playlist_title}
    src = Path(video.local_path) if video.local_path else None
    if src and src.is_file():
        dest_dir = src.parent.parent / _safe(playlist_title)
        dest_dir.mkdir(parents=True, exist_ok=True)
        fields["local_path"] = str(src.rename(dest_dir / src.name))
        if video.remote_path:
            fields.update(status=yt.DOWNLOADED, remote_path="", attempts=0, next_attempt_at=0)
    elif video.status == yt.DONE:
        # file gone (e.g. deleted after upload): fetch it again into the playlist
        fields.update(status=yt.PENDING, local_path="", remote_path="", attempts=0,
                      next_attempt_at=0)
    yt.update(video.id, **fields)


def expand_playlist(job: yt.YtJob) -> None:
    result = subprocess.run(
        [*YTDLP, "--flat-playlist", "-J", "--", job.url],
        capture_output=True, text=True, timeout=300,
    )
    if result.returncode != 0:
        _fail(job, f"playlist: {result.stderr[-1500:]}")
        return
    data = json.loads(result.stdout)
    title = data.get("title") or job.title or DEFAULT_SUBDIR
    added = 0
    for entry in data.get("entries") or []:
        parsed = yt.parse(f"https://www.youtube.com/watch?v={entry.get('id', '')}")
        if parsed:
            video, created = yt.enqueue(parsed[0], parsed[1], title=entry.get("title") or "",
                                        playlist_title=title)
            if not created and not video.playlist_title:
                _adopt(video, title)
            added += created
    yt.update(job.id, status=yt.DONE, title=title, attempts=0, error_message="",
              method=f"expanded {added} new")


def _album_tags(job: yt.YtJob) -> list[str]:
    """Tag a lone video into the single ``YouTube`` album.

    Navidrome groups albums by album name *and* album artist, so both are set;
    album alone would still split the folder into one album per channel. The
    ``meta_`` fields win over whatever album YouTube Music reports. Playlist
    downloads are left alone: those are real albums, and Picard tags them.
    ``%(none|YouTube)s`` is a template, because a bare word would be read as a
    field name.
    """
    if job.playlist_title:
        return []
    value = f"%(none|{DEFAULT_SUBDIR})s"
    return ["--parse-metadata", f"{value}:%(meta_album)s",
            "--parse-metadata", f"{value}:%(meta_album_artist)s"]


def download(job: yt.YtJob) -> None:
    yt.update(job.id, status=yt.DOWNLOADING)
    out_dir = _resolve(settings.get("yt_output_dir", DEFAULT_OUTPUT_DIR))
    out_dir = out_dir / _safe(job.playlist_title or DEFAULT_SUBDIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    fmt = settings.get("yt_audio_format", "mp3") or "mp3"

    errors = []
    for name, extra in methods():
        cmd = [*YTDLP, *extra, *_album_tags(job),
               "-f", "bestaudio/best", "-x", "--audio-format", fmt, "--audio-quality", "0",
               "--embed-metadata", "--embed-thumbnail", "--no-playlist", "--no-simulate",
               "-o", str(out_dir / "%(title)s [%(id)s].%(ext)s"),
               "--print", "after_move:%(title)s\t%(filepath)s",
               "--", job.url]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=DOWNLOAD_TIMEOUT)
        except subprocess.TimeoutExpired:
            errors.append(f"[{name}] timed out")
            continue
        line = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
        if result.returncode == 0 and "\t" in line:
            title, path = line.split("\t", 1)
            if Path(path).is_file():
                yt.update(job.id, status=yt.DOWNLOADED, title=title, local_path=path,
                          method=name, attempts=0, next_attempt_at=0, error_message="")
                return
        errors.append(f"[{name}] {result.stderr.strip()[-600:] or 'no output file'}")
    _fail(job, "\n".join(errors))


def upload(job: yt.YtJob) -> None:
    remote = settings.get("yt_remote", "").strip()
    if not remote:
        yt.update(job.id, status=yt.DONE, error_message="")
        return
    if ":" not in remote:
        _fail(job, f"yt_remote must look like host:/path, got {remote!r}")
        return
    if not Path(job.local_path).is_file():
        yt.update(job.id, status=yt.PENDING, local_path="", attempts=0,
                  error_message=f"local file vanished, re-downloading: {job.local_path}")
        return

    yt.update(job.id, status=yt.UPLOADING)
    host, base = remote.split(":", 1)
    target_dir = f"{base.rstrip('/')}/{_safe(job.playlist_title or DEFAULT_SUBDIR)}"
    filename = Path(job.local_path).name
    try:
        mk = subprocess.run(["ssh", "-o", "BatchMode=yes", host,
                             f"mkdir -p -- {shlex.quote(target_dir)}"],
                            capture_output=True, text=True, timeout=60)
        if mk.returncode != 0:
            _fail(job, f"ssh mkdir: {mk.stderr[-800:]}")
            return
        cp = subprocess.run(["scp", "-B", "-p", job.local_path, f"{host}:{target_dir}/"],
                            capture_output=True, text=True, timeout=DOWNLOAD_TIMEOUT)
    except subprocess.TimeoutExpired:
        _fail(job, "upload timed out")
        return
    if cp.returncode != 0:
        _fail(job, f"scp: {cp.stderr[-800:]}")
        return
    yt.update(job.id, status=yt.DONE, remote_path=f"{host}:{target_dir}/{filename}",
              attempts=0, error_message="")
    if settings.get("yt_delete_after_upload", "") == "1":
        Path(job.local_path).unlink(missing_ok=True)


def run() -> dict:
    LOCK_PATH.parent.mkdir(exist_ok=True)
    with open(LOCK_PATH, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"skipped": "another runner is active"}

        yt.recover_interrupted()
        counts = {"done": 0, "failed": 0}
        while job := yt.next_due():
            try:
                if job.kind == yt.PLAYLIST:
                    expand_playlist(job)
                elif job.status == yt.PENDING:
                    download(job)
                else:
                    upload(job)
            except Exception as e:  # one bad row must not wedge the queue
                _fail(job, f"{type(e).__name__}: {e}"[:800])
            status = yt.by_id(job.id).status
            if status == yt.DONE:
                counts["done"] += 1
            elif status == yt.FAILED:
                counts["failed"] += 1
        return counts


def spawn() -> None:
    """Start a detached runner so a submission is picked up right away.

    No thread in the server: the runner is its own process and outlives the
    request. If one is already running, the new one exits on the lock.
    """
    LOG_PATH.parent.mkdir(exist_ok=True)
    with open(LOG_PATH, "a") as log:
        subprocess.Popen([sys.executable, str(PROJECT_ROOT / "cli.py"), "yt"],
                         cwd=PROJECT_ROOT, stdout=log, stderr=log,
                         stdin=subprocess.DEVNULL, start_new_session=True)
