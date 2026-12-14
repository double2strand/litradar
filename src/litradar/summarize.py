"""Extractive summaries, with an optional LLM pass when a key is configured."""

from __future__ import annotations

import logging
import re

from litradar.config import Settings
from litradar.llm import LLM, parse_summary_json
from litradar.rank import ScoredPaper
from litradar.textutil import clamp_text

logger = logging.getLogger(__name__)

_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")

_SYSTEM = (
    "You edit a daily literature alert for one scientist. Use only the text you are given. "
    "Do not invent experiments, numbers, mechanisms, or conclusions. "
    "If the note says the full text was unavailable, base everything on the abstract and say so. "
    "Return a JSON object with two string keys: summary and why. "
    "summary is 2 to 4 sentences describing what the paper reports. "
    "why is 1 to 2 sentences on why it matters for the reader's stated interests, naming those interests."
)


def summarize(item: ScoredPaper, settings: Settings, llm: LLM | None) -> None:
    summary, why = extractive_summary(item)
    mode = "extractive"
    if llm is not None:
        try:
            raw = llm.complete(_SYSTEM, _prompt(item, settings))
            summary, why = parse_summary_json(raw)
            mode = llm.label
        except (ValueError, RuntimeError, KeyError, TypeError) as exc:
            logger.warning("LLM summary failed for %s; using extractive text: %s", item.paper.title, exc)
            mode = f"extractive (LLM failed: {exc})"
    item.summary = clamp_text(summary, 900)
    item.why = clamp_text(why, 500)
    item.summary_mode = mode


def extractive_summary(item: ScoredPaper) -> tuple[str, str]:
    terms: list[str] = []
    for match in item.enabled_matches:
        terms.extend(match.hits)
    terms.extend(item.custom_hits)
    sentences = [sentence.strip() for sentence in _SENTENCE_RE.split(item.paper.abstract) if sentence.strip()]
    if not sentences:
        sentences = [item.paper.title]
    ranked = sorted(
        enumerate(sentences),
        key=lambda pair: (-_sentence_hits(pair[1], terms), pair[0]),
    )
    picked_indexes = sorted(index for index, _sentence in ranked[:3])
    summary = " ".join(sentences[index] for index in picked_indexes)
    if not summary:
        summary = item.paper.title
    names = [match.interest.name for match in item.enabled_matches[:3]]
    if item.custom_hits and "Custom keywords" not in names:
        names.append("your custom keywords")
    shown_terms = []
    for term in terms:
        if term.lower() not in {existing.lower() for existing in shown_terms}:
            shown_terms.append(term)
        if len(shown_terms) >= 6:
            break
    if names:
        why = f"Matches your interests in {', '.join(names)}"
        if shown_terms:
            why += f" (terms: {', '.join(shown_terms)})"
        why += "."
    elif item.author_hit:
        why = f"Included because an author matches {', '.join(item.authors_matched)}."
    else:
        why = "Included from the reading list."
    if item.author_hit and names:
        why += f" An author matches {', '.join(item.authors_matched)}."
    if item.highlights:
        bits = [f"{highlight.kind}: {highlight.title}" for highlight in item.highlights[:3]]
        why += " Open text worth a look: " + "; ".join(bits) + "."
    elif item.fulltext_status != "full":
        why += " Full text was not available, so this is based on the abstract."
    return summary, why


def _sentence_hits(sentence: str, terms: list[str]) -> int:
    low = sentence.lower()
    return sum(1 for term in terms if term.lower() in low)


def _prompt(item: ScoredPaper, settings: Settings) -> str:
    paper = item.paper
    interests = ", ".join(
        f"{match.interest.name} [{', '.join(match.hits[:6])}]" for match in item.enabled_matches
    )
    highlights = []
    for highlight in item.highlights:
        highlights.append(f"- {highlight.kind}: {highlight.title}. {highlight.snippet}")
    reader = settings.reader.profile or settings.reader.name or "a molecular biologist"
    lines = [
        f"Reader: {reader}",
        f"Interests matched: {interests or 'none'}",
        f"Custom keyword hits: {', '.join(item.custom_hits) or 'none'}",
        f"Author rule: {', '.join(item.authors_matched) or 'none'}",
        f"Full text: {item.fulltext_note}",
        f"Title: {paper.title}",
        f"Journal / source: {paper.journal or paper.source}",
        f"Date: {paper.published.isoformat() if paper.published else 'unknown'}",
        f"Abstract: {clamp_text(paper.abstract, 2500)}",
        "Passages and captions:",
        "\n".join(highlights) if highlights else "(none)",
    ]
    return "\n".join(lines)
