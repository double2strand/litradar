"""Markdown, plain text, and HTML renderings of one day's digest."""

from __future__ import annotations

import html
from datetime import date

from litradar import __version__
from litradar.rank import ScoredPaper
from litradar.textutil import format_authors

_SOURCE_LABELS = {
    "biorxiv": "bioRxiv",
    "medrxiv": "medRxiv",
    "pubmed": "PubMed",
    "crossref": "Crossref",
}


def digest_subject(anchor: date, count: int) -> str:
    noun = "paper" if count == 1 else "papers"
    return f"[litradar] {anchor.day} {anchor.strftime('%b %Y')} — {count} {noun}"


def render_markdown(
    *,
    anchor: date,
    start: date,
    end: date,
    picked: list[ScoredPaper],
    warnings: list[str],
    summary_mode: str,
    dry_run: bool,
) -> str:
    lines = [
        f"# litradar — {anchor.strftime('%d %B %Y')}",
        "",
        (
            f"Window {start.isoformat()} to {end.isoformat()}. "
            f"{len(picked)} {'paper' if len(picked) == 1 else 'papers'}. "
            f"Summaries: {summary_mode}."
        ),
        "",
    ]
    if dry_run:
        lines.append("> Dry run. Nothing was emailed and the seen-paper list was not updated.")
        lines.append("")
    if warnings:
        lines.append("## Source warnings")
        lines.append("")
        for warning in warnings:
            lines.append(f"- {warning}")
        lines.append("")
    if not picked:
        lines.append("No new papers matched the reading list in this window.")
        lines.append("")
    for index, item in enumerate(picked, start=1):
        paper = item.paper
        lines.append(f"## {index}. {paper.title}")
        lines.append("")
        lines.append(f"**Score** {item.score:.2f}")
        lines.append("")
        lines.append(f"**Topics.** {_topic_line(item)}")
        lines.append("")
        lines.append(format_authors(paper.authors))
        lines.append("")
        venue = paper.journal or _label(paper.source)
        when = paper.published.isoformat() if paper.published else "date unknown"
        via = ", ".join(_label(source) for source in paper.sources)
        link = paper.url or (f"https://doi.org/{paper.doi}" if paper.doi else "")
        lines.append(f"{venue} · {when} · via {via}")
        lines.append("")
        if link:
            lines.append(f"[{link}]({link})")
            lines.append("")
        lines.append(f"> {item.fulltext_note}")
        lines.append("")
        lines.append(item.summary or paper.abstract or "_No abstract._")
        lines.append("")
        lines.append(f"**Why this matters.** {item.why}")
        lines.append("")
        if item.highlights:
            lines.append("**In the paper**")
            lines.append("")
            for highlight in item.highlights:
                terms = f" ({', '.join(highlight.terms)})" if highlight.terms else ""
                link_bit = f" — [open]({highlight.url})" if highlight.url else ""
                lines.append(
                    f"- **{highlight.kind.title()}: {highlight.title}**{terms}{link_bit}. {highlight.snippet}"
                )
            lines.append("")
        elif item.fulltext_status != "full":
            lines.append("_No methods, figures, or tables are linked because only the abstract was available._")
            lines.append("")
        lines.append("---")
        lines.append("")
    lines.append(f"_litradar {__version__}_")
    lines.append("")
    return "\n".join(lines)


