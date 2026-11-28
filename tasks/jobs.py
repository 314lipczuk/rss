"""Scrape job boards and score what comes back."""

from __future__ import annotations

from core import jobs, settings
from scoring import DEFAULT_ANALYZER, get_analyzer
from scrapers import get_scraper
import extract


def scrape_source(source_id: int, force: bool = False) -> int:
    """Scrape one source. Returns postings stored, -1 on error."""
    if not force and not jobs.source_needs_refresh(source_id):
        return 0
    source = jobs.get_source(source_id)
    if not source or not source.enabled:
        return 0
    try:
        scraper = get_scraper(source.scraper_type)
        ads = scraper.fetch(source.url, source.config)
    except Exception as e:
        print(f"  ! {source.url}: {e}")
        return -1
    stored = jobs.upsert(source_id, ads, keywords=source.keywords)
    jobs.mark_source_fetched(source_id)
    return stored


def scrape(force: bool = False) -> dict:
    stored = errors = 0
    for source in jobs.all_sources(enabled_only=True):
        n = scrape_source(source.id, force=force)
        if n < 0:
            errors += 1
        else:
            stored += n
    return {"stored": stored, "errors": errors}


def _analyzer():
    """The configured analyser, or None when analysis is switched off."""
    name = settings.get("analyser", DEFAULT_ANALYZER)
    if name == "none":
        return None
    try:
        return get_analyzer(name)
    except ValueError as e:
        print(f"  ! {e}")
        return None


def analyse(limit: int | None = None) -> dict:
    """Run the analyser over postings it has not seen.

    One call per posting yields the fit score, the summary, the per-metric
    scores and the language. Skipped when no user profile is set, since there
    is nothing to judge fit against.
    """
    profile = settings.get("user_profile", "")
    if not profile:
        return {"analysed": 0, "skipped": "no user_profile set"}
    analyzer = _analyzer()
    if analyzer is None:
        return {"analysed": 0, "skipped": "analyser is off"}

    analysed = failed = 0
    for posting in jobs.unanalysed(limit=limit):
        description = posting.description or extract.text(posting.link)
        result = analyzer.analyse(posting.title, description, profile)
        if not result.ok:
            # Leave the posting unanalysed so the next run retries it, but keep
            # the text we already paid to fetch.
            jobs.set_description(posting.id, description)
            print(f"  ! {posting.title[:50]}: {result.error}")
            failed += 1
            continue
        jobs.set_analysis(posting.id, result, description)
        analysed += 1
    return {"analysed": analysed, "failed": failed}


def translate(limit: int | None = None) -> dict:
    """Translate the postings the analyser flagged as not being in English."""
    analyzer = _analyzer()
    if analyzer is None:
        return {"translated": 0, "skipped": "analyser is off"}

    translated = failed = 0
    for posting in jobs.untranslated(limit=limit):
        title, body = analyzer.translate(posting.title, posting.description)
        if not title:
            print(f"  ! {posting.title[:50]}: translation failed")
            failed += 1
            continue
        jobs.set_translation(posting.id, title, body)
        translated += 1
    return {"translated": translated, "failed": failed}


def prepare(posting_id: int) -> str:
    """Get a posting ready to act on.

    Pulls the full ad text if it is not stored yet and flags the posting as
    one being worked on, so it stays visible and reads differently in the feed.
    Returns the ad text.
    """
    posting = jobs.by_id(posting_id)
    if not posting:
        return ""
    description = posting.description or extract.text(posting.link)
    jobs.set_score(posting.id, posting.llm_score, posting.llm_summary, description)
    jobs.set_status(posting.name_hash, jobs.PREPARING, title=posting.title, note=description)
    return description


def run(force: bool = False, do_analyse: bool = True) -> dict:
    """Scrape every source, then analyse and translate what came back."""
    result = scrape(force=force)
    if do_analyse:
        result.update(analyse())
        result.update(translate())
    return result
