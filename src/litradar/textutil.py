"""Small text helpers shared by scoring, parsing, and rendering."""

from __future__ import annotations

import html
import re
from datetime import date, datetime

_TAG_RE = re.compile(r"(?is)<(script|style).*?>.*?</\1>")
_ANY_TAG_RE = re.compile(r"(?s)<[^>]+>")
_WS_RE = re.compile(r"\s+")
_DOI_PREFIX_RE = re.compile(r"^https?://(?:dx\.)?doi\.org/", re.I)
_DOI_LABEL_RE = re.compile(r"^doi:\s*", re.I)
_NONWORD_RE = re.compile(r"[^a-z0-9]+")


def strip_markup(value: str | None) -> str:
    if not value:
        return ""
    text = _TAG_RE.sub(" ", value)
    text = _ANY_TAG_RE.sub(" ", text)
    text = html.unescape(text)
    return _WS_RE.sub(" ", text).strip()


def normalize_match_text(value: str | None) -> str:
    """Lowercase text and spell out '&' so 'CUT&Tag' matches 'cut and tag'."""
    text = strip_markup(value or "")
    text = text.replace("&", " and ")
    text = text.lower()
    return _WS_RE.sub(" ", text).strip()


def normalize_doi(value: str | None) -> str | None:
    if not value:
        return None
    doi = value.strip()
    doi = _DOI_PREFIX_RE.sub("", doi)
    doi = _DOI_LABEL_RE.sub("", doi)
    doi = doi.split("?", 1)[0].strip().rstrip(" .)")
    return doi.lower() or None


def normalize_title(value: str | None) -> str:
    text = normalize_match_text(value)
    text = _NONWORD_RE.sub(" ", text)
    return _WS_RE.sub(" ", text).strip()


def parse_date(value: str | datetime | date | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    if not raw or raw.upper() in {"NA", "N/A", "NONE"}:
        return None
    raw = raw.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(raw).date()
    except ValueError:
        pass
    for fmt in (
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S",
        "%a, %d %b %Y %H:%M:%S %z",
        "%a, %d %b %Y %H:%M:%S %Z",
        "%d %b %Y",
    ):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    # Crossref / partial dates sometimes arrive as '2024-12' or '2024'.
    match = re.match(r"^(\d{4})-(\d{2})", raw)
    if match:
        return date(int(match.group(1)), int(match.group(2)), 1)
    return None


def usable_abstract(value: str | None) -> str:
    """Drop RSS blurbs that are only a citation line."""
    text = strip_markup(value)
    if len(text) < 80:
        return ""
    head = text[:120].lower()
    cites_journal = bool(
        re.match(r"^(nature|science|cell|molecular cell|science advances)\b", head)
    )
    if cites_journal and "doi" in text[:240].lower() and len(text) < 400:
        return ""
    return text


def format_authors(authors: list[str], limit: int = 8) -> str:
    clean = [a for a in authors if a]
    if not clean:
        return "Unknown authors"
    if len(clean) <= limit:
        return ", ".join(clean)
    return ", ".join(clean[:limit]) + f", et al. ({len(clean)} authors)"


def snippet_around(text: str, terms: list[str], limit: int = 320) -> str:
    compact = _WS_RE.sub(" ", text or "").strip()
    if not compact:
        return ""
    if len(compact) <= limit:
        return compact
    low = compact.lower()
    positions = [low.find(term.lower()) for term in terms if term and term.lower() in low]
    positions = [pos for pos in positions if pos >= 0]
    idx = min(positions) if positions else 0
    start = max(0, idx - 80)
    end = min(len(compact), start + limit)
    chunk = compact[start:end].strip()
    if start > 0:
        chunk = "…" + chunk
    if end < len(compact):
        chunk += "…"
    return chunk


def clamp_text(value: str, limit: int) -> str:
    compact = _WS_RE.sub(" ", value or "").strip()
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"
