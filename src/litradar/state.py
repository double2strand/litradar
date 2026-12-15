"""Seen-paper store so a scheduled run does not send the same article again."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from litradar.models import Paper
from litradar.textutil import normalize_doi, normalize_title


class StateError(RuntimeError):
    """The seen-paper file is unreadable. It is not rewritten automatically."""


class SeenStore:
    def __init__(self, path: Path, *, retention_days: int = 365) -> None:
        self.path = path
        self.retention_days = retention_days
        self.papers: dict[str, dict[str, str]] = {}
        self._titles: dict[str, str] = {}
        if path.is_file():
            self._load()

    def _load(self) -> None:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise StateError(
                f"{self.path} is not valid JSON ({exc}). Fix or replace it before running; "
                "litradar will not reset it, because that would resend old papers."
            ) from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("papers"), dict):
            raise StateError(f"{self.path} must be an object with a papers object")
        papers: dict[str, dict[str, str]] = {}
        titles: dict[str, str] = {}
        for key, value in payload["papers"].items():
            if not isinstance(value, dict):
                continue
            entry = {
                "seen": str(value.get("seen") or ""),
                "title": str(value.get("title") or ""),
                "digest": str(value.get("digest") or ""),
            }
            papers[str(key)] = entry
            if entry["title"]:
                titles[entry["title"]] = str(key)
        self.papers = papers
        self._titles = titles

    def seen(self, paper: Paper) -> bool:
        for key in _keys(paper):
            if key in self.papers:
                return True
        title = normalize_title(paper.title)
        return bool(title) and title in self._titles

    def mark(self, papers: list[Paper], *, digest_date: date) -> None:
        seen_on = digest_date.isoformat()
        for paper in papers:
            title = normalize_title(paper.title)
            keys = _keys(paper) or ([f"title:{title}"] if title else [])
            for key in keys:
                current = self.papers.get(key)
                if current is None:
                    self.papers[key] = {"seen": seen_on, "title": title, "digest": seen_on}
                else:
                    current["digest"] = seen_on
                    if title and not current.get("title"):
                        current["title"] = title
                if title:
                    self._titles[title] = key

    def merge(self, other: SeenStore) -> None:
        for key, entry in other.papers.items():
            current = self.papers.get(key)
            if current is None or (entry.get("seen") and entry["seen"] < current.get("seen", "9999")):
                self.papers[key] = dict(entry)
            if entry.get("title"):
                self._titles[entry["title"]] = key

    def save(self) -> None:
        self._prune()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "updated": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "papers": self.papers,
        }
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        temporary.replace(self.path)

    def _prune(self) -> None:
        if self.retention_days <= 0:
            return
        cutoff = (date.today() - timedelta(days=self.retention_days)).isoformat()
        kept = {key: value for key, value in self.papers.items() if (value.get("seen") or "9999") >= cutoff}
        self.papers = kept
        self._titles = {value["title"]: key for key, value in kept.items() if value.get("title")}


def _keys(paper: Paper) -> list[str]:
    keys: list[str] = []
    doi = normalize_doi(paper.doi)
    if doi:
        keys.append(f"doi:{doi}")
    if paper.pmid:
        keys.append(f"pmid:{paper.pmid.strip()}")
    return keys
