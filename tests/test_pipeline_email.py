"""Digest assembly, rendering, and email. No live network and no real SMTP."""

import smtplib
from datetime import date
from pathlib import Path

import pytest

from litradar.cli import main
from litradar.config import Settings
from litradar.emailer import EmailError, send_email
from litradar.fulltext import FullText
from litradar.llm import parse_summary_json
from litradar.models import DocSection, Paper
from litradar.pipeline import run_digest
from litradar.render import render_html
from litradar.sources.base import SourceResult
from litradar.taxonomy import Interest

ROOT = Path(__file__).resolve().parents[1]


class _Source:
    def __init__(self, name: str, papers: list[Paper] | None = None, error: str | None = None):
        self.name = name
        self._papers = papers or []
        self._error = error

    def fetch(self, start: date, end: date) -> SourceResult:
        if self._error:
            raise RuntimeError(self._error)
        return SourceResult(papers=list(self._papers))


def test_one_source_failing_does_not_kill_the_digest(tmp_path: Path):
    paper = _paper()
    settings = _settings(tmp_path)
    result = run_digest(
        settings,
        anchor=date(2026, 12, 14),
        dry_run=True,
        sources=[_Source("biorxiv", error="HTTP 503 from api.biorxiv.org"), _Source("pubmed", [paper])],
        fulltext_fetcher=lambda _paper: _fulltext(),
        use_llm=False,
    )
    assert result.all_sources_failed is False
    assert any("biorxiv" in warning and "503" in warning for warning in result.warnings)
    assert len(result.picked) == 1
    assert result.picked[0].fulltext_status == "full"
    assert result.picked[0].highlights
    assert result.markdown_path
    text = Path(result.markdown_path).read_text(encoding="utf-8")
    assert "HT-SELEX" in text
    assert "Dry run" in text
    assert not (tmp_path / "seen.json").exists()


def test_every_source_failing_is_reported(tmp_path: Path):
    settings = _settings(tmp_path)
    result = run_digest(
        settings,
        anchor=date(2026, 12, 14),
        dry_run=True,
        write=False,
        sources=[_Source("biorxiv", error="timeout"), _Source("pubmed", error="down")],
        use_llm=False,
    )
    assert result.all_sources_failed
    assert result.picked == []


def test_seen_papers_are_not_resent(tmp_path: Path):
    paper = _paper()
    settings = _settings(tmp_path)
    first = run_digest(
        settings,
        anchor=date(2026, 12, 14),
        dry_run=False,
        send=False,
        sources=[_Source("pubmed", [paper])],
        fulltext_fetcher=lambda _paper: _fulltext(),
        use_llm=False,
    )
    assert len(first.picked) == 1
    second = run_digest(
        settings,
        anchor=date(2026, 12, 15),
        dry_run=False,
        send=False,
        sources=[_Source("pubmed", [paper])],
        use_llm=False,
    )
    assert second.picked == []
    assert second.fresh == 0


def test_html_escapes_and_states_the_paywall(tmp_path: Path):
    paper = _paper()
    paper.title = 'Aptamers <script>alert("x")</script>'
    settings = _settings(tmp_path)
    result = run_digest(
        settings,
        anchor=date(2026, 12, 14),
        dry_run=True,
        sources=[_Source("nature", [paper])],
        fulltext_fetcher=lambda _paper: FullText(
            status="abstract",
            note="No openly available full text was found. The paper looks paywalled. This alert uses the abstract only.",
            base_url=paper.url,
        ),
        use_llm=False,
    )
    html = Path(result.html_path).read_text(encoding="utf-8")
    assert "<script>alert" not in html
    assert "&lt;script&gt;" in html
    assert "paywalled" in html.lower()
    assert "abstract only" in html.lower()


def test_llm_json_and_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    summary, why = parse_summary_json('```json\n{"summary": "Selected aptamers.", "why": "It is SELEX."}\n```')
    assert summary.startswith("Selected")
    assert "SELEX" in why

    class Boom:
        label = "openai:test"

        def complete(self, system: str, user: str) -> str:
            return "not json"

    paper = _paper()
    settings = _settings(tmp_path)
    result = run_digest(
        settings,
        anchor=date(2026, 12, 14),
        dry_run=True,
        sources=[_Source("pubmed", [paper])],
        fulltext_fetcher=lambda _paper: _fulltext(),
        llm=Boom(),
        use_llm=True,
    )
    assert result.picked[0].summary
    assert "extractive" in result.picked[0].summary_mode
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("LITRADAR_LLM_PROVIDER", raising=False)
    from litradar.llm import build_llm

    assert build_llm(None) is None  # type: ignore[arg-type]


