"""Crossref works API, used when a journal RSS feed fails and to fill abstracts."""

from __future__ import annotations

from datetime import date
from urllib.parse import quote

from litradar.http import HttpClient, HttpError
from litradar.models import Paper
from litradar.sources.base import in_window, skip_non_research
from litradar.textutil import normalize_doi, parse_date, strip_markup, usable_abstract

CROSSREF = "https://api.crossref.org"


def fetch_journal(
    http: HttpClient,
    *,
    journal_id: str,
    journal_name: str,
    issn: str,
    start: date,
    end: date,
    mailto: str,
    rows: int = 100,
    max_papers: int = 200,
) -> list[Paper]:
    cursor = "*"
    papers: list[Paper] = []
    headers = {"Accept": "application/json", "User-Agent": f"litradar/0.1 (mailto:{mailto})"}
    while len(papers) < max_papers:
        params = {
            "filter": f"from-pub-date:{start.isoformat()},until-pub-date:{end.isoformat()},type:journal-article",
            "rows": str(rows),
            "cursor": cursor,
            "select": "DOI,title,author,abstract,URL,container-title,created,issued,published-online,type,link",
            "mailto": mailto,
        }
        url = f"{CROSSREF}/journals/{quote(issn)}/works"
        try:
            response = http.get(url, params=params, headers=headers)
        except HttpError as exc:
            raise RuntimeError(str(exc)) from exc
        if response.status_code != 200:
            snippet = " ".join(response.text.split())[:180]
            raise RuntimeError(f"HTTP {response.status_code} from Crossref for {journal_name}: {snippet}")
        payload = response.json()
        if not isinstance(payload, dict):
            raise RuntimeError(f"Crossref returned an unexpected payload for {journal_name}")
        message = payload.get("message") or {}
        items = message.get("items") or []
        if not isinstance(items, list) or not items:
            break
        for item in items:
            if not isinstance(item, dict):
                continue
            paper = paper_from_work(item, source=journal_id, journal=journal_name)
            if paper and not skip_non_research(paper.title, paper.article_type) and in_window(paper.published, start, end):
                papers.append(paper)
                if len(papers) >= max_papers:
                    break
        cursor = str(message.get("next-cursor") or "")
        if not cursor:
            break
    return papers


def fetch_abstract(http: HttpClient, doi: str, *, mailto: str) -> str | None:
    encoded = quote(doi, safe="")
    headers = {"Accept": "application/json", "User-Agent": f"litradar/0.1 (mailto:{mailto})"}
    try:
        response = http.get(
            f"{CROSSREF}/works/{encoded}",
            params={"mailto": mailto},
            headers=headers,
            max_retries=1,
            max_retry_wait=8,
        )
    except HttpError:
        return None
    if response.status_code != 200:
        return None
    try:
        payload = response.json()
    except HttpError:
        return None
    if not isinstance(payload, dict):
        return None
    message = payload.get("message") or {}
    if not isinstance(message, dict):
        return None
    abstract = usable_abstract(str(message.get("abstract") or ""))
    return abstract or None


def paper_from_work(item: dict, *, source: str, journal: str | None = None) -> Paper | None:
    titles = item.get("title") or []
    title = strip_markup(titles[0] if isinstance(titles, list) and titles else "")
    if not title:
        return None
    doi = normalize_doi(str(item.get("DOI") or ""))
    authors = []
    for author in item.get("author") or []:
        if not isinstance(author, dict):
            continue
        given = str(author.get("given") or "").strip()
        family = str(author.get("family") or "").strip()
        name = " ".join(part for part in (given, family) if part)
        if name:
            authors.append(name)
    containers = item.get("container-title") or []
    journal_name = journal
    if not journal_name and isinstance(containers, list) and containers:
        journal_name = str(containers[0])
    published = _crossref_date(item.get("published-online")) or _crossref_date(item.get("issued")) or _crossref_date(
        item.get("created")
    )
    abstract = usable_abstract(str(item.get("abstract") or ""))
    url = f"https://doi.org/{doi}" if doi else str(item.get("URL") or "")
    return Paper(
        title=title,
        abstract=abstract,
        authors=authors,
        source=source,
        url=url,
        doi=doi,
        journal=journal_name,
        published=published,
        article_type=str(item.get("type") or "").strip() or None,
    )


def _crossref_date(value: object) -> date | None:
    if not isinstance(value, dict):
        return None
    parts = value.get("date-parts")
    if isinstance(parts, list) and parts and isinstance(parts[0], list) and parts[0]:
        numbers = parts[0]
        year = int(numbers[0])
        month = int(numbers[1]) if len(numbers) > 1 else 1
        day = int(numbers[2]) if len(numbers) > 2 else 1
        try:
            return date(year, month, day)
        except (TypeError, ValueError):
            return None
    if value.get("date-time"):
        return parse_date(str(value.get("date-time")))
    return None