def render_text(
    *,
    anchor: date,
    start: date,
    end: date,
    picked: list[ScoredPaper],
    warnings: list[str],
    summary_mode: str,
    dry_run: bool,
) -> str:
    lines = [
        f"litradar — {anchor.strftime('%d %B %Y')}",
        f"Window {start.isoformat()} to {end.isoformat()}. Summaries: {summary_mode}.",
        "",
    ]
    if dry_run:
        lines.append("Dry run. Nothing was emailed and the seen-paper list was not updated.")
        lines.append("")
    if warnings:
        lines.append("Source warnings:")
        for warning in warnings:
            lines.append(f"  - {warning}")
        lines.append("")
    if not picked:
        lines.append("No new papers matched the reading list in this window.")
        lines.append("")
    for index, item in enumerate(picked, start=1):
        paper = item.paper
        lines.append(f"{index}. {paper.title}")
        lines.append(f"   Score {item.score:.2f}. {_topic_line(item)}")
        lines.append(f"   {format_authors(paper.authors)}")
        venue = paper.journal or _label(paper.source)
        when = paper.published.isoformat() if paper.published else "date unknown"
        lines.append(f"   {venue} · {when}")
        if paper.url:
            lines.append(f"   {paper.url}")
        lines.append(f"   {item.fulltext_note}")
        lines.append("")
        lines.append(_wrap(item.summary or paper.abstract or "No abstract.", indent="   "))
        lines.append("")
        lines.append(_wrap(f"Why this matters. {item.why}", indent="   "))
        if item.highlights:
            lines.append("")
            lines.append("   In the paper:")
            for highlight in item.highlights:
                lines.append(f"   - {highlight.kind}: {highlight.title}")
                if highlight.url:
                    lines.append(f"     {highlight.url}")
                lines.append(_wrap(highlight.snippet, indent="     "))
        lines.append("")
    lines.append(f"litradar {__version__}")
    return "\n".join(lines)


def render_html(
    *,
    anchor: date,
    start: date,
    end: date,
    picked: list[ScoredPaper],
    warnings: list[str],
    summary_mode: str,
    dry_run: bool,
) -> str:
    body = [
        '<header class="mast">',
        "<p class=\"kicker\">litradar</p>",
        f"<h1>{html.escape(anchor.strftime('%d %B %Y'))}</h1>",
        (
            f"<p class=\"lede\">{len(picked)} {'paper' if len(picked) == 1 else 'papers'} · "
            f"window {html.escape(start.isoformat())} to {html.escape(end.isoformat())} · "
            f"summaries: {html.escape(summary_mode)}</p>"
        ),
        "</header>",
    ]
    if dry_run:
        body.append('<p class="banner">Dry run. Nothing was emailed and the seen-paper list was not updated.</p>')
    if warnings:
        items = "".join(f"<li>{html.escape(warning)}</li>" for warning in warnings)
        body.append(f'<section class="warnings"><h2>Source warnings</h2><ul>{items}</ul></section>')
    if not picked:
        body.append("<p class=\"empty\">No new papers matched the reading list in this window.</p>")
    for index, item in enumerate(picked, start=1):
        body.append(_paper_card(index, item))
    body.append(f'<footer>litradar {html.escape(__version__)}. Paywalled full text is not fetched.</footer>')
    return _document(f"litradar {anchor.isoformat()}", "\n".join(body))


def _paper_card(index: int, item: ScoredPaper) -> str:
    paper = item.paper
    chips = []
    for match in item.enabled_matches[:4]:
        chips.append(f'<span class="chip">{html.escape(match.interest.name)}</span>')
    if item.custom_hits:
        chips.append('<span class="chip">Custom keywords</span>')
    if item.author_hit:
        chips.append('<span class="chip chip-author">Author match</span>')
    venue = html.escape(paper.journal or _label(paper.source))
    when = html.escape(paper.published.isoformat() if paper.published else "date unknown")
    via = html.escape(", ".join(_label(source) for source in paper.sources))
    link = paper.url or (f"https://doi.org/{paper.doi}" if paper.doi else "")
    title = html.escape(paper.title)
    title_html = f'<a href="{html.escape(link, quote=True)}">{title}</a>' if link else title
    status_class = "full" if item.fulltext_status == "full" else "abstract"
    highlights = ""
    if item.highlights:
        rows = []
        for highlight in item.highlights:
            href = (
                f' <a href="{html.escape(highlight.url, quote=True)}">Open</a>'
                if highlight.url
                else ""
            )
            rows.append(
                "<li>"
                f"<strong>{html.escape(highlight.kind.title())}: {html.escape(highlight.title)}</strong>"
                f"{href}"
                f"<p>{html.escape(highlight.snippet)}</p>"
                "</li>"
            )
        highlights = f'<h3>In the paper</h3><ul class="highlights">{"".join(rows)}</ul>'
    elif item.fulltext_status != "full":
        highlights = (
            "<p class=\"muted\">No methods, figures, or tables are linked because only the abstract was available.</p>"
        )
    return (
        f'<article class="paper">'
        f'<p class="rank">{index} · score {item.score:.2f}</p>'
        f"<h2>{title_html}</h2>"
        f'<p class="chips">{"".join(chips)}</p>'
        f'<p class="meta">{html.escape(format_authors(paper.authors))}<br>{venue} · {when} · via {via}</p>'
        f'<p class="note {status_class}">{html.escape(item.fulltext_note)}</p>'
        f'<p class="summary">{html.escape(item.summary or paper.abstract or "No abstract.")}</p>'
        f'<p class="why"><strong>Why this matters.</strong> {html.escape(item.why)}</p>'
        f"{highlights}"
        "</article>"
    )


