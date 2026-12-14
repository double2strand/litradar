"""Shared source types and filters for non-research RSS items."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol

from litradar.models import Paper

_SKIP_TITLE = re.compile(
    r"^(author correction|publisher correction|correction|erratum|retraction|retracted|addendum)\b",
    re.I,
)
_SKIP_TITLE_CONTAINS = re.compile(
    r"\b(table of contents|issue information|editorial board|front matter|back matter|cover image)\b",
    re.I,
)
_SKIP_TYPES = {
    "correction",
    "erratum",
    "retraction",
    "editorial",
    "news",
    "obituary",
    "books et al.",
    "book review",
    "in brief",
    "cover",
}


class SourceFailure(RuntimeError):
    def __init__(self, source: str, message: str):
        super().__init__(f"{source}: {message}")
        self.source = source
        self.message = message


@dataclass
class SourceResult:
    papers: list[Paper] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class Source(Protocol):
    name: str

    def fetch(self, start: date, end: date) -> SourceResult: ...


def skip_non_research(title: str, article_type: str | None = None) -> bool:
    if not title or _SKIP_TITLE.search(title.strip()) or _SKIP_TITLE_CONTAINS.search(title):
        return True
    if article_type and article_type.strip().lower() in _SKIP_TYPES:
        return True
    return False


def in_window(published: date | None, start: date, end: date) -> bool:
    """Drop undated items. Feeds sometimes repeat classic papers with no date."""
    if published is None:
        return False
    return start <= published <= end
