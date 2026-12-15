"""PubMed via NCBI E-utilities.

Without NCBI_API_KEY, NCBI asks for at most 3 requests per second. The shared
HTTP client paces every request. Pass the key as the NCBI_API_KEY environment
variable (never in config.yaml).
"""

from __future__ import annotations

import logging
import os
import xml.etree.ElementTree as ET
from datetime import date

from litradar.http import HttpClient, HttpError
from litradar.models import Paper
from litradar.sources.base import SourceResult
from litradar.taxonomy import Interest
from litradar.textutil import normalize_doi, parse_date, strip_markup

logger = logging.getLogger(__name__)

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
_TERMS_PER_INTEREST = 6


class PubmedSource:
    name = "pubmed"

    def __init__(
        self,
        http: HttpClient,
        *,
        interests: list[Interest],
        custom_keywords: list[str],
        authors: list[str],
        retmax: int,
        email: str,
        api_key: str | None = None,
    ) -> None:
        self.http = http
        self.interests = interests
        self.custom_keywords = custom_keywords
        self.authors = authors
        self.retmax = retmax
        self.email = email
        self.api_key = api_key if api_key is not None else os.environ.get("NCBI_API_KEY", "").strip() or None

    def fetch(self, start: date, end: date) -> SourceResult:
        queries = _queries(self.interests, self.custom_keywords, self.authors, start, end)
        if not queries:
            return SourceResult(warnings=["pubmed: no keywords or authors to search"])
        pmids: list[str] = []
        warnings: list[str] = []
        for query in queries:
            try:
                found = self._search(query)
            except (HttpError, RuntimeError, ValueError) as exc:
                warnings.append(f"pubmed search failed: {exc}")
                logger.warning("PubMed search failed: %s", exc)
                continue
            for pmid in found:
                if pmid not in pmids:
                    pmids.append(pmid)
        if not pmids and warnings:
            raise RuntimeError("; ".join(warnings))
        papers: list[Paper] = []
        for offset in range(0, len(pmids), 80):
            batch = pmids[offset : offset + 80]
            try:
                papers.extend(self._fetch(batch))
            except (HttpError, RuntimeError, ET.ParseError, ValueError) as exc:
                warnings.append(f"pubmed fetch failed for {len(batch)} ids: {exc}")
                logger.warning("PubMed efetch failed: %s", exc)
        if not papers and warnings and pmids:
            raise RuntimeError("; ".join(warnings))
        logger.info("pubmed returned %s papers", len(papers))
        return SourceResult(papers=papers, warnings=warnings)

    def _common_params(self) -> dict[str, str]:
        params = {"tool": "litradar", "email": self.email}
        if self.api_key:
            params["api_key"] = self.api_key
        return params

    def _search(self, query: str) -> list[str]:
        data = {
            "db": "pubmed",
            "term": query,
            "retmax": str(self.retmax),
            "retmode": "json",
            "sort": "relevance",
            **self._common_params(),
        }
        response = self.http.post(f"{EUTILS}/esearch.fcgi", data=data)
        if response.status_code != 200:
            snippet = " ".join(response.text.split())[:180]
            raise RuntimeError(f"HTTP {response.status_code} from esearch: {snippet}")
        payload = response.json()
        if not isinstance(payload, dict):
            raise RuntimeError("esearch did not return an object")
        if payload.get("error"):
            raise RuntimeError(str(payload["error"]))
        result = payload.get("esearchresult") or {}
        if not isinstance(result, dict):
            raise RuntimeError("esearch result missing")
        if result.get("errorlist") or (isinstance(result.get("ERROR"), str)):
            raise RuntimeError(str(result.get("ERROR") or result.get("errorlist")))
        id_list = result.get("idlist") or []
        if not isinstance(id_list, list):
            return []
        return [str(pmid) for pmid in id_list if str(pmid).isdigit()]

    def _fetch(self, pmids: list[str]) -> list[Paper]:
        if not pmids:
            return []
        data = {
            "db": "pubmed",
            "id": ",".join(pmids),
            "retmode": "xml",
            **self._common_params(),
        }
        response = self.http.post(f"{EUTILS}/efetch.fcgi", data=data)
        if response.status_code != 200:
            snippet = " ".join(response.text.split())[:180]
            raise RuntimeError(f"HTTP {response.status_code} from efetch: {snippet}")
        if "<ERROR" in response.text[:500].upper() and "<PubmedArticle" not in response.text:
            snippet = " ".join(response.text.split())[:180]
            raise RuntimeError(f"efetch error: {snippet}")
        root = ET.fromstring(response.text)
        papers: list[Paper] = []
        for article in root.findall("PubmedArticle"):
            paper = _paper_from_article(article)
            if paper:
                papers.append(paper)
        return papers