def test_send_email_dry_run_and_missing_secrets(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("SMTP_USER", raising=False)
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    monkeypatch.delenv("EMAIL_TO", raising=False)
    monkeypatch.delenv("EMAIL_FROM", raising=False)
    assert send_email(subject="s", html="<p>x</p>", text="x", dry_run=True) is False
    with pytest.raises(EmailError):
        send_email(subject="s", html="<p>x</p>", text="x", dry_run=False)

    sent = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            sent["host"] = host
            sent["port"] = port

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def ehlo(self):
            return None

        def starttls(self, context=None):
            return None

        def login(self, user, password):
            sent["user"] = user
            assert password == "app-password"

        def send_message(self, message):
            sent["subject"] = message["Subject"]
            sent["to"] = message["To"]

    monkeypatch.setenv("SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USER", "person@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "app-password")
    monkeypatch.setenv("EMAIL_TO", "reader@example.com")
    monkeypatch.setenv("EMAIL_FROM", "person@gmail.com")
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    assert send_email(subject="[litradar] hi", html="<p>Hello</p>", text="Hello", dry_run=False) is True
    assert sent["host"] == "smtp.gmail.com"
    assert sent["to"] == "reader@example.com"


def test_cli_categories_and_state_merge(tmp_path: Path):
    assert main(["categories", "--config", str(ROOT / "config.yaml")]) == 0
    left = tmp_path / "a.json"
    right = tmp_path / "b.json"
    out = tmp_path / "out.json"
    left.write_text(
        '{"version": 1, "papers": {"doi:10.1/a": {"seen": "2026-12-01", "title": "alpha paper title", "digest": "2026-12-01"}}}\n',
        encoding="utf-8",
    )
    right.write_text(
        '{"version": 1, "papers": {"doi:10.1/b": {"seen": "2026-12-02", "title": "beta paper title", "digest": "2026-12-02"}}}\n',
        encoding="utf-8",
    )
    assert main(["state-merge", str(left), str(right), "--output", str(out)]) == 0
    merged = out.read_text(encoding="utf-8")
    assert "doi:10.1/a" in merged and "doi:10.1/b" in merged


def test_render_contains_plain_text_fallback_fields():
    from litradar.rank import ScoredPaper

    item = ScoredPaper(
        paper=_paper(),
        score=1.2,
        categories=[],
        enabled_matches=[],
        author_hit=False,
        authors_matched=[],
        custom_hits=[],
        summary="A short summary.",
        why="It matches SELEX.",
        fulltext_status="abstract",
        fulltext_note="No openly available full text was found.",
    )
    html = render_html(
        anchor=date(2026, 12, 14),
        start=date(2026, 12, 7),
        end=date(2026, 12, 14),
        picked=[item],
        warnings=["journals: Nature RSS timed out"],
        summary_mode="extractive",
        dry_run=True,
    )
    assert "Nature RSS timed out" in html
    assert "A short summary." in html


def _paper() -> Paper:
    return Paper(
        title="HT-SELEX of DNA aptamers against transcription factors",
        abstract=(
            "We performed HT-SELEX to quantify transcription factor DNA binding specificity. "
            "Aptamer enrichment was measured after successive rounds of selection."
        ),
        authors=["Tushar Warrier", "Ada Lovelace"],
        source="pubmed",
        url="https://pubmed.ncbi.nlm.nih.gov/1/",
        doi="10.1101/example.1",
        published=date(2026, 12, 13),
    )


def _fulltext() -> FullText:
    return FullText(
        status="full",
        note="Open preprint full text (JATS).",
        base_url="https://www.biorxiv.org/content/10.1101/example.1.full",
        sections=[
            DocSection(
                kind="section",
                title="Methods",
                text="Library preparation for HT-SELEX used an aptamer selection protocol and sequencing.",
                url="https://www.biorxiv.org/content/10.1101/example.1.full#methods",
                sec_type="methods",
            ),
            DocSection(
                kind="figure",
                title="Figure 1",
                text="Aptamer enrichment across SELEX rounds for each transcription factor.",
                url="https://www.biorxiv.org/content/10.1101/example.1.full#F1",
            ),
        ],
    )


def _settings(tmp_path: Path) -> Settings:
    interest = Interest(
        id="selex_aptamers",
        name="SELEX & aptamers",
        description="SELEX and aptamers",
        keywords=("SELEX", "aptamer", "HT-SELEX", "transcription factor"),
        weight=1.5,
        enabled=True,
    )
    return Settings(
        interests=[interest],
        min_score=0.25,
        top_n=10,
        shortlist=10,
        digest_dir=tmp_path / "digests",
        site_dir=tmp_path / "docs",
        state_path=tmp_path / "seen.json",
        email_when_empty=True,
    )
