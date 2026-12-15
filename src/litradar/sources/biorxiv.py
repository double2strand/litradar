"""bioRxiv / medRxiv details API (https://api.biorxiv.org/)."""

from __future__ import annotations

import logging
from datetime import date, timedelta

from litradar.http import HttpClient, HttpError
from litradar.models import Paper
from litradar.sources.base import SourceResult, in_window, skip_non_research
from litradar.textutil import normalize_doi, parse_date, strip_markup

logger = logging.getLogger(__name__)

API = "https://api.biorxiv.org/details"


class BiorxivSource:
    name = "biorxiv"

    def __init__(self, http: HttpClient, *, servers: list[str], max_papers: int) -> None:
        self.http = http
        self.servers = servers or ["biorxiv"]
        self.max_papers = max_papers

    def fetch(self, start: date, end: date) -> SourceResult:
        # Walk newest day first so the cap keeps this week's posts, not the oldest.
        papers: list[Paper] = []
        warnings: list[str] = []
        successes = 0
        day = end
        while day >= start and len(papers) < self.max_papers:
            for server in self.servers:
                try:
                    batch = self._fetch_server(server, day, day)
                except (HttpError, RuntimeError, ValueError) as exc:
                    warnings.append(f"{server} {day.isoformat()}: {exc}")
                    logger.warning("bioRxiv source %s failed for %s: %s", server, day, exc)
                    continue
                successes += 1
                room = self.max_papers - len(papers)
                papers.extend(batch[:room])
            day -= timedelta(days=1)
        if successes == 0:
            detail = "; ".join(warnings) or "no servers configured"
            raise RuntimeError(detail)
        logger.info("biorxiv returned %s papers for %s to %s", len(papers), start, end)
        return SourceResult(papers=papers, warnings=warnings)

    def _fetch_server(self, server: str, start: date, end: date) -> list[Paper]:
        papers: list[Paper] = []
        cursor = 0
        total: int | None = None
        while len(papers) < self.max_papers:
            url = f"{API}/{server}/{start.isoformat()}/{end.isoformat()}/{cursor}"
            try:
                response = self.http.get(url, headers={"Accept": "application/json"})
            except HttpError as exc:
                raise RuntimeError(str(exc)) from exc
            if response.status_code != 200:
                snippet = " ".join(response.text.split())[:180]
                raise RuntimeError(f"HTTP {response.status_code} from {url}: {snippet}")
            try:
                payload = response.json()
            except HttpError as exc:
                raise RuntimeError(str(exc)) from exc
            if not isinstance(payload, dict):
                raise RuntimeError(f"unexpected payload from {url}")
            messages = payload.get("messages") or [{}]
            message = messages[0] if isinstance(messages, list) and messages else {}
            status = str(message.get("status") or "ok").lower()
            if "error" in status or status in {"fail", "failed"}:
                raise RuntimeError(f"API status {message.get('status')!r} from {url}")
            collection = payload.get("collection") or []
            if not isinstance(collection, list) or not collection:
                break
            for item in collection:
                if isinstance(item, dict):
                    paper = _paper_from_item(item, server)
                    if paper and in_window(paper.published, start, end) and not skip_non_research(paper.title):
                        papers.append(paper)
                        if len(papers) >= self.max_papers:
                            break
            try:
                count = int(message.get("count") or len(collection))
                total = int(message.get("total") or 0)
            except (TypeError, ValueError) as exc:
                raise RuntimeError(f"could not read pagination from {url}") from exc
            cursor += max(count, 1)
            if total and cursor >= total:
                break
            if count <= 0:
                break
        return papers


def _paper_from_item(item: dict, server: str) -> Paper | None:
    title = strip_markup(str(item.get("title") or ""))
    if not title:
        return None
    doi = normalize_doi(str(item.get("doi") or ""))
    version = str(item.get("version") or "").strip() or None
    authors = _split_authors(str(item.get("authors") or ""))
    jats = str(item.get("jatsxml") or "").strip() or None
    url = f"https://doi.org/{doi}" if doi else ""
    if doi and version:
        content = f"https://www.biorxiv.org/content/{doi}v{version}"
        url = content
    return Paper(
        title=title,
        abstract=strip_markup(str(item.get("abstract") or "")),
        authors=authors,
        source=server,
        url=url,
        doi=doi,
        journal=server,
        published=parse_date(item.get("date")),
        version=version,
        jatsxml=jats,
        article_type=str(item.get("category") or "").strip() or None,
        open_access=True,
    )


def _split_authors(value: str) -> list[str]:
    if not value:
        return []
    parts = [part.strip().rstrip(".") for part in value.split(";") if part.strip()]
    return [part for part in parts if part]
