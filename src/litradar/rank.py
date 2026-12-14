"""Deduplicate papers and rank them against the reading list."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from litradar.config import Settings
from litradar.models import Highlight, Paper
from litradar.taxonomy import CategoryScore, Classifier, keyword_score
from litradar.textutil import normalize_doi, normalize_title


@dataclass
class ScoredPaper:
    paper: Paper
    score: float
    categories: list[CategoryScore]
    enabled_matches: list[CategoryScore]
    author_hit: bool
    authors_matched: list[str]
    custom_hits: list[str]
    summary: str = ""
    why: str = ""
    summary_mode: str = "extractive"
    highlights: list[Highlight] = field(default_factory=list)
    fulltext_status: str = "abstract"
    fulltext_note: str = ""


def dedupe(papers: list[Paper]) -> list[Paper]:
    """Collapse the same article across sources. DOI wins, then title."""
    kept: list[Paper] = []
    by_doi: dict[str, Paper] = {}
    by_pmid: dict[str, Paper] = {}
    by_title: dict[str, Paper] = {}
    for paper in papers:
        if not paper.title:
            continue
        doi = normalize_doi(paper.doi)
        if doi:
            paper.doi = doi
        match = by_doi.get(doi) if doi else None
        if match is None and paper.pmid:
            match = by_pmid.get(paper.pmid)
        title_key = normalize_title(paper.title)
        if match is None and len(title_key) >= 12:
            match = by_title.get(title_key)
        if match is None:
            kept.append(paper)
            _index(paper, doi, title_key, by_doi, by_pmid, by_title)
            continue
        _absorb(match, paper)
        _index(match, normalize_doi(match.doi), normalize_title(match.title), by_doi, by_pmid, by_title)
    return kept


def _index(
    paper: Paper,
    doi: str | None,
    title_key: str,
    by_doi: dict[str, Paper],
    by_pmid: dict[str, Paper],
    by_title: dict[str, Paper],
) -> None:
    if doi:
        by_doi[doi] = paper
    if paper.pmid:
        by_pmid[paper.pmid] = paper
    if len(title_key) >= 12:
        by_title[title_key] = paper


def _absorb(keep: Paper, extra: Paper) -> None:
    for source in extra.sources:
        if source not in keep.sources:
            keep.sources.append(source)
    if len(extra.abstract) > len(keep.abstract):
        keep.abstract = extra.abstract
    if len(extra.authors) > len(keep.authors):
        keep.authors = extra.authors
    for attr in ("doi", "pmid", "pmcid", "journal", "jatsxml", "version", "published", "article_type"):
        if getattr(keep, attr) in (None, "") and getattr(extra, attr) not in (None, ""):
            setattr(keep, attr, getattr(extra, attr))
    if extra.open_access is not None and keep.open_access is None:
        keep.open_access = extra.open_access
    if extra.url and (not keep.url or keep.url == keep.doi):
        keep.url = extra.url


def author_matches(authors: list[str], query: str) -> bool:
    """Match a configured author against a paper's author list.

    Every token in the query must occur. A one-letter token matches an initial,
    so "Warrier T" matches "Tushar Warrier" and "Warrier, T.".
    """
    tokens = [token for token in _split_name(query) if token]
    if not tokens:
        return False
    for author in authors:
        author_tokens = _split_name(author)
        if _tokens_match(tokens, author_tokens):
            return True
    return False


def _split_name(value: str) -> list[str]:
    return [token for token in "".join(ch.lower() if ch.isalnum() else " " for ch in value).split() if token]


def _tokens_match(query_tokens: list[str], author_tokens: list[str]) -> bool:
    remaining = list(author_tokens)
    for token in query_tokens:
        found = None
        for candidate in remaining:
            if candidate == token:
                found = candidate
                break
            # A single letter is an initial and may sit on either side of the comparison.
            if len(token) == 1 and candidate.startswith(token):
                found = candidate
                break
            if len(candidate) == 1 and token.startswith(candidate):
                found = candidate
                break
        if found is None:
            return False
        remaining.remove(found)
    return True


def rank_papers(
    papers: list[Paper],
    classifier: Classifier,
    settings: Settings,
    *,
    anchor: date,
) -> list[ScoredPaper]:
    enabled_ids = {interest.id for interest in settings.enabled_interests()}
    ranked: list[ScoredPaper] = []
    for paper in papers:
        categories = classifier.score_text(paper.title, paper.abstract)
        enabled = [item for item in categories if item.interest.id in enabled_ids and item.interest.enabled]
        matched_authors = [
            query for query in settings.must_include_authors if author_matches(paper.authors, query)
        ]
        haystack = f"{paper.title}\n{paper.abstract}"
        custom_hits = classifier.matching_terms(haystack, settings.custom_keywords)
        topical = sum(item.score * item.interest.weight for item in enabled)
        if custom_hits:
            topical += settings.custom_keyword_weight * keyword_score(custom_hits)
        if not matched_authors and topical < settings.min_score:
            continue
        if paper.published is None:
            age = 21
        else:
            age = max(0, (anchor - paper.published).days)
        recency = 0.5 ** (age / 14.0)
        score = topical * (0.75 + 0.25 * recency)
        ranked.append(
            ScoredPaper(
                paper=paper,
                score=score,
                categories=categories,
                enabled_matches=enabled,
                author_hit=bool(matched_authors),
                authors_matched=matched_authors,
                custom_hits=custom_hits,
            )
        )
    ranked.sort(key=_order)
    return ranked


def select_top(ranked: list[ScoredPaper], top_n: int) -> list[ScoredPaper]:
    """Take the top papers, then give any must-include author a seat.

    Author matches do not get an artificial score. If one would otherwise fall
    outside the list, it replaces the lowest paper that is not itself an author match.
    """
    chosen = list(ranked[:top_n])
    chosen_ids = {id(item.paper) for item in chosen}
    for item in ranked:
        if not item.author_hit or id(item.paper) in chosen_ids:
            continue
        if len(chosen) < top_n:
            chosen.append(item)
            chosen_ids.add(id(item.paper))
            continue
        victims = [cand for cand in chosen if not cand.author_hit]
        if not victims:
            break
        victim = min(victims, key=_order_worst)
        chosen.remove(victim)
        chosen_ids.discard(id(victim.paper))
        chosen.append(item)
        chosen_ids.add(id(item.paper))
    chosen.sort(key=_order)
    return chosen


def _order(item: ScoredPaper) -> tuple:
    published = item.paper.published.toordinal() if item.paper.published else 0
    return (-item.score, -published, item.paper.title.lower())


def _order_worst(item: ScoredPaper) -> tuple:
    """Lowest score, then older papers, so a seat is taken from the weakest pick."""
    published = item.paper.published.toordinal() if item.paper.published else 0
    return (item.score, published, item.paper.title.lower())
