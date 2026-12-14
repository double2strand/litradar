"""Source parsers and open-full-text selection. Network calls are mocked."""

from datetime import date

import httpx

from litradar.fulltext import fetch_fulltext, parse_bioc, parse_jats, reset_jats_block, select_highlights
from litradar.http import HttpClient, HttpError
from litradar.models import Paper
from litradar.sources.biorxiv import BiorxivSource
from litradar.sources.crossref import paper_from_work
from litradar.sources.pubmed import PubmedSource, _queries
from litradar.sources.rss import fetch_feed
from litradar.taxonomy import DEFAULT_INTERESTS, Classifier, Interest

JATS = """<?xml version="1.0"?>
<article>
  <body>
    <sec id="s1"><title>Introduction</title><p>Background only.</p></sec>
    <sec id="s2" sec-type="methods">
      <title>Methods</title>
      <p>Library preparation used HT-SELEX and an aptamer selection protocol.</p>
      <sec id="s2a"><title>Library preparation</title>
        <p>Oligo libraries were sequenced after SELEX rounds.</p>
      </sec>
    </sec>
    <sec id="s3"><title>References</title><p>A long enough reference dump that should be ignored entirely.</p></sec>
    <sec id="ref-list1" sec-type="ref-list"><title>Cited works</title><p>doi: 10.1/a doi: 10.1/b doi: 10.1/c chromatin aptamer SELEX cited works that must not be highlighted.</p></sec>
  </body>
  <fig id="F1"><label>Figure 1</label><caption><p>Aptamer enrichment across SELEX rounds.</p></caption></fig>
  <table-wrap id="T1"><label>Table 1</label><caption><p>Binding affinity of each aptamer.</p></caption></table-wrap>
</article>
"""


def test_http_retries_then_succeeds():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, text="unavailable")
        return httpx.Response(200, text="ok")

    client = _client(handler, max_retries=2)
    response = client.get("https://example.test/item")
    assert response.status_code == 200
    assert calls["n"] == 2
    client.close()


def test_http_connection_error_is_explicit():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    client = _client(handler, max_retries=1)
    try:
        with pytest_raises(HttpError):
            client.get("https://example.test/down")
    finally:
        client.close()


