# rss

A personal reader. RSS articles, job postings and a Zotero mirror land in one
SQLite database; the database is the only thing the interfaces know about.

## Shape

```
core/        data layer, one module per content type
  conn.py      where the database is, how to open it
  schema.py    tables and forward-only migrations
  articles.py  RSS items
  jobs.py      job sources, postings, and the user's decisions
  library.py   Zotero mirror
  tts.py       text-to-speech queue
  settings.py  key/value config
scrapers/    job board scrapers, one class per site
scoring/     job posting analysers
tasks/       what the scheduler runs; each does one job and exits
templates/   Jinja templates, one per page or fragment
main.py      the Flask reader
cli.py       the entry point cron calls, and `serve`
deploy/      the launchd job that keeps the reader up
```

Flask, Jinja and SQLite, nothing else. Writing happens in `cli.py`; the reader
only ever reads what those commands wrote, so the two never contend for more
than SQLite's WAL already handles.

## Updating the data

```sh
uv run ./cli.py rss       # fetch feeds
uv run ./cli.py jobs      # scrape boards, then analyse and translate
uv run ./cli.py zotero    # sync the library mirror
uv run ./cli.py tts       # drain the speech queue
uv run ./cli.py analyse   # analyse and translate postings the model has not seen
uv run ./cli.py all       # rss, jobs, zotero
uv run ./cli.py auto      # whatever is due right now
uv run ./cli.py status    # what is in the database right now
```

### Keeping it fresh

`deploy/local.rss.refresh.plist` fires `auto` every hour. Nothing else needs
scheduling, because `auto` works out what is due:

| | When it runs |
|---|---|
| feeds | per feed, an hour after that feed was last fetched |
| job sources | per source, `refresh_interval` after its last scrape (4h default) |
| zotero | when the mirror is more than 20 hours old |
| speech | on the hour named by the `tts_batch_hour` setting |

So the hourly tick is cheap when nothing is stale, and a laptop that was asleep
at the top of the hour gets one catch-up run on wake — which cron would skip.

```sh
cp deploy/local.rss.refresh.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/local.rss.refresh.plist
launchctl start local.rss.refresh      # run one tick now, without waiting
```

It logs to `data/refresh.log`. The plist sets `PATH` explicitly: launchd hands a
job a bare one, and `auto` shells out to `pi`, `q3-tts` and `ffmpeg`.

## Reading it

```sh
uv run ./cli.py serve       # waitress on http://127.0.0.1:5050
uv run python main.py       # dev server instead: reloader and tracebacks
```

`serve` binds to loopback only. It is a personal reader, not a host on the
network; put it behind something that does TLS and auth before changing `--host`.

### Keeping it up

`deploy/local.rss.plist` runs `serve` under launchd: started at login, restarted
if it dies, logging to `data/serve.log`. An idle server costs one sleeping
process (~50 MB, 0% CPU). It never fetches anything; see *Keeping it fresh*
above for the job that does.

```sh
cp deploy/local.rss.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/local.rss.plist    # start now, and at login
launchctl unload ~/Library/LaunchAgents/local.rss.plist  # stop, and stop starting
```

Both plists hardcode the project path. Edit them if the checkout moves.

## Analysing job postings

One model call per posting answers four things at once: what language the
advertisement is in, whether that means it should be translated, how well the
role fits, and why. Postings flagged as not English get a second call that
translates the title and body together.

Pick an analyser with the `analyser` setting:

| Value | What it uses |
|---|---|
| `claude_cli` | the local `claude` CLI and its existing authentication, no API key |
| `pi_cli` | the local `pi` CLI |
| `api` | the Claude API with structured outputs (`uv sync --extra api`) |
| `none` | no model calls; keyword scores stay the only ranking |

The CLI analysers run a full agent turn, so replies arrive wrapped in
commentary and occasionally in malformed JSON. The parser picks the embedded
object that best matches the expected shape and rejects incomplete ones, which
leaves the posting queued for the next run. The `api` analyser avoids all of
that with a JSON schema, at the cost of needing a credential.

The metrics scored are defined in `scoring/base.py`. Adding one there flows
through the prompt, the stored JSON and the view without further changes.

## Adding a job board

Write a scraper in `scrapers/`, register it, then add a source through
`/job-source/new` or `core.jobs.create_source`. See the docstring in
`scrapers/base.py`. `scripts/seed_job_feeds.py` seeds the Swiss university
sources and is safe to re-run; sources upsert on their URL.

The `browser` and `unil` scrapers drive a real browser and need the extra:

```sh
uv sync --extra browser
```

## YouTube to the music server

`deploy/yt-send.user.js` is a Tampermonkey script that puts buttons in the
corner of YouTube watch, shorts and playlist pages. A click posts the page to
`/yt/add`; a video inside a playlist gets both a "song" and a "playlist" button.
The server queues it and spawns `./cli.py yt`, which downloads the audio with
yt-dlp (trying several player clients, then browser cookies if
`yt_cookies_browser` is set) and copies it with scp to `yt_remote`
(`host:/path`, any ssh alias with key login). Failures back off and retry on
the hourly `auto` tick; after `yt_max_attempts` the row is marked failed and the
header's YouTube link turns red. Settings and the queue live at `/yt`.

## X accounts

X has no usable RSS, so a self-hosted [RSSHub](https://github.com/DIYgod/RSSHub)
turns accounts into feeds, and the reader fetches them like any other. It lives
in a sibling checkout, `../rsshub` (needs Node 26), and listens on
`127.0.0.1:1200` only:

```sh
cd ../rsshub && npx pnpm install && npx pnpm run build
cp deploy/local.rsshub.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/local.rsshub.plist   # logs to data/rsshub.log
```

Subscribe with `uv run scripts/add_x_feeds.py handle1 handle2`. That files each
account in the "X" group with its posts and the replies it writes. Posts work
logged out; replies need `TWITTER_AUTH_TOKEN` in `../rsshub/.env`, which is the
`auth_token` cookie of a logged-in x.com session. Use a throwaway account,
since X locks accounts it sees scraping. After editing `.env`, run
`launchctl kickstart -k gui/$(id -u)/local.rsshub`. `--no-replies` subscribes to
posts only. Replies *other* people leave under those posts are not covered.

## TODO

### Short-term
- arxiv filtering by keyword and topic
- write the YouTube watch log to the database instead of stdout

### Longer-term
- flashcards from saved articles
- recommendations over the Zotero library
- search
