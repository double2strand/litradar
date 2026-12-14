"""Nature, Science, Cell, and configured sister journals.

Each journal is read from its public RSS feed. If that feed errors or returns
nothing in the window, the journal's Crossref works list is used instead.
One journal failing does not drop the others.
"""

from __future__ import annotations

import logging
from datetime import date

from litradar.config import JournalConfig
from litradar.http import HttpClient
from litradar.models import Paper
from litradar.sources.base import SourceResult
from litradar.sources.crossref import fetch_journal
from litradar.sources.rss import fetch_feed

logger = logging.getLogger(__name__)


class JournalSource:
    name = "journals"

    def __init__(self, http: HttpClient, journals: list[JournalConfig], *, mailto: str) -> None:
        self.http = http
        self.journals = [journal for journal in journals if journal.enabled]
        self.mailto = mailto

    def fetch(self, start: date, end: date) -> SourceResult:
        papers: list[Paper] = []
        warnings: list[str] = []
        successes = 0
        if not self.journals:
            return SourceResult()
        for journal in self.journals:
            got, warning, ok = self._one(journal, start, end)
            papers.extend(got)
            if warning:
                warnings.append(warning)
            if ok:
                successes += 1
        if successes == 0:
            detail = "; ".join(warnings) or "every journal feed failed"
            raise RuntimeError(detail)
        logger.info("journals returned %s papers (%s warnings)", len(papers), len(warnings))
        return SourceResult(papers=papers, warnings=warnings)

    def _one(self, journal: JournalConfig, start: date, end: date) -> tuple[list[Paper], str | None, bool]:
        rss_error = None
        if journal.rss:
            try:
                papers = fetch_feed(
                    self.http,
                    journal_id=journal.id,
                    journal_name=journal.name,
                    url=journal.rss,
                    start=start,
                    end=end,
                )
            except (RuntimeError, ValueError) as exc:
                rss_error = f"{journal.name} RSS: {exc}"
                logger.warning("%s", rss_error)
            else:
                if papers:
                    return papers, None, True
                rss_error = f"{journal.name} RSS returned no items in the window"
        if journal.issn:
            try:
                papers = fetch_journal(
                    self.http,
                    journal_id=journal.id,
                    journal_name=journal.name,
                    issn=journal.issn,
                    start=start,
                    end=end,
                    mailto=self.mailto,
                )
            except (RuntimeError, ValueError) as exc:
                crossref_error = f"{journal.name} Crossref: {exc}"
                logger.warning("%s", crossref_error)
                joined = "; ".join(item for item in (rss_error, crossref_error) if item)
                return [], joined, False
            note = None
            if rss_error:
                note = f"{journal.name}: used Crossref ({rss_error})"
            return papers, note, True
        return [], rss_error or f"{journal.name}: no RSS or ISSN configured", False