def test_biorxiv_pagination_and_failure():
    pages = {
        0: {
            "messages": [{"status": "ok", "count": 1, "total": 2}],
            "collection": [
                {
                    "doi": "10.1101/2024.01.01.1",
                    "title": "Aptamer one",
                    "authors": "Ada, A.; Grace, H.",
                    "date": "2024-01-02",
                    "version": "1",
                    "category": "biochemistry",
                    "jatsxml": "https://www.biorxiv.org/content/early/a.source.xml",
                    "abstract": "An aptamer abstract.",
                    "server": "bioRxiv",
                }
            ],
        },
        1: {
            "messages": [{"status": "ok", "count": 1, "total": 2}],
            "collection": [
                {
                    "doi": "10.1101/2024.01.01.2",
                    "title": "Author Correction: something",
                    "authors": "Ada, A.",
                    "date": "2024-01-02",
                    "version": "1",
                    "category": "biochemistry",
                    "abstract": "skip me",
                    "jatsxml": "",
                }
            ],
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        cursor = int(request.url.path.rstrip("/").split("/")[-1])
        return httpx.Response(200, json=pages[cursor])

    source = BiorxivSource(_client(handler), servers=["biorxiv"], max_papers=100)
    result = source.fetch(date(2024, 1, 2), date(2024, 1, 2))
    assert [paper.doi for paper in result.papers] == ["10.1101/2024.01.01.1"]
    assert result.papers[0].authors == ["Ada, A", "Grace, H"]
    assert result.papers[0].open_access is True

    def down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="nope")

    source = BiorxivSource(_client(down, max_retries=0), servers=["biorxiv"], max_papers=10)
    try:
        source.fetch(date(2024, 1, 1), date(2024, 1, 2))
        raise AssertionError("expected failure")
    except RuntimeError as exc:
        assert "503" in str(exc)


def test_pubmed_query_and_xml():
    interests = [
        Interest(
            id="selex_aptamers",
            name="SELEX",
            description="",
            keywords=("SELEX", "aptamer"),
            enabled=True,
        )
    ]
    queries = _queries(interests, ["DNA origami"], ["Warrier T"], date(2026, 12, 1), date(2026, 12, 8))
    assert any("SELEX" in query and "aptamer" in query for query in queries)
    assert any("[Author]" in query and "Warrier T" in query for query in queries)
    xml = """<?xml version="1.0"?>
    <PubmedArticleSet>
      <PubmedArticle>
        <MedlineCitation>
          <PMID>123</PMID>
          <Article>
            <Journal><Title>Nature Methods</Title>
              <JournalIssue><PubDate><Year>2026</Year><Month>Dec</Month><Day>2</Day></PubDate></JournalIssue>
            </Journal>
            <ArticleTitle>An <i>aptamer</i> SELEX method</ArticleTitle>
            <Abstract><AbstractText Label="Results">We selected aptamers.</AbstractText></Abstract>
            <AuthorList>
              <Author><LastName>Warrier</LastName><ForeName>Tushar</ForeName></Author>
            </AuthorList>
          </Article>
        </MedlineCitation>
        <PubmedData>
          <History>
            <PubMedPubDate PubStatus="entrez"><Year>2026</Year><Month>12</Month><Day>2</Day></PubMedPubDate>
          </History>
          <ArticleIdList>
            <ArticleId IdType="pubmed">123</ArticleId>
            <ArticleId IdType="doi">10.1038/nmeth.1</ArticleId>
            <ArticleId IdType="pmc">PMC9</ArticleId>
          </ArticleIdList>
          <ReferenceList>
            <Reference>
              <ArticleIdList>
                <ArticleId IdType="pmc">PMC8238499</ArticleId>
                <ArticleId IdType="doi">10.1016/j.cell.2021.04.048</ArticleId>
              </ArticleIdList>
            </Reference>
          </ReferenceList>
        </PubmedData>
      </PubmedArticle>
    </PubmedArticleSet>
    """
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        seen["body"] = body
        if "esearch" in str(request.url):
            return httpx.Response(200, json={"esearchresult": {"idlist": ["123"]}})
        return httpx.Response(200, text=xml)

    source = PubmedSource(
        _client(handler),
        interests=interests,
        custom_keywords=[],
        authors=[],
        retmax=10,
        email="litradar@example.com",
        api_key=None,
    )
    result = source.fetch(date(2026, 12, 1), date(2026, 12, 8))
    assert len(result.papers) == 1
    paper = result.papers[0]
    assert paper.pmid == "123"
    assert paper.doi == "10.1038/nmeth.1"
    assert paper.pmcid == "PMC9"
    assert paper.authors == ["Tushar Warrier"]
    assert "aptamer" in paper.title
    assert "Results:" in paper.abstract
    assert "tool=litradar" in seen["body"] or "tool=litradar" in seen["body"].replace("%", "")


def test_rss_skips_corrections_and_reads_doi():
    rss = """<?xml version="1.0"?>
    <rss version="2.0" xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">
      <channel>
        <item>
          <title>Chromatin accessibility by ATAC-seq</title>
          <link>https://www.nature.com/articles/s1</link>
          <dc:creator>Ada Lovelace</dc:creator>
          <prism:doi>10.1038/s1</prism:doi>
          <prism:coverDate>2026-12-10</prism:coverDate>
          <prism:publicationName>Nature</prism:publicationName>
          <description>This abstract is long enough to count as real prose about chromatin accessibility and ATAC-seq in primary cells across several loci and replicates today.</description>
        </item>
        <item>
          <title>Author Correction: Chromatin accessibility by ATAC-seq</title>
          <link>https://www.nature.com/articles/s2</link>
          <prism:doi>10.1038/s2</prism:doi>
          <prism:coverDate>2026-12-10</prism:coverDate>
          <description>This abstract is long enough to count as real prose about chromatin accessibility and ATAC-seq in primary cells across several loci and replicates today.</description>
        </item>
      </channel>
    </rss>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=rss)

    papers = fetch_feed(
        _client(handler),
        journal_id="nature",
        journal_name="Nature",
        url="https://www.nature.com/nature.rss",
        start=date(2026, 12, 1),
        end=date(2026, 12, 14),
    )
    assert [paper.doi for paper in papers] == ["10.1038/s1"]
    assert papers[0].authors == ["Ada Lovelace"]
    assert "chromatin" in papers[0].abstract


def test_crossref_work_parser():
    paper = paper_from_work(
        {
            "DOI": "10.1038/s41586.1",
            "title": ["A <i>chromatin</i> paper"],
            "author": [{"given": "Ada", "family": "Lovelace"}],
            "container-title": ["Nature"],
            "issued": {"date-parts": [[2026, 12, 2]]},
            "abstract": "<jats:p>" + ("Chromatin accessibility was measured. " * 8) + "</jats:p>",
            "type": "journal-article",
        },
        source="nature",
    )
    assert paper is not None
    assert paper.doi == "10.1038/s41586.1"
    assert paper.authors == ["Ada Lovelace"]
    assert "<" not in paper.abstract
    assert paper.published == date(2026, 12, 2)


def test_jats_and_highlights_prefer_methods_and_figures():
    sections = parse_jats(JATS, base_url="https://www.biorxiv.org/content/10.1101/abc.full")
    kinds = {section.kind for section in sections}
    assert {"section", "figure", "table"} <= kinds
    assert all("reference" not in section.title.lower() for section in sections)
    assert all("ref-list" not in (section.section_id or "") for section in sections)
    interests = [item for item in DEFAULT_INTERESTS if item.id == "selex_aptamers"]
    highlights = select_highlights(sections, interests, Classifier(interests))
    assert highlights
    assert any(item.kind == "figure" for item in highlights)
    assert any("method" in item.title.lower() or "library" in item.title.lower() for item in highlights)
    assert highlights[0].url and highlights[0].url.startswith("https://www.biorxiv.org/")


def test_bioc_captions():
    payload = [
        {
            "documents": [
                {
                    "passages": [
                        {
                            "infons": {"section_type": "METHODS", "type": "title_1"},
                            "text": "Methods",
                        },
                        {
                            "infons": {"section_type": "METHODS", "type": "paragraph"},
                            "text": "Cells were profiled by ATAC-seq after a chromatin accessibility assay in duplicate wells.",
                        },
                        {
                            "infons": {"section_type": "FIG", "type": "fig_caption", "id": "Fig1"},
                            "text": "Figure 1. Chromatin accessibility at the promoter.",
                        },
                    ]
                }
            ]
        }
    ]
    sections = parse_bioc(payload, base_url="https://europepmc.org/articles/PMC1")
    assert any(section.kind == "figure" and section.section_id == "Fig1" for section in sections)
    assert any(section.is_methods for section in sections)


def test_paywalled_papers_stay_on_the_abstract():
    paper = Paper(
        title="A closed paper",
        abstract="Only the abstract is available for this paywalled article about chromatin.",
        authors=["Ada Lovelace"],
        source="nature",
        url="https://doi.org/10.1038/closed",
        doi="10.1038/closed",
        open_access=False,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"should not fetch {request.url}")

    full = fetch_fulltext(_client(handler), paper)
    assert full.status == "abstract"
    assert "abstract" in full.note.lower()
    assert full.sections == []


def test_preprint_jats_is_full_text():
    reset_jats_block()
    paper = Paper(
        title="An open preprint",
        abstract="abstract",
        authors=[],
        source="biorxiv",
        url="https://doi.org/10.1101/abc",
        doi="10.1101/abc",
        jatsxml="https://www.biorxiv.org/content/10.1101/abc.source.xml",
        version="1",
        open_access=True,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=JATS)

    full = fetch_fulltext(_client(handler), paper)
    assert full.status == "full"
    assert "preprint" in full.note.lower()
    assert full.sections


def test_jats_429_blocks_later_downloads():
    reset_jats_block()
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(429, text="limited", headers={"retry-after": "90"})

    paper = Paper(
        title="An open preprint",
        abstract="abstract",
        authors=[],
        source="biorxiv",
        url="https://doi.org/10.1101/abc",
        doi="10.1101/abc",
        jatsxml="https://www.biorxiv.org/content/10.1101/abc.source.xml",
        open_access=False,
    )
    client = _client(handler, max_retries=0)
    first = fetch_fulltext(client, paper)
    second = fetch_fulltext(client, paper)
    assert calls["n"] == 1
    assert first.status == "abstract"
    assert "429" in first.note
    assert "skipped" in second.note.lower()
    reset_jats_block()
    client.close()


def _client(handler, max_retries: int = 2) -> HttpClient:
    return HttpClient(
        user_agent="litradar-test",
        transport=httpx.MockTransport(handler),
        sleep=lambda _seconds: None,
        min_interval=0,
        max_retries=max_retries,
        max_retry_wait=0,
    )


def pytest_raises(exc_type):
    import pytest

    return pytest.raises(exc_type)
