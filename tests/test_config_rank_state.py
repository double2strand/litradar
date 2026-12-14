"""Config, ranking, dedupe, and the seen-paper store."""

from datetime import date
from pathlib import Path

import pytest

from litradar.config import ConfigError, Settings, load_settings
from litradar.models import Paper
from litradar.rank import author_matches, dedupe, rank_papers, select_top
from litradar.rank import ScoredPaper
from litradar.state import SeenStore, StateError
from litradar.taxonomy import DEFAULT_INTERESTS, Classifier

ROOT = Path(__file__).resolve().parents[1]


def test_shipped_config_seeds_the_reading_list():
    settings = load_settings(ROOT / "config.yaml")
    enabled = {item.id: item for item in settings.enabled_interests()}
    assert set(enabled) == {
        "selex_aptamers",
        "tf_dna_binding",
        "epigenetics_chromatin",
        "ngs_methods",
        "nucleic_acid_engineering",
        "single_cell_genomics",
    }
    assert "SELEX" in enabled["selex_aptamers"].all_keywords()
    assert "aptamer" in enabled["selex_aptamers"].all_keywords()
    assert settings.top_n == 10
    assert settings.timezone == "Europe/London"
    assert any(journal.id == "nature-methods" and journal.enabled for journal in settings.journals)
    assert any(journal.id == "nature-communications" and not journal.enabled for journal in settings.journals)


def test_config_errors(tmp_path: Path):
    with pytest.raises(ConfigError):
        load_settings(tmp_path / "missing.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("interests: []\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_settings(bad)
    custom = tmp_path / "custom.yaml"
    custom.write_text(
        """
interests:
  - id: plant_chromatin
    name: Plant chromatin
    keywords: ["plant chromatin"]
    weight: 1
    enabled: true
sources: {}
""",
        encoding="utf-8",
    )
    settings = load_settings(custom)
    assert any(item.id == "plant_chromatin" and item.enabled for item in settings.interests)


def test_keyword_boundaries_and_cut_and_tag():
    classifier = Classifier(list(DEFAULT_INTERESTS))
    selex = classifier.score_text("A DNA aptamer SELEX method for transcription factors", "")
    ids = {item.interest.id for item in selex}
    assert "selex_aptamers" in ids
    assert "tf_dna_binding" in ids
    unrelated = classifier.score_text("Seasonality and stone tools in eastern Africa", "An archaeological survey.")
    assert not any(item.interest.id == "selex_aptamers" for item in unrelated)
    # "NGS" must not match inside another word.
    assert classifier.matching_terms("long sequencing runs", ["NGS"]) == []
    assert classifier.matching_terms("an NGS library preparation", ["NGS"]) == ["NGS"]
    assert classifier.matching_terms("We profiled factor binding by CUT&Tag.", ["CUT&Tag"]) == ["CUT&Tag"]


def test_rank_prefers_the_reading_list():
    settings = Settings(interests=list(DEFAULT_INTERESTS), min_score=0.25, top_n=10)
    relevant = Paper(
        title="HT-SELEX maps transcription factor DNA binding specificity",
        abstract="We applied HT-SELEX and SELEX-seq to measure binding affinity for hundreds of transcription factors.",
        authors=["Ada Lovelace"],
        source="biorxiv",
        url="https://doi.org/10.1101/test.relevant",
        doi="10.1101/test.relevant",
        published=date(2026, 12, 13),
    )
    weak = Paper(
        title="Notes on seasonal rainfall",
        abstract="An archaeological survey of stone tools with no molecular assays.",
        authors=["Grace Hopper"],
        source="biorxiv",
        url="https://doi.org/10.1101/test.weak",
        doi="10.1101/test.weak",
        published=date(2026, 12, 13),
    )
    ranked = rank_papers([weak, relevant], Classifier(settings.interests), settings, anchor=date(2026, 12, 14))
    assert [item.paper.doi for item in ranked] == ["10.1101/test.relevant"]
    assert ranked[0].score > 0.5


def test_author_match_and_seat():
    assert author_matches(["Tushar Warrier", "Ada Lovelace"], "Warrier T")
    assert author_matches(["Warrier, T."], "Tushar Warrier")
    assert not author_matches(["Thomas Hopper"], "Warrier T")
    strong = _scored("strong", 3.0)
    weak = _scored("weak", 1.0)
    author = _scored("author", 0.0, author_hit=True)
    picked = select_top([strong, weak, author], top_n=2)
    assert [item.paper.title for item in picked] == ["strong", "author"]


def test_dedupe_by_doi_then_title():
    first = Paper(
        title="Shared title about aptamer selection methods",
        abstract="short",
        authors=["A One"],
        source="biorxiv",
        url="https://doi.org/10.1101/abc",
        doi="https://doi.org/10.1101/ABC",
        published=date(2026, 12, 1),
    )
    second = Paper(
        title="Shared title about aptamer selection methods",
        abstract="a much longer abstract from pubmed that should win",
        authors=["A One", "B Two"],
        source="pubmed",
        url="https://pubmed.ncbi.nlm.nih.gov/1/",
        doi="10.1101/abc",
        pmid="1",
        published=date(2026, 12, 1),
    )
    merged = dedupe([first, second])
    assert len(merged) == 1
    assert merged[0].doi == "10.1101/abc"
    assert merged[0].pmid == "1"
    assert "pubmed" in merged[0].sources
    assert "longer abstract" in merged[0].abstract


def test_seen_store_roundtrip_and_merge(tmp_path: Path):
    path = tmp_path / "seen.json"
    store = SeenStore(path)
    paper = Paper(
        title="Shared title about aptamer selection methods",
        abstract="",
        authors=[],
        source="biorxiv",
        url="https://doi.org/10.1101/abc",
        doi="10.1101/abc",
    )
    assert not store.seen(paper)
    store.mark([paper], digest_date=date(2026, 12, 14))
    store.save()
    again = SeenStore(path)
    assert again.seen(paper)
    # Same title, no DOI, still counts as seen.
    by_title = Paper(
        title="Shared title about aptamer selection methods!",
        abstract="",
        authors=[],
        source="nature",
        url="https://example.test",
    )
    assert again.seen(by_title)
    other = tmp_path / "other.json"
    other_store = SeenStore(other)
    extra = Paper(
        title="Another chromatin accessibility paper here",
        abstract="",
        authors=[],
        source="pubmed",
        url="https://doi.org/10.1/zz",
        doi="10.1/zz",
    )
    other_store.mark([extra], digest_date=date(2026, 12, 1))
    other_store.save()
    again.merge(SeenStore(other))
    assert again.seen(extra)
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    with pytest.raises(StateError):
        SeenStore(broken)


def _scored(title: str, score: float, author_hit: bool = False) -> ScoredPaper:
    return ScoredPaper(
        paper=Paper(title=title, abstract="", authors=["A Author"], source="biorxiv", url="https://example.test"),
        score=score,
        categories=[],
        enabled_matches=[],
        author_hit=author_hit,
        authors_matched=["A Author"] if author_hit else [],
        custom_hits=[],
    )