def _queries(
    interests: list[Interest],
    custom_keywords: list[str],
    authors: list[str],
    start: date,
    end: date,
) -> list[str]:
    date_clause = f'("{start:%Y/%m/%d}"[EDAT] : "{end:%Y/%m/%d}"[EDAT])'
    queries: list[str] = []
    # One query per interest so a common term cannot crowd a rarer topic out of retmax.
    for interest in interests:
        if not interest.enabled:
            continue
        terms = [
            f"{_quote_term(keyword)}[Title/Abstract]"
            for keyword in list(interest.all_keywords())[:_TERMS_PER_INTEREST]
        ]
        if terms:
            queries.append("(" + " OR ".join(terms) + ") AND " + date_clause)
    custom_terms = [f"{_quote_term(keyword)}[Title/Abstract]" for keyword in custom_keywords]
    if custom_terms:
        queries.append("(" + " OR ".join(custom_terms) + ") AND " + date_clause)
    for author in authors:
        author = author.strip()
        if author:
            queries.append(f"{_quote_term(author)}[Author] AND {date_clause}")
    return queries


def _quote_term(term: str) -> str:
    cleaned = " ".join(term.replace('"', " ").split())
    return f'"{cleaned}"'


def _paper_from_article(article: ET.Element) -> Paper | None:
    medline = article.find("MedlineCitation")
    if medline is None:
        return None
    art = medline.find("Article")
    if art is None:
        return None
    title = strip_markup("".join(art.findtext("ArticleTitle", default="") or ""))
    title = "".join(art.find("ArticleTitle").itertext()) if art.find("ArticleTitle") is not None else title
    title = strip_markup(title)
    if not title:
        return None
    pmid = (medline.findtext("PMID") or "").strip() or None
    abstract_node = art.find("Abstract")
    abstract_parts: list[str] = []
    if abstract_node is not None:
        for node in abstract_node.findall("AbstractText"):
            label = node.attrib.get("Label")
            text = strip_markup("".join(node.itertext()))
            if not text:
                continue
            abstract_parts.append(f"{label}: {text}" if label else text)
    authors: list[str] = []
    for author in art.findall("./AuthorList/Author"):
        collective = (author.findtext("CollectiveName") or "").strip()
        if collective:
            authors.append(collective)
            continue
        last = (author.findtext("LastName") or "").strip()
        fore = (author.findtext("ForeName") or author.findtext("Initials") or "").strip()
        if last and fore:
            authors.append(f"{fore} {last}")
        elif last:
            authors.append(last)
    doi = None
    pmcid = None
    # Only the article's own id list. ReferenceList also contains ArticleId
    # elements, and taking those attaches a cited paper's full text.
    for node in article.findall("./PubmedData/ArticleIdList/ArticleId"):
        id_type = (node.attrib.get("IdType") or "").lower()
        value = (node.text or "").strip()
        if id_type == "doi":
            doi = normalize_doi(value)
        elif id_type == "pmc" and value:
            pmcid = value if value.upper().startswith("PMC") else f"PMC{value}"
    if doi is None:
        for node in art.findall("ELocationID"):
            if (node.attrib.get("EIdType") or "").lower() == "doi":
                doi = normalize_doi(node.text or "")
                break
    journal = strip_markup(art.findtext("./Journal/Title") or "") or None
    published = _article_date(article) or _journal_date(art)
    url = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else (f"https://doi.org/{doi}" if doi else "")
    return Paper(
        title=title,
        abstract=" ".join(abstract_parts),
        authors=authors,
        source="pubmed",
        url=url,
        doi=doi,
        pmid=pmid,
        pmcid=pmcid,
        journal=journal,
        published=published,
    )


def _article_date(article: ET.Element) -> date | None:
    for status in ("pubmed", "entrez"):
        for node in article.findall(".//PubMedPubDate"):
            if node.attrib.get("PubStatus") == status:
                parsed = _ymd(node)
                if parsed:
                    return parsed
    return None


def _journal_date(art: ET.Element) -> date | None:
    node = art.find("./Journal/JournalIssue/PubDate")
    if node is None:
        return None
    return _ymd(node)


def _ymd(node: ET.Element) -> date | None:
    year = (node.findtext("Year") or "").strip()
    month = (node.findtext("Month") or "1").strip()
    day = (node.findtext("Day") or "1").strip()
    if not year.isdigit():
        return parse_date(node.findtext("MedlineDate"))
    month_num = int(month) if month.isdigit() else _month_name(month)
    if month_num is None:
        month_num = 1
    day_num = int(day) if day.isdigit() else 1
    try:
        return date(int(year), month_num, day_num)
    except ValueError:
        return None


def _month_name(value: str) -> int | None:
    names = {
        "jan": 1,
        "feb": 2,
        "mar": 3,
        "apr": 4,
        "may": 5,
        "jun": 6,
        "jul": 7,
        "aug": 8,
        "sep": 9,
        "oct": 10,
        "nov": 11,
        "dec": 12,
    }
    return names.get(value[:3].lower())
