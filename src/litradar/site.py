"""Static GitHub Pages archive under docs/."""

from __future__ import annotations

import html
from datetime import date
from pathlib import Path

from litradar import __version__
from litradar.config import Settings


def publish_site(
    settings: Settings,
    *,
    anchor: date,
    digest_html: str,
    digest_name: str,
) -> Path:
    """Copy today's digest into the site and rebuild the index and category pages."""
    site = settings.site_dir
    digest_dir = site / "digests"
    digest_dir.mkdir(parents=True, exist_ok=True)
    destination = digest_dir / digest_name
    destination.write_text(digest_html, encoding="utf-8")
    _write_index(settings, site)
    _write_categories(settings, site)
    return destination


def _write_index(settings: Settings, site: Path) -> None:
    digests = sorted((site / "digests").glob("*.html"), reverse=True)
    items = []
    for path in digests:
        label = path.stem
        items.append(f'<li><a href="digests/{html.escape(path.name)}">{html.escape(label)}</a></li>')
    listing = "\n".join(items) or "<li>No digests yet. The daily workflow writes them here.</li>"
    enabled = [interest.name for interest in settings.enabled_interests()]
    chips = "".join(f"<li>{html.escape(name)}</li>" for name in enabled)
    body = f"""
<header class="mast">
<p class="kicker">litradar</p>
<h1>Digest archive</h1>
<p class="lede">Daily reading list for life-science papers. Version {html.escape(__version__)}.</p>
</header>
<section>
<h2>Reading list</h2>
<ul>{chips}</ul>
<p><a href="categories.html">All categories and keywords</a></p>
</section>
<section>
<h2>Digests</h2>
<ul>{listing}</ul>
</section>
<footer>Paywalled full text is never fetched. Open preprints and open-access articles link to methods, figures, and tables.</footer>
"""
    (site / "index.html").write_text(_page("litradar", body), encoding="utf-8")


def _write_categories(settings: Settings, site: Path) -> None:
    blocks = []
    for interest in settings.interests:
        state = "on" if interest.enabled else "off"
        keywords = ", ".join(html.escape(keyword) for keyword in interest.all_keywords())
        blocks.append(
            f"<section class=\"paper\"><h2>{html.escape(interest.name)} "
            f"<span class=\"chip\">{state} · weight {interest.weight:g}</span></h2>"
            f"<p>{html.escape(interest.description)}</p>"
            f"<p class=\"meta\">{keywords}</p></section>"
        )
    custom = ", ".join(html.escape(term) for term in settings.custom_keywords) or "none"
    authors = ", ".join(html.escape(author) for author in settings.must_include_authors) or "none"
    body = f"""
<header class="mast">
<p class="kicker"><a href="index.html">litradar</a></p>
<h1>Categories</h1>
<p class="lede">Keyword lists are matched with word boundaries, then a small TF-IDF model nudges papers whose wording sits closer to a topic. No paid API is required.</p>
</header>
<p class="meta">Custom keywords: {custom}<br>Must-include authors: {authors}</p>
{''.join(blocks)}
"""
    (site / "categories.html").write_text(_page("litradar categories", body), encoding="utf-8")


def _page(title: str, body: str) -> str:
    # Reuse the digest stylesheet by inlining the same rules the email uses.
    from litradar.render import _document

    return _document(title, body)
