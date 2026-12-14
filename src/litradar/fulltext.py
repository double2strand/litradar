"""Open full text: bioRxiv JATS, Europe PMC, and PubMed Central BioC.

Paywalled publisher HTML is never fetched. If no open full text is available,
callers get an explicit abstract-only note.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote

from litradar.http import HttpClient, HttpError
from litradar.models import DocSection, FullText, Highlight, Paper
from litradar.taxonomy import Classifier, Interest
from litradar.textutil import normalize_doi, snippet_around, strip_markup

logger = logging.getLogger(__name__)

# bioRxiv's CDN rate-limits JATS by IP. After one 429, stop for the rest of the run.
_jats_blocked = False


def reset_jats_block() -> None:
    global _jats_blocked
    _jats_blocked = False

EPMC_SEARCH = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
EPMC_FULLTEXT = "https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML"
BIOC = "https://www.ncbi.nlm.nih.gov/research/bionlp/RESTful/pmcoa.cgi/BioC_json/{pmcid}/unicode"
OA_FCGI = "https://www.ncbi.nlm.nih.gov/pmc/utils/oa/oa.fcgi"

_SKIP_SECTION = re.compile(
    r"\b(references|bibliography|acknowledg|funding|competing interest|author contribution|"
    r"data availability|code availability|abbreviation|supplementary information|peer review|"
    r"ethics|consent|publisher.?s note)\b",
    re.I,
)
_XML_START = re.compile(r"^\s*(<\?xml|<article|<!DOCTYPE)", re.I)


class EuropePmcRecord:
    def __init__(
        self,
        *,
        pmcid: str | None,
        is_open_access: bool,
        abstract: str,
        in_epmc: bool,
    ) -> None:
        self.pmcid = pmcid
        self.is_open_access = is_open_access
        self.abstract = abstract
        self.in_epmc = in_epmc
        self.in_pmc = False


def enrich_metadata(http: HttpClient, paper: Paper, *, mailto: str) -> None:
    """Fill a missing abstract, PMCID, and open-access flag for a shortlisted paper."""
    if paper.doi or paper.pmid:
        try:
            record = lookup_europepmc(http, paper)
        except (HttpError, RuntimeError, ValueError) as exc:
            logger.info("Europe PMC lookup failed for %s: %s", paper.doi or paper.pmid, exc)
            record = None
        if record:
            _apply_epmc(paper, record)
            if len(record.abstract) > len(paper.abstract):
                paper.abstract = record.abstract
    if paper.doi and len(paper.abstract) < 200:
        from litradar.sources.crossref import fetch_abstract

        abstract = fetch_abstract(http, paper.doi, mailto=mailto)
        if abstract and len(abstract) > len(paper.abstract):
            paper.abstract = abstract


def fetch_fulltext(http: HttpClient, paper: Paper) -> FullText:
    global _jats_blocked
    notes: list[str] = []
    base = _base_url(paper)
    if _is_preprint(paper) and paper.jatsxml and not _jats_blocked:
        try:
            response = http.get(paper.jatsxml, max_retries=0, max_retry_wait=0)
        except HttpError as exc:
            notes.append(f"preprint JATS: {exc}")
        else:
            if response.status_code == 429:
                _jats_blocked = True
                notes.append(
                    "preprint JATS HTTP 429; further bioRxiv full-text downloads are skipped for this run"
                )
            elif response.status_code == 200 and _is_xml(response.text):
                sections = parse_jats(response.text, base_url=base)
                if sections:
                    return FullText(
                        status="full",
                        note="Open preprint full text (JATS from bioRxiv/medRxiv).",
                        base_url=base,
                        sections=sections,
                    )
                notes.append("preprint JATS contained no sections")
            else:
                notes.append(f"preprint JATS HTTP {response.status_code}")
    elif _is_preprint(paper) and paper.jatsxml and _jats_blocked:
        notes.append("preprint JATS skipped after an earlier HTTP 429")

    record: EuropePmcRecord | None = None
    if paper.open_access is None or (paper.open_access and not paper.pmcid):
        try:
            record = lookup_europepmc(http, paper)
        except (HttpError, RuntimeError, ValueError) as exc:
            notes.append(f"Europe PMC lookup: {exc}")
        if record:
            _apply_epmc(paper, record)
    open_access = bool(paper.open_access)
    pmcid = paper.pmcid
    if pmcid and not open_access:
        if _oa_service_available(http, pmcid):
            open_access = True
            paper.open_access = True
    if open_access and pmcid:
        epmc_base = f"https://europepmc.org/articles/{pmcid}"
        try:
            response = http.get(EPMC_FULLTEXT.format(pmcid=pmcid), max_retries=2, max_retry_wait=8)
        except HttpError as exc:
            notes.append(f"Europe PMC full text: {exc}")
        else:
            if response.status_code == 200 and _is_xml(response.text):
                sections = parse_jats(response.text, base_url=epmc_base)
                if sections:
                    return FullText(
                        status="full",
                        note="Open full text via Europe PMC.",
                        base_url=epmc_base,
                        sections=sections,
                    )
            else:
                notes.append(f"Europe PMC full text HTTP {response.status_code}")
        try:
            response = http.get(
                BIOC.format(pmcid=pmcid),
                headers={"Accept": "application/json"},
                max_retries=1,
                max_retry_wait=8,
            )
        except HttpError as exc:
            notes.append(f"PMC BioC: {exc}")
        else:
            if response.status_code == 200:
                try:
                    payload = response.json()
                except HttpError as exc:
                    notes.append(f"PMC BioC: {exc}")
                else:
                    sections = parse_bioc(payload, base_url=epmc_base)
                    if sections:
                        return FullText(
                            status="full",
                            note="Open full text via the PubMed Central BioC API.",
                            base_url=epmc_base,
                            sections=sections,
                        )
            else:
                notes.append(f"PMC BioC HTTP {response.status_code}")

    if _is_preprint(paper):
        detail = "; ".join(notes) if notes else "the JATS file was not available"
        return FullText(
            status="abstract",
            note=(
                "This is an open preprint, but the full text could not be retrieved "
                f"({detail}). The summary is based on the abstract only."
            ),
            base_url=base,
            sections=[],
        )
    if notes:
        logger.info("full text unavailable for %s: %s", paper.doi or paper.title, "; ".join(notes))
    return FullText(
        status="abstract",
        note=(
            "No openly available full text was found. The paper looks paywalled or is not in "
            "an open archive (bioRxiv JATS, Europe PMC, or PubMed Central OA). "
            "This alert uses the abstract only; methods, figures, and tables were not read."
        ),
        base_url=paper.url,
        sections=[],
    )


def lookup_europepmc(http: HttpClient, paper: Paper) -> EuropePmcRecord | None:
    if paper.doi:
        query = f"DOI:{paper.doi}"
    elif paper.pmid:
        query = f"EXT_ID:{paper.pmid} AND SRC:MED"
    else:
        return None
    response = http.get(
        EPMC_SEARCH,
        params={"query": query, "format": "json", "resultType": "core", "pageSize": "1"},
        headers={"Accept": "application/json"},
        max_retries=2,
        max_retry_wait=8,
    )
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code} from Europe PMC search")
    payload = response.json()
    if not isinstance(payload, dict):
        return None
    results = (payload.get("resultList") or {}).get("result") or []
    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        return None
    hit = results[0]
    if not _epmc_hit_matches(hit, paper):
        return None
    pmcid = str(hit.get("pmcid") or "").strip() or None
    abstract = strip_markup(str(hit.get("abstractText") or ""))
    record = EuropePmcRecord(
        pmcid=pmcid,
        is_open_access=str(hit.get("isOpenAccess") or "").upper() == "Y",
        abstract=abstract,
        in_epmc=str(hit.get("inEPMC") or "").upper() == "Y",
    )
    record.in_pmc = str(hit.get("inPMC") or "").upper() == "Y"
    return record


def _epmc_hit_matches(hit: dict, paper: Paper) -> bool:
    hit_doi = normalize_doi(str(hit.get("doi") or ""))
    want_doi = normalize_doi(paper.doi)
    if want_doi and hit_doi and hit_doi != want_doi:
        return False
    hit_pmid = str(hit.get("pmid") or "").strip()
    if not hit_pmid and str(hit.get("source") or "").upper() == "MED":
        hit_pmid = str(hit.get("id") or "").strip()
    if paper.pmid and hit_pmid and hit_pmid != paper.pmid:
        return False
    if want_doi and not hit_doi and paper.pmid and hit_pmid != paper.pmid:
        return False
    return bool(want_doi or paper.pmid)


def _apply_epmc(paper: Paper, record: EuropePmcRecord) -> None:
    paper.open_access = record.is_open_access
    if record.pmcid:
        paper.pmcid = record.pmcid
    elif not record.in_pmc:
        # The lookup is this article, and Europe PMC says it is not in PMC.
        # Drop a PMCID that was copied from a cited reference.
        paper.pmcid = None


def _oa_service_available(http: HttpClient, pmcid: str) -> bool:
    """Ask the PMC OA service. A 404 is common and is not treated as success."""
    try:
        response = http.get(OA_FCGI, params={"id": pmcid}, max_retries=0, max_retry_wait=0)
    except HttpError:
        return False
    if response.status_code != 200:
        return False
    text = response.text.lower()
    return "<error" not in text and ("<link" in text or "oa_package" in text)


def parse_jats(xml_text: str, *, base_url: str | None) -> list[DocSection]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    sections: list[DocSection] = []
    for sec in _iter_local(root, "sec"):
        title = _child_text(sec, "title") or "Section"
        sec_id = sec.attrib.get("id") or ""
        sec_type = sec.attrib.get("sec-type") or ""
        if _SKIP_SECTION.search(title) or _is_reference_id(sec_id, sec_type):
            continue
        text = _direct_text(sec)
        if len(text) < 40:
            continue
        sec_id = sec_id or None
        sections.append(
            DocSection(
                kind="section",
                title=title,
                text=text,
                url=_anchor(base_url, sec_id),
                section_id=sec_id,
                sec_type=sec_type,
            )
        )
    for fig in _iter_local(root, "fig"):
        label = _child_text(fig, "label") or "Figure"
        caption = _child_text(fig, "caption")
        if not caption:
            continue
        fig_id = fig.attrib.get("id")
        sections.append(
            DocSection(
                kind="figure",
                title=label,
                text=caption,
                url=_anchor(base_url, fig_id),
                section_id=fig_id,
            )
        )
    for table in _iter_local(root, "table-wrap"):
        label = _child_text(table, "label") or "Table"
        caption = _child_text(table, "caption")
        if not caption:
            continue
        table_id = table.attrib.get("id")
        sections.append(
            DocSection(
                kind="table",
                title=label,
                text=caption,
                url=_anchor(base_url, table_id),
                section_id=table_id,
            )
        )
    return sections


def parse_bioc(payload: object, *, base_url: str | None) -> list[DocSection]:
    passages = _bioc_passages(payload)
    sections: list[DocSection] = []
    current_title = ""
    current_type = ""
    current_id = None
    buffer: list[str] = []

    def flush() -> None:
        nonlocal buffer, current_title, current_type, current_id
        text = strip_markup(" ".join(buffer))
        title = current_title or current_type or "Section"
        if text and len(text) >= 40 and not _SKIP_SECTION.search(title):
            sections.append(
                DocSection(
                    kind="section",
                    title=title,
                    text=text,
                    url=_anchor(base_url, current_id),
                    section_id=current_id,
                    sec_type=current_type,
                )
            )
        buffer = []

    for passage in passages:
        infons = passage.get("infons") or {}
        if not isinstance(infons, dict):
            continue
        kind = str(infons.get("type") or "")
        sec_type = str(infons.get("section_type") or "")
        text = str(passage.get("text") or "")
        if kind in {"fig_caption", "fig_title_caption"}:
            flush()
            fig_id = str(infons.get("id") or "") or None
            sections.append(
                DocSection(
                    kind="figure",
                    title=fig_id or "Figure",
                    text=strip_markup(text),
                    url=_anchor(base_url, fig_id),
                    section_id=fig_id,
                    sec_type="FIG",
                )
            )
            continue
        if kind in {"table_caption", "table_title_caption"}:
            flush()
            table_id = str(infons.get("id") or "") or None
            sections.append(
                DocSection(
                    kind="table",
                    title=table_id or "Table",
                    text=strip_markup(text),
                    url=_anchor(base_url, table_id),
                    section_id=table_id,
                    sec_type="TABLE",
                )
            )
            continue
        if kind.startswith("title"):
            flush()
            current_title = strip_markup(text)
            current_type = sec_type
            current_id = str(infons.get("id") or "") or None
            continue
        if kind == "paragraph" and sec_type not in {"REF", "AUTH_CONT", "COMP_INT", "ACK_FUND", "TITLE"}:
            if sec_type and sec_type != current_type and buffer:
                flush()
                current_type = sec_type
            buffer.append(text)
    flush()
    return [section for section in sections if section.text]


def select_highlights(
    sections: list[DocSection],
    interests: list[Interest],
    classifier: Classifier,
    *,
    limit: int = 4,
) -> list[Highlight]:
    keywords: list[str] = []
    seen_terms: set[str] = set()
    for interest in interests:
        if not interest.enabled:
            continue
        for keyword in interest.all_keywords():
            if keyword.lower() in seen_terms:
                continue
            seen_terms.add(keyword.lower())
            keywords.append(keyword)
    scored: list[Highlight] = []
    for section in sections:
        if section.kind == "section" and (
            _SKIP_SECTION.search(section.title) or _is_reference_id(section.section_id or "", section.sec_type)
        ):
            continue
        if section.text.lower().count("doi:") >= 3 or section.text.lower().count("doi.org") >= 3:
            continue
        blob = f"{section.title}\n{section.text}"
        hits = classifier.matching_terms(blob, keywords)
        if not hits:
            continue
        from litradar.taxonomy import keyword_score

        score = keyword_score(hits)
        if section.kind == "section" and section.is_methods:
            score = min(1.0, score * 1.2 + 0.05)
        elif section.kind in {"figure", "table"}:
            score = min(1.0, score + 0.04)
        scored.append(
            Highlight(
                kind=section.kind,
                title=section.title,
                snippet=snippet_around(section.text, hits),
                url=section.url,
                score=score,
                terms=hits[:8],
            )
        )
    scored.sort(key=lambda item: item.score, reverse=True)
    chosen: list[Highlight] = []
    seen: set[tuple[str, str]] = set()

    def take(kind: str | None) -> None:
        for highlight in scored:
            key = (highlight.kind, highlight.title)
            if key in seen:
                continue
            if kind is not None and highlight.kind != kind:
                continue
            chosen.append(highlight)
            seen.add(key)
            return

    take("section")
    # Prefer a methods section when one scored at all.
    for highlight in scored:
        if highlight.kind == "section" and any(
            token in highlight.title.lower() for token in ("method", "material", "protocol", "experimental")
        ):
            key = (highlight.kind, highlight.title)
            if key not in seen:
                chosen.append(highlight)
                seen.add(key)
            break
    take("figure")
    take("table")
    for highlight in scored:
        if len(chosen) >= limit:
            break
        key = (highlight.kind, highlight.title)
        if key in seen:
            continue
        chosen.append(highlight)
        seen.add(key)
    return chosen[:limit]


def _is_reference_id(section_id: str, sec_type: str) -> bool:
    blob = f"{section_id} {sec_type}".lower()
    return "ref-list" in blob or "references" in blob or sec_type.lower() in {"ref", "ref-list"}


def _bioc_passages(payload: object) -> list[dict]:
    documents = payload
    if isinstance(payload, list) and payload:
        documents = payload[0].get("documents") if isinstance(payload[0], dict) else None
    if isinstance(documents, list) and documents and isinstance(documents[0], dict):
        passages = documents[0].get("passages") or []
        return [item for item in passages if isinstance(item, dict)]
    if isinstance(payload, dict):
        passages = payload.get("passages")
        if isinstance(passages, list):
            return [item for item in passages if isinstance(item, dict)]
    return []


def _iter_local(root: ET.Element, name: str):
    for element in root.iter():
        if _local(element.tag) == name:
            yield element


def _local(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[-1]
    if ":" in tag:
        return tag.split(":", 1)[-1]
    return tag


def _child_text(element: ET.Element, name: str) -> str:
    for child in list(element):
        if _local(child.tag) == name:
            return strip_markup("".join(child.itertext()))
    return ""


def _direct_text(element: ET.Element) -> str:
    chunks: list[str] = []
    for child in list(element):
        if _local(child.tag) in {"title", "sec", "fig", "table-wrap", "table"}:
            continue
        chunks.append(strip_markup("".join(child.itertext())))
    return strip_markup(" ".join(chunks))


def _anchor(base_url: str | None, fragment: str | None) -> str | None:
    if not base_url:
        return None
    if fragment:
        return f"{base_url}#{quote(fragment, safe='')}"
    return base_url


def _is_xml(text: str) -> bool:
    return bool(_XML_START.search(text or ""))


def _is_preprint(paper: Paper) -> bool:
    if paper.source in {"biorxiv", "medrxiv"}:
        return True
    return bool(paper.doi and paper.doi.startswith("10.1101/"))


def _base_url(paper: Paper) -> str | None:
    if paper.pmcid:
        return f"https://europepmc.org/articles/{paper.pmcid}"
    if paper.doi and paper.doi.startswith("10.1101/"):
        version = paper.version or "1"
        return f"https://www.biorxiv.org/content/{paper.doi}v{version}.full"
    return paper.url or None

