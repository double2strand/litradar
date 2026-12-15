"""Fetch, rank, summarise, and write one digest."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

from litradar.config import Settings
from litradar.emailer import send_email
from litradar.fulltext import FullText, enrich_metadata, fetch_fulltext, select_highlights
from litradar.http import HttpClient
from litradar.llm import LLM, build_llm
from litradar.models import Paper
from litradar.rank import ScoredPaper, dedupe, rank_papers, select_top
from litradar.render import digest_subject, render_html, render_markdown, render_text
from litradar.site import publish_site
from litradar.sources.base import Source
from litradar.sources.biorxiv import BiorxivSource
from litradar.sources.journals import JournalSource
from litradar.sources.pubmed import PubmedSource
from litradar.state import SeenStore
from litradar.summarize import summarize
from litradar.taxonomy import Classifier

logger = logging.getLogger(__name__)

FullTextFetcher = Callable[[Paper], FullText]


@dataclass
class DigestResult:
    anchor: date
    start: date
    end: date
    fetched: int = 0
    fresh: int = 0
    picked: list[ScoredPaper] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    markdown_path: str | None = None
    html_path: str | None = None
    emailed: bool = False
    summary_mode: str = "extractive"
    all_sources_failed: bool = False
    dry_run: bool = False


def london_today(timezone_name: str) -> date:
    try:
        zone = ZoneInfo(timezone_name)
    except Exception as exc:  # zoneinfo.ZoneInfoNotFoundError and bad names
        raise ValueError(f"Unknown timezone {timezone_name!r}") from exc
    return datetime.now(zone).date()


def date_window(settings: Settings, anchor: date | None, lookback_days: int | None) -> tuple[date, date]:
    end = anchor or london_today(settings.timezone)
    days = settings.lookback_days if lookback_days is None else lookback_days
    if days < 1:
        raise ValueError("lookback days must be at least 1")
    return end - timedelta(days=days), end


def build_sources(settings: Settings, http: HttpClient) -> list[Source]:
    sources: list[Source] = []
    if settings.biorxiv_enabled:
        sources.append(
            BiorxivSource(http, servers=settings.biorxiv_servers, max_papers=settings.biorxiv_max_papers)
        )
    if settings.pubmed_enabled:
        sources.append(
            PubmedSource(
                http,
                interests=settings.enabled_interests(),
                custom_keywords=settings.custom_keywords,
                authors=settings.must_include_authors,
                retmax=settings.pubmed_retmax,
                email=settings.polite_email,
                api_key=settings.ncbi_api_key,
            )
        )
    if any(journal.enabled for journal in settings.journals):
        sources.append(JournalSource(http, settings.journals, mailto=settings.polite_email))
    return sources


def run_digest(
    settings: Settings,
    *,
    anchor: date | None = None,
    lookback_days: int | None = None,
    dry_run: bool = False,
    update_state: bool | None = None,
    fulltext: bool = True,
    write: bool = True,
    send: bool | None = None,
    sources: list[Source] | None = None,
    http: HttpClient | None = None,
    llm: LLM | None = None,
    use_llm: bool = True,
    fulltext_fetcher: FullTextFetcher | None = None,
) -> DigestResult:
    """Build one digest.

    A failing source is recorded and the rest of the digest continues. Set
    `dry_run` to skip email and, by default, the seen-paper update.
    """
    if update_state is None:
        update_state = not dry_run
    if send is None:
        send = not dry_run
    start, end = date_window(settings, anchor, lookback_days)
    result = DigestResult(anchor=end, start=start, end=end, dry_run=dry_run)
    active_sources = sources if sources is not None else build_sources(settings, _require_http(http))
    if not active_sources:
        result.warnings.append("No sources are enabled in config.yaml.")
        result.all_sources_failed = True
        return result

    papers: list[Paper] = []
    failures = 0
    for source in active_sources:
        try:
            fetched = source.fetch(start, end)
        except Exception as exc:  # one source must not kill the digest
            failures += 1
            message = str(exc).strip() or exc.__class__.__name__
            result.warnings.append(f"{source.name}: {message}")
            logger.error("source %s failed: %s", source.name, message)
            continue
        papers.extend(fetched.papers)
        for warning in fetched.warnings:
            result.warnings.append(warning)
            logger.warning("%s", warning)
    result.fetched = len(papers)
    result.all_sources_failed = failures == len(active_sources)

    merged = dedupe(papers)
    store = SeenStore(settings.state_path, retention_days=settings.retention_days)
    fresh = [paper for paper in merged if not store.seen(paper)]
    result.fresh = len(fresh)
    classifier = Classifier(settings.interests)
    ranked = rank_papers(fresh, classifier, settings, anchor=end)
    shortlist = _shortlist(ranked, settings)

    if http is not None and shortlist:
        for item in shortlist:
            try:
                enrich_metadata(http, item.paper, mailto=settings.polite_email)
            except Exception as exc:
                result.warnings.append(f"metadata {item.paper.doi or item.paper.title[:60]}: {exc}")
        ranked = rank_papers([item.paper for item in shortlist], classifier, settings, anchor=end)
        shortlist = _shortlist(ranked, settings)

    picked = select_top(ranked, settings.top_n)
    active_llm = llm
    if use_llm and active_llm is None and http is not None:
        active_llm = build_llm(http)

    for item in picked:
        if fulltext:
            loaded = _load_fulltext(item.paper, http, fulltext_fetcher)
            item.fulltext_status = loaded.status
            item.fulltext_note = loaded.note
            item.highlights = select_highlights(
                loaded.sections,
                settings.enabled_interests(),
                classifier,
            )
        else:
            item.fulltext_status = "abstract"
            item.fulltext_note = "Preview only: full text was not fetched."
        summarize(item, settings, active_llm if fulltext else None)
    result.picked = picked
    modes = []
    for item in picked:
        if item.summary_mode not in modes:
            modes.append(item.summary_mode)
    result.summary_mode = ", ".join(modes) if modes else ("extractive" if active_llm is None else active_llm.label)

    if write and (picked or settings.email_when_empty or result.warnings):
        _write_outputs(settings, result)

    if send and (picked or settings.email_when_empty):
        subject = digest_subject(end, len(picked))
        html, text = _render_pair(result)
        result.emailed = send_email(subject=subject, html=html, text=text, dry_run=False)

    if update_state and picked:
        store.mark([item.paper for item in picked], digest_date=end)
        store.save()
        logger.info("marked %s papers seen in %s", len(picked), settings.state_path)
    return result


def _shortlist(ranked: list[ScoredPaper], settings: Settings) -> list[ScoredPaper]:
    limit = max(settings.shortlist, settings.top_n)
    chosen = ranked[:limit]
    chosen_ids = {id(item.paper) for item in chosen}
    for item in ranked[limit:]:
        if item.author_hit and id(item.paper) not in chosen_ids:
            chosen.append(item)
            chosen_ids.add(id(item.paper))
    return chosen


def _load_fulltext(paper: Paper, http: HttpClient | None, fetcher: FullTextFetcher | None) -> FullText:
    try:
        if fetcher is not None:
            return fetcher(paper)
        if http is not None:
            return fetch_fulltext(http, paper)
    except Exception as exc:
        logger.warning("full text failed for %s: %s", paper.title, exc)
        return FullText(
            status="abstract",
            note=(
                f"Full text lookup failed ({exc}). The summary is based on the abstract only; "
                "methods, figures, and tables were not read."
            ),
            base_url=paper.url,
        )
    return FullText(
        status="abstract",
        note="Full text was not fetched. The summary is based on the abstract only.",
        base_url=paper.url,
    )


def _write_outputs(settings: Settings, result: DigestResult) -> None:
    html, _text = _render_pair(result)
    markdown = render_markdown_for(result)
    settings.digest_dir.mkdir(parents=True, exist_ok=True)
    stem = result.anchor.isoformat()
    markdown_path = settings.digest_dir / f"{stem}.md"
    html_path = settings.digest_dir / f"{stem}.html"
    markdown_path.write_text(markdown, encoding="utf-8")
    html_path.write_text(html, encoding="utf-8")
    publish_site(settings, anchor=result.anchor, digest_html=html, digest_name=html_path.name)
    result.markdown_path = str(markdown_path)
    result.html_path = str(html_path)


def _render_pair(result: DigestResult) -> tuple[str, str]:
    kwargs = dict(
        anchor=result.anchor,
        start=result.start,
        end=result.end,
        picked=result.picked,
        warnings=result.warnings,
        summary_mode=result.summary_mode,
        dry_run=result.dry_run,
    )
    return render_html(**kwargs), render_text(**kwargs)


def _require_http(http: HttpClient | None) -> HttpClient:
    if http is None:
        raise RuntimeError("an HTTP client is required to build live sources")
    return http


def render_markdown_for(result: DigestResult) -> str:
    return render_markdown(
        anchor=result.anchor,
        start=result.start,
        end=result.end,
        picked=result.picked,
        warnings=result.warnings,
        summary_mode=result.summary_mode,
        dry_run=result.dry_run,
    )
