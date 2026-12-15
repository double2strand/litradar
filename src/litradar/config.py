"""YAML configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from litradar.taxonomy import DEFAULT_INTERESTS, Interest, default_interest_map


class ConfigError(ValueError):
    """The config file is missing or invalid."""


@dataclass
class JournalConfig:
    id: str
    name: str
    rss: str | None
    issn: str | None
    enabled: bool = True


@dataclass
class ReaderProfile:
    name: str = ""
    profile: str = ""


@dataclass
class Settings:
    timezone: str = "Europe/London"
    lookback_days: int = 7
    top_n: int = 10
    shortlist: int = 25
    min_score: float = 0.25
    contact_email: str = "litradar@example.com"
    interests: list[Interest] = field(default_factory=list)
    custom_keywords: list[str] = field(default_factory=list)
    custom_keyword_weight: float = 1.2
    must_include_authors: list[str] = field(default_factory=list)
    biorxiv_enabled: bool = True
    biorxiv_servers: list[str] = field(default_factory=lambda: ["biorxiv"])
    biorxiv_max_papers: int = 800
    pubmed_enabled: bool = True
    pubmed_retmax: int = 200
    journals: list[JournalConfig] = field(default_factory=list)
    digest_dir: Path = Path("digests")
    site_dir: Path = Path("docs")
    state_path: Path = Path("data/seen.json")
    retention_days: int = 365
    email_when_empty: bool = True
    reader: ReaderProfile = field(default_factory=ReaderProfile)
    config_path: Path | None = None

    def enabled_interests(self) -> list[Interest]:
        return [interest for interest in self.interests if interest.enabled]

    @property
    def ncbi_api_key(self) -> str | None:
        value = os.environ.get("NCBI_API_KEY", "").strip()
        return value or None

    @property
    def polite_email(self) -> str:
        """Prefer the real sender address when one is configured, for Crossref and NCBI."""
        return os.environ.get("EMAIL_FROM", "").strip() or self.contact_email


def _require_mapping(value: object, label: str) -> dict:
    if not isinstance(value, dict):
        raise ConfigError(f"{label} must be a mapping")
    return value


def _as_bool(value: object, label: str) -> bool:
    if isinstance(value, bool):
        return value
    raise ConfigError(f"{label} must be true or false")


def _as_int(value: object, label: str, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{label} must be an integer >= {minimum}")
    if value < minimum:
        raise ConfigError(f"{label} must be an integer >= {minimum}")
    return value


def _as_float(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{label} must be a number")
    if value < 0:
        raise ConfigError(f"{label} must be >= 0")
    return float(value)


def _as_str_list(value: object, label: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ConfigError(f"{label} must be a list of strings")
    return [item.strip() for item in value]


def _interest_from_raw(raw: object, defaults: dict[str, Interest]) -> Interest:
    data = _require_mapping(raw, "each interest")
    interest_id = str(data.get("id") or "").strip()
    if not interest_id:
        raise ConfigError("each interest needs an id")
    base = defaults.get(interest_id)
    name = str(data.get("name") or (base.name if base else "")).strip()
    description = str(data.get("description") or (base.description if base else "")).strip()
    if "keywords" in data and data["keywords"] is not None:
        keywords = tuple(_as_str_list(data["keywords"], f"interests.{interest_id}.keywords"))
    elif base:
        keywords = base.keywords
    else:
        keywords = ()
    extra = tuple(_as_str_list(data.get("extra_keywords"), f"interests.{interest_id}.extra_keywords"))
    if not name:
        raise ConfigError(f"interest {interest_id} needs a name")
    if not keywords and not extra:
        raise ConfigError(
            f"interest {interest_id} has no keywords. Add a keywords list, or use a built-in id."
        )
    weight = _as_float(data["weight"], f"interests.{interest_id}.weight") if "weight" in data else (
        base.weight if base else 1.0
    )
    enabled = _as_bool(data["enabled"], f"interests.{interest_id}.enabled") if "enabled" in data else (
        base.enabled if base else True
    )
    return Interest(
        id=interest_id,
        name=name,
        description=description or name,
        keywords=keywords,
        weight=weight,
        enabled=enabled,
        extra_keywords=extra,
    )


def _journal_from_raw(raw: object) -> JournalConfig:
    data = _require_mapping(raw, "each journal")
    journal_id = str(data.get("id") or "").strip()
    name = str(data.get("name") or "").strip()
    if not journal_id or not name:
        raise ConfigError("each journal needs an id and a name")
    rss = str(data.get("rss") or "").strip() or None
    issn = str(data.get("issn") or "").strip() or None
    enabled = _as_bool(data["enabled"], f"journals.{journal_id}.enabled") if "enabled" in data else True
    if enabled and not rss and not issn:
        raise ConfigError(f"journal {journal_id} needs an rss URL, an issn, or both")
    return JournalConfig(id=journal_id, name=name, rss=rss, issn=issn, enabled=enabled)


def load_settings(path: Path | str) -> Settings:
    config_path = Path(path)
    if not config_path.is_file():
        raise ConfigError(f"Config file not found: {config_path}")
    try:
        loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Could not parse {config_path}: {exc}") from exc
    if loaded is None:
        loaded = {}
    data = _require_mapping(loaded, "config")

    interests_raw = data.get("interests")
    if not isinstance(interests_raw, list) or not interests_raw:
        raise ConfigError("config.yaml needs a non-empty interests list")
    defaults = default_interest_map()
    interests = [_interest_from_raw(item, defaults) for item in interests_raw]
    seen_ids: set[str] = set()
    for interest in interests:
        if interest.id in seen_ids:
            raise ConfigError(f"duplicate interest id: {interest.id}")
        seen_ids.add(interest.id)
    for builtin in DEFAULT_INTERESTS:
        if builtin.id not in seen_ids:
            interests.append(builtin)

    custom_raw = data.get("custom_keywords") or {}
    if isinstance(custom_raw, list):
        custom_terms = _as_str_list(custom_raw, "custom_keywords")
        custom_weight = 1.2
    else:
        custom_map = _require_mapping(custom_raw, "custom_keywords")
        custom_terms = _as_str_list(custom_map.get("terms"), "custom_keywords.terms")
        custom_weight = _as_float(custom_map["weight"], "custom_keywords.weight") if "weight" in custom_map else 1.2

    sources = _require_mapping(data.get("sources") or {}, "sources")
    biorxiv = _require_mapping(sources.get("biorxiv") or {}, "sources.biorxiv")
    pubmed = _require_mapping(sources.get("pubmed") or {}, "sources.pubmed")
    journals_raw = sources.get("journals") or []
    if not isinstance(journals_raw, list):
        raise ConfigError("sources.journals must be a list")

    paths = _require_mapping(data.get("paths") or {}, "paths")
    reader_raw = _require_mapping(data.get("reader") or {}, "reader")

    settings = Settings(
        timezone=str(data.get("timezone") or "Europe/London"),
        lookback_days=_as_int(data["lookback_days"], "lookback_days", minimum=1)
        if "lookback_days" in data
        else 7,
        top_n=_as_int(data["top_n"], "top_n", minimum=1) if "top_n" in data else 10,
        shortlist=_as_int(data["shortlist"], "shortlist", minimum=1) if "shortlist" in data else 25,
        min_score=_as_float(data["min_score"], "min_score") if "min_score" in data else 0.25,
        contact_email=str(data.get("contact_email") or "litradar@example.com").strip(),
        interests=interests,
        custom_keywords=custom_terms,
        custom_keyword_weight=custom_weight,
        must_include_authors=_as_str_list(data.get("must_include_authors"), "must_include_authors"),
        biorxiv_enabled=_as_bool(biorxiv["enabled"], "sources.biorxiv.enabled")
        if "enabled" in biorxiv
        else True,
        biorxiv_servers=_as_str_list(biorxiv.get("servers") or ["biorxiv"], "sources.biorxiv.servers"),
        biorxiv_max_papers=_as_int(biorxiv["max_papers"], "sources.biorxiv.max_papers", minimum=1)
        if "max_papers" in biorxiv
        else 800,
        pubmed_enabled=_as_bool(pubmed["enabled"], "sources.pubmed.enabled") if "enabled" in pubmed else True,
        pubmed_retmax=_as_int(pubmed["retmax"], "sources.pubmed.retmax", minimum=1)
        if "retmax" in pubmed
        else 80,
        journals=[_journal_from_raw(item) for item in journals_raw],
        digest_dir=Path(str(paths.get("digest_dir") or "digests")),
        site_dir=Path(str(paths.get("site_dir") or "docs")),
        state_path=Path(str(paths.get("state_path") or "data/seen.json")),
        retention_days=_as_int(data["retention_days"], "retention_days", minimum=1)
        if "retention_days" in data
        else 365,
        email_when_empty=_as_bool(data["email_when_empty"], "email_when_empty")
        if "email_when_empty" in data
        else True,
        reader=ReaderProfile(
            name=str(reader_raw.get("name") or "").strip(),
            profile=str(reader_raw.get("profile") or "").strip(),
        ),
        config_path=config_path,
    )
    if not settings.enabled_interests() and not settings.custom_keywords and not settings.must_include_authors:
        raise ConfigError("enable at least one interest, a custom keyword, or a must-include author")
    if settings.shortlist < settings.top_n:
        settings.shortlist = settings.top_n
    return settings