def _topic_line(item: ScoredPaper) -> str:
    parts = []
    for match in item.enabled_matches[:4]:
        terms = ", ".join(match.hits[:4])
        parts.append(f"{match.interest.name} ({terms})" if terms else match.interest.name)
    if item.custom_hits:
        parts.append("custom keywords (" + ", ".join(item.custom_hits[:4]) + ")")
    if item.author_hit:
        parts.append("author match: " + ", ".join(item.authors_matched))
    secondary = [
        score.interest.name
        for score in item.categories
        if not score.interest.enabled and score.interest.name not in parts
    ]
    if secondary:
        parts.append("also " + ", ".join(secondary[:2]))
    return "; ".join(parts) if parts else "unspecified"


def _label(source: str) -> str:
    return _SOURCE_LABELS.get(source, source.replace("-", " ").title())


def _wrap(text: str, *, indent: str) -> str:
    words = text.split()
    if not words:
        return indent
    lines = []
    current = indent
    for word in words:
        if len(current) + 1 + len(word) > 88 and current.strip():
            lines.append(current)
            current = indent + word
        else:
            current = word if current == indent else current + " " + word
    lines.append(current)
    return "\n".join(lines)


def _document(title: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
:root {{ color-scheme: light; }}
body {{ margin: 0; background: #f3efe6; color: #1c1915; font-family: "Iowan Old Style", Palatino, Georgia, serif; }}
main {{ max-width: 720px; margin: 0 auto; padding: 32px 20px 64px; }}
.kicker {{ letter-spacing: 0.14em; text-transform: uppercase; font-family: "Segoe UI", Helvetica, Arial, sans-serif; font-size: 12px; color: #0f6e6e; margin: 0; }}
h1 {{ font-weight: 500; font-size: 40px; margin: 6px 0 8px; }}
.lede, .meta, footer, .muted {{ color: #5c564c; font-family: "Segoe UI", Helvetica, Arial, sans-serif; }}
.banner, .warnings {{ background: #fff7e8; border: 1px solid #ead7b0; padding: 12px 14px; border-radius: 10px; }}
.warnings h2 {{ margin: 0 0 8px; font-size: 16px; }}
.paper {{ background: #fffdf8; border-radius: 14px; padding: 18px 18px 8px; margin: 16px 0; box-shadow: 0 1px 0 rgba(28, 25, 21, 0.06); }}
.rank {{ font-family: "Segoe UI", Helvetica, Arial, sans-serif; font-size: 13px; color: #0f6e6e; margin: 0; }}
h2 {{ font-size: 22px; font-weight: 560; line-height: 1.3; margin: 6px 0; }}
h2 a {{ color: inherit; text-decoration-thickness: 1px; }}
.chips {{ margin: 8px 0; }}
.chip {{ display: inline-block; margin: 0 6px 6px 0; padding: 3px 8px; border-radius: 999px; background: #e7f3f3; color: #0d5555; font-family: "Segoe UI", Helvetica, Arial, sans-serif; font-size: 12px; }}
.chip-author {{ background: #f3e7d3; color: #6a4a12; }}
.note {{ font-family: "Segoe UI", Helvetica, Arial, sans-serif; font-size: 14px; padding: 8px 10px; border-radius: 8px; }}
.note.full {{ background: #eef6ef; }}
.note.abstract {{ background: #f8efe6; }}
.summary {{ font-size: 17px; line-height: 1.5; }}
.why {{ line-height: 1.45; }}
.highlights {{ padding-left: 18px; }}
.highlights p {{ margin: 4px 0 10px; color: #3d3832; }}
footer {{ margin-top: 28px; font-size: 13px; }}
a {{ color: #0f6e6e; }}
</style>
</head>
<body>
<main>
{body}
</main>
</body>
</html>
"""
