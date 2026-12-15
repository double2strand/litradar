"""Shared data objects."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


@dataclass
class Paper:
    """One article as returned by a source, before ranking."""

    title: str
    abstract: str
    authors: list[str]
    source: str
    url: str
    doi: str | None = None
    pmid: str | None = None
    pmcid: str | None = None
    journal: str | None = None
    published: date | None = None
    version: str | None = None
    jatsxml: str | None = None
    article_type: str | None = None
    open_access: bool | None = None
    sources: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.title = " ".join((self.title or "").split())
        self.abstract = " ".join((self.abstract or "").split())
        self.authors = [a.strip() for a in self.authors if a and a.strip()]
        if not self.sources:
            self.sources = [self.source]


@dataclass
class DocSection:
    """A section, figure caption, or table caption from open full text."""

    kind: str  # section, figure, table
    title: str
    text: str
    url: str | None = None
    section_id: str | None = None
    sec_type: str = ""

    @property
    def is_methods(self) -> bool:
        if (self.sec_type or "").upper() == "METHODS":
            return True
        title = self.title or ""
        markers = (
            "method",
            "material",
            "experimental",
            "protocol",
            "procedure",
            "assay",
        )
        low = title.lower()
        return any(marker in low for marker in markers)


@dataclass
class FullText:
    status: str  # full, abstract
    note: str
    base_url: str | None
    sections: list[DocSection] = field(default_factory=list)


@dataclass
class Highlight:
    kind: str
    title: str
    snippet: str
    url: str | None
    score: float
    terms: list[str] = field(default_factory=list)
