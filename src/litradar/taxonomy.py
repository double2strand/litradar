"""Life-sciences taxonomy and keyword / TF-IDF scoring.

Keyword hits decide whether a paper belongs to a topic. A tiny in-process
TF-IDF (no model download, no paid API) then boosts papers whose wording is
closer to that topic's vocabulary.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field

from litradar.textutil import normalize_match_text

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9\-]{1,}")


@dataclass(frozen=True)
class Interest:
    id: str
    name: str
    description: str
    keywords: tuple[str, ...]
    weight: float = 1.0
    enabled: bool = True
    extra_keywords: tuple[str, ...] = ()

    def all_keywords(self) -> tuple[str, ...]:
        seen: list[str] = []
        for keyword in (*self.keywords, *self.extra_keywords):
            cleaned = keyword.strip()
            if cleaned and cleaned.lower() not in {item.lower() for item in seen}:
                seen.append(cleaned)
        return tuple(seen)


@dataclass
class CategoryScore:
    interest: Interest
    score: float
    keyword_score: float
    tfidf: float
    hits: list[str] = field(default_factory=list)


def _compile_phrase(phrase: str) -> re.Pattern[str]:
    norm = normalize_match_text(phrase)
    parts = [part for part in re.split(r"[\s\-–—/]+", norm) if part]
    if not parts:
        return re.compile(r"(?!x)x")
    last = parts[-1]
    plural = r"(?:es|s)?" if len(last) >= 4 else ""
    if len(parts) == 1:
        core = re.escape(parts[0]) + plural
    else:
        core = (
            r"[\s\-–—/]+".join(re.escape(part) for part in parts[:-1])
            + r"[\s\-–—/]+"
            + re.escape(last)
            + plural
        )
    return re.compile(rf"(?<![a-z0-9]){core}(?![a-z0-9])")


def keyword_weight(keyword: str) -> float:
    parts = [part for part in re.split(r"[\s\-–—/]+", keyword.strip()) if part]
    if len(parts) >= 2:
        return 2.0
    if keyword.strip().isupper() and 2 <= len(keyword.strip()) <= 8:
        return 1.6
    if len(keyword.strip()) <= 3:
        return 0.7
    return 1.0


def keyword_score(hits: list[str]) -> float:
    if not hits:
        return 0.0
    raw = sum(keyword_weight(hit) for hit in hits)
    return 1.0 - math.exp(-raw / 2.5)


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(normalize_match_text(text))


class TfidfIndex:
    """Cosine similarity of a paper against each interest's own vocabulary."""

    def __init__(self, interests: list[Interest]) -> None:
        docs: dict[str, Counter[str]] = {}
        df: Counter[str] = Counter()
        for interest in interests:
            blob = " ".join(
                [
                    interest.name,
                    interest.description,
                    " ".join(interest.all_keywords()),
                    " ".join(interest.all_keywords()),
                ]
            )
            counts = Counter(_tokens(blob))
            docs[interest.id] = counts
            df.update(counts.keys())
        self._n = max(1, len(interests))
        self._idf = {token: math.log((1 + self._n) / (1 + count)) + 1.0 for token, count in df.items()}
        self._vecs: dict[str, dict[str, float]] = {}
        self._norms: dict[str, float] = {}
        for interest_id, counts in docs.items():
            vec = {token: (1 + math.log(count)) * self._idf.get(token, 0.0) for token, count in counts.items()}
            self._vecs[interest_id] = vec
            self._norms[interest_id] = math.sqrt(sum(value * value for value in vec.values())) or 1.0

    def similarities(self, text: str) -> dict[str, float]:
        counts = Counter(token for token in _tokens(text) if token in self._idf)
        if not counts:
            return {interest_id: 0.0 for interest_id in self._vecs}
        vec = {token: (1 + math.log(count)) * self._idf[token] for token, count in counts.items()}
        norm = math.sqrt(sum(value * value for value in vec.values())) or 1.0
        scores: dict[str, float] = {}
        for interest_id, doc_vec in self._vecs.items():
            dot = sum(weight * vec[token] for token, weight in doc_vec.items() if token in vec)
            scores[interest_id] = dot / (norm * self._norms[interest_id])
        return scores


@dataclass
class _CompiledInterest:
    interest: Interest
    patterns: list[tuple[str, re.Pattern[str]]]


