"""Journal RSS / RDF feeds."""

from __future__ import annotations

from datetime import date

import feedparser

from litradar.http import HttpClient, HttpError
from litradar.models import Paper
from litradar.sources.base import in_window, skip_non_research
from litradar.textutil import normalize_doi, parse_date, strip_markup, usable_abstract


def fetch_feed(
    http: HttpClient,
    *,
    journal_id: str,
    journal_name: str,
    url: str,
    start: date,
    end: date,
) -> list[Paper]:
    try:
        response = http.get(url, headers={"Accept": "application/rss+xml, application/xml, text/xml, */*"})
    except HttpError as exc:
        raise RuntimeError(str(exc)) from exc
    if response.status_code != 200:
        snippet = " ".join(response.text.split())[:160]
        raise RuntimeError(f"HTTP {response.status_code} from {url}: {snippet}")
    parsed = feedparser.parse(response.text)
    if getattr(parsed, "bozo", False) and not parsed.entries:
        raise RuntimeError(f"could not parse feed {url}: {getattr(parsed, 'bozo_exception', 'unknown error')}")
    papers: list[Paper] = []
    for entry in parsed.entries:
        paper = _paper_from_entry(entry, journal_id=journal_id, journal_name=journal_name)
        if paper is None:
            continue
        if skip_non_research(paper.title, paper.article_type):
            continue
        if not in_window(paper.published, start, end):
            continue
        papers.append(paper)
    return papers


def _paper_from_entry(entry: feedparser.FeedParserDict, *, journal_id: str, journal_name: str) -> Paper | None:
    title = strip_markup(str(entry.get("title") or ""))
    if not title:
        return None
    doi = normalize_doi(
        str(entry.get("prism_doi") or entry.get("dc_identifier") or entry.get("doi") or "")
    )
    authors = []
    for author in entry.get("authors") or []:
        name = ""
        if isinstance(author, dict):
            name = str(author.get("name") or "").strip()
        else:
            name = str(author).strip()
        if name and name not in authors:
            authors.append(name)
    if not authors and entry.get("author"):
        authors = [str(entry.get("author")).strip()]
    link = str(entry.get("link") or "").strip()
    url = f"https://doi.org/{doi}" if doi else link
    abstract = ""
    content = entry.get("content") or []
    if content and isinstance(content, list):
        abstract = usable_abstract(str(content[0].get("value") or ""))
    if not abstract:
        abstract = usable_abstract(str(entry.get("summary") or entry.get("description") or ""))
    published = _entry_date(entry)
    article_type = str(entry.get("prism_section") or entry.get("prism_type") or "").strip() or None
    journal = str(entry.get("prism_publicationname") or journal_name).strip() or journal_name
    return Paper(
        title=title,
        abstract=abstract,
        authors=authors,
        source=journal_id,
        url=url or (f"https://doi.org/{doi}" if doi else ""),
        doi=doi,
        journal=journal,
        published=published,
        article_type=article_type,
    )


def _entry_date(entry: feedparser.FeedParserDict) -> date | None:
    for key in ("published_parsed", "updated_parsed", "prism_coverdate_parsed"):
        parsed = entry.get(key)
        if parsed:
            try:
                return date(parsed.tm_year, parsed.tm_mon, parsed.tm_mday)
            except (AttributeError, TypeError, ValueError):
                continue
    for key in ("prism_coverdate", "prism_publicationdate", "published", "updated", "dc_date"):
        if entry.get(key):
            parsed = parse_date(str(entry.get(key)))
            if parsed:
                return parsed
    return None