class Classifier:
    def __init__(self, interests: list[Interest]) -> None:
        self.interests = interests
        self._compiled = [
            _CompiledInterest(
                interest,
                [(keyword, _compile_phrase(keyword)) for keyword in interest.all_keywords()],
            )
            for interest in interests
        ]
        self._tfidf = TfidfIndex(interests)

    def score_text(self, title: str, abstract: str = "") -> list[CategoryScore]:
        # Title is repeated so TF-IDF treats the title as more informative than the abstract.
        blob = normalize_match_text(f"{title}\n{title}\n{title}\n{abstract}")
        sims = self._tfidf.similarities(blob)
        scored: list[CategoryScore] = []
        for compiled in self._compiled:
            hits = [keyword for keyword, pattern in compiled.patterns if pattern.search(blob)]
            kw = keyword_score(hits)
            tfidf = sims.get(compiled.interest.id, 0.0)
            if not hits:
                combined = 0.0
            else:
                # Title-only hits are already in `blob`. A title match is worth more
                # because we search the title three times only for TF-IDF; keyword
                # hits are binary. Boost when the hit is in the title itself.
                title_norm = normalize_match_text(title)
                title_hits = [
                    keyword for keyword, pattern in compiled.patterns if pattern.search(title_norm)
                ]
                boost = 0.08 * len(title_hits)
                combined = min(1.0, 0.82 * kw + 0.18 * tfidf + boost)
            if combined <= 0:
                continue
            scored.append(
                CategoryScore(
                    interest=compiled.interest,
                    score=combined,
                    keyword_score=kw,
                    tfidf=tfidf,
                    hits=hits,
                )
            )
        scored.sort(key=lambda item: item.score, reverse=True)
        return scored

    def matching_terms(self, text: str, keywords: list[str] | tuple[str, ...]) -> list[str]:
        blob = normalize_match_text(text)
        hits = []
        for keyword in keywords:
            if _compile_phrase(keyword).search(blob):
                hits.append(keyword)
        return hits


def _interest(
    id_: str,
    name: str,
    description: str,
    keywords: list[str],
    *,
    weight: float = 1.0,
    enabled: bool = False,
) -> Interest:
    return Interest(
        id=id_,
        name=name,
        description=description,
        keywords=tuple(keywords),
        weight=weight,
        enabled=enabled,
    )


# Default life-sciences taxonomy. The six reading-list topics are enabled;
# the rest are available to turn on from config.yaml and are still used as
# secondary labels when a paper matches them.
DEFAULT_INTERESTS: tuple[Interest, ...] = (
    _interest(
        "selex_aptamers",
        "SELEX & aptamers",
        "In vitro selection of nucleic-acid aptamers, SELEX variants, and aptamer reagents.",
        [
            "SELEX",
            "aptamer",
            "systematic evolution of ligands",
            "HT-SELEX",
            "cell-SELEX",
            "Capture-SELEX",
            "genomic SELEX",
            "SELEX-seq",
            "DNA aptamer",
            "RNA aptamer",
            "nucleic acid aptamer",
            "XNA aptamer",
            "SOMAmer",
            "spiegelmer",
            "aptamer selection",
            "ligand selection",
        ],
        weight=1.7,
        enabled=True,
    ),
    _interest(
        "tf_dna_binding",
        "TF-DNA binding / specificity",
        "Transcription-factor DNA binding, specificity, motifs, and binding assays.",
        [
            "transcription factor",
            "DNA binding specificity",
            "DNA-binding specificity",
            "DNA-binding domain",
            "protein-DNA binding",
            "protein-DNA interaction",
            "motif discovery",
            "position weight matrix",
            "sequence specificity",
            "SELEX-seq",
            "Spec-seq",
            "Bind-n-Seq",
            "HT-SELEX",
            "DAP-seq",
            "ChIP-seq",
            "CUT&Tag",
            "CUT&RUN",
            "pioneer factor",
            "zinc finger",
            "homeodomain",
            "bHLH",
            "cis-regulatory",
            "enhancer grammar",
            "binding affinity",
        ],
        weight=1.6,
        enabled=True,
    ),
    _interest(
        "epigenetics_chromatin",
        "Epigenetics & chromatin",
        "Chromatin state, histone marks, DNA methylation, accessibility, and 3D genome.",
        [
            "epigenetic",
            "chromatin",
            "histone modification",
            "histone methylation",
            "histone acetylation",
            "DNA methylation",
            "CpG methylation",
            "chromatin accessibility",
            "ATAC-seq",
            "nucleosome",
            "Hi-C",
            "Micro-C",
            "3D genome",
            "Polycomb",
            "heterochromatin",
            "chromatin remodeling",
            "ChIP-seq",
            "CUT&Tag",
            "bisulfite sequencing",
            "single-cell ATAC",
            "enhancer",
            "promoter",
        ],
        weight=1.4,
        enabled=True,
    ),
    _interest(
        "ngs_methods",
        "NGS & sequencing methods",
        "Sequencing technologies, library preparation, and assay methods.",
        [
            "next-generation sequencing",
            "NGS",
            "sequencing method",
            "library preparation",
            "Illumina sequencing",
            "nanopore sequencing",
            "PacBio",
            "long-read sequencing",
            "RNA-seq",
            "unique molecular identifier",
            "UMI",
            "duplex sequencing",
            "target enrichment",
            "amplicon sequencing",
            "error-corrected sequencing",
            "base calling",
            "sequencing depth",
            "ATAC-seq",
            "ChIP-seq",
            "CUT&Tag",
            "Hi-C",
            "spatial transcriptomics",
        ],
        weight=1.3,
        enabled=True,
    ),
    _interest(
        "nucleic_acid_engineering",
        "Nucleic acid engineering & synthetic biology",
        "Design and laboratory evolution of nucleic acids and genetic parts.",
        [
            "synthetic biology",
            "nucleic acid engineering",
            "DNA synthesis",
            "gene synthesis",
            "oligonucleotide library",
            "CRISPR",
            "base editing",
            "prime editing",
            "genome editing",
            "genetic circuit",
            "toehold switch",
            "DNA origami",
            "RNA engineering",
            "riboswitch",
            "directed evolution",
            "in vitro evolution",
            "Gibson assembly",
            "XNA",
        ],
        weight=1.3,
        enabled=True,
    ),
    _interest(
        "single_cell_genomics",
        "Single-cell & genomics methods",
        "Single-cell, spatial, and perturbation genomics methods.",
        [
            "single-cell",
            "single cell RNA-seq",
            "scRNA-seq",
            "snRNA-seq",
            "scATAC-seq",
            "single-cell ATAC",
            "multiome",
            "spatial transcriptomics",
            "Visium",
            "MERFISH",
            "seqFISH",
            "cell atlas",
            "trajectory inference",
            "RNA velocity",
            "Perturb-seq",
            "CITE-seq",
            "droplet sequencing",
            "10x Genomics",
        ],
        weight=1.2,
        enabled=True,
    ),
    _interest(
        "rna_biology",
        "RNA biology",
        "RNA processing, structure, and regulation.",
        [
            "RNA splicing",
            "alternative splicing",
            "noncoding RNA",
            "lncRNA",
            "microRNA",
            "RNA binding protein",
            "ribosome profiling",
            "CLIP-seq",
            "RNA structure",
            "m6A",
        ],
    ),
    _interest(
        "crispr_tools",
        "CRISPR tools & screens",
        "CRISPR systems used as tools, screens, and editors.",
        [
            "CRISPR screen",
            "CRISPRi",
            "CRISPRa",
            "guide RNA",
            "Cas9",
            "Cas12",
            "base editor",
            "prime editor",
            "epigenome editing",
        ],
    ),
    _interest(
        "structural_biology",
        "Structural biology",
        "Macromolecular structure and biophysics.",
        [
            "cryo-EM",
            "crystal structure",
            "X-ray crystallography",
            "NMR structure",
            "AlphaFold",
            "protein structure",
            "nucleic acid structure",
        ],
    ),
    _interest(
        "computational_biology",
        "Computational biology",
        "Methods papers in computational and statistical genomics.",
        [
            "machine learning",
            "deep learning",
            "foundation model",
            "variant calling",
            "genome assembly",
            "single-cell analysis",
            "batch correction",
        ],
    ),
    _interest(
        "gene_regulation",
        "Gene regulation",
        "Regulatory genomics beyond a single binding assay.",
        [
            "gene regulation",
            "transcriptional regulation",
            "enhancer promoter",
            "reporter assay",
            "MPRA",
            "STARR-seq",
            "eQTL",
        ],
    ),
    _interest(
        "proteomics",
        "Proteomics",
        "Protein measurement and interaction methods.",
        [
            "mass spectrometry",
            "proteomics",
            "affinity purification",
            "protein interaction",
            "proximity labeling",
            "ribosome profiling",
        ],
    ),
    _interest(
        "immunology",
        "Immunology",
        "Immune repertoire and immune-cell genomics.",
        [
            "T cell receptor",
            "B cell receptor",
            "antibody repertoire",
            "immune repertoire",
            "cytokine",
            "antigen presentation",
        ],
    ),
    _interest(
        "cancer_genomics",
        "Cancer genomics",
        "Somatic variation and cancer epigenomes.",
        [
            "cancer genome",
            "somatic mutation",
            "tumour microenvironment",
            "tumor microenvironment",
            "liquid biopsy",
            "circulating tumour DNA",
            "circulating tumor DNA",
        ],
    ),
    _interest(
        "microbiology",
        "Microbiology",
        "Microbial genomics and host-microbe methods.",
        [
            "microbiome",
            "metagenomic",
            "bacterial genome",
            "plasmid",
            "antimicrobial resistance",
            "pathogen genomics",
        ],
    ),
)


def default_interest_map() -> dict[str, Interest]:
    return {interest.id: interest for interest in DEFAULT_INTERESTS}
