"""Command line interface."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date
from pathlib import Path

from litradar import __version__
from litradar.config import ConfigError, load_settings
from litradar.emailer import EmailError
from litradar.http import HttpClient
from litradar.pipeline import run_digest
from litradar.state import SeenStore, StateError
from litradar.textutil import format_authors, parse_date


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="litradar",
        description="Daily scientific-literature alerts ranked against a reading list.",
    )
    parser.add_argument("--version", action="version", version=f"litradar {__version__}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default="config.yaml", help="Path to config.yaml (default: config.yaml)")
    common.add_argument("-v", "--verbose", action="store_true", help="Log HTTP and ranking details")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", parents=[common], help="Fetch, rank, write a digest, and email it")
    run.add_argument("--dry-run", action="store_true", help="Write the digest but do not email or update seen-state")
    _add_window_args(run)

    preview = sub.add_parser("preview", parents=[common], help="Print the top papers without full text or email")
    preview.add_argument("--top", type=int, default=None, help="How many papers to print (default: config top_n)")
    _add_window_args(preview)

    sub.add_parser("categories", parents=[common], help="Show the topic taxonomy and which topics are on")

    merge = sub.add_parser("state-merge", help="Union two or more seen-paper files")
    merge.add_argument("paths", nargs="+", type=Path, help="Seen-state JSON files, newest wins on ties of absence")
    merge.add_argument("--output", type=Path, required=True, help="Where to write the merged file")
    merge.add_argument("-v", "--verbose", action="store_true")

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if getattr(args, "verbose", False) else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    if not getattr(args, "verbose", False):
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
    try:
        if args.cmd == "categories":
            return _categories(args)
        if args.cmd == "preview":
            return _preview(args)
        if args.cmd == "run":
            return _run(args)
        if args.cmd == "state-merge":
            return _state_merge(args)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except StateError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except EmailError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 2


def _add_window_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--date", help="Anchor date YYYY-MM-DD (default: today in the configured timezone)")
    parser.add_argument("--lookback-days", type=int, help="Override the config lookback window")


def _categories(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    print(f"litradar {__version__}  config {args.config}")
    print(f"timezone {settings.timezone}  lookback {settings.lookback_days}d  top {settings.top_n}")
    print()
    for interest in settings.interests:
        flag = "on " if interest.enabled else "off"
        keywords = ", ".join(interest.all_keywords())
        print(f"[{flag}] {interest.weight:4.1f}  {interest.id}")
        print(f"       {interest.name}")
        print(f"       {interest.description}")
        print(f"       keywords: {keywords}")
        print()
    if settings.custom_keywords:
        print(f"custom keywords (weight {settings.custom_keyword_weight:g}): {', '.join(settings.custom_keywords)}")
    else:
        print("custom keywords: none")
    if settings.must_include_authors:
        print("must-include authors: " + ", ".join(settings.must_include_authors))
    else:
        print("must-include authors: none")
    enabled = [journal.name for journal in settings.journals if journal.enabled]
    print("journals: " + (", ".join(enabled) if enabled else "none"))
    return 0


def _preview(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    if args.top is not None:
        settings.top_n = args.top
        settings.shortlist = max(settings.shortlist, args.top)
    anchor = _anchor(args.date)
    with _client(settings) as http:
        result = run_digest(
            settings,
            anchor=anchor,
            lookback_days=args.lookback_days,
            dry_run=True,
            update_state=False,
            fulltext=False,
            write=False,
            send=False,
            http=http,
            use_llm=False,
        )
    _print_result_header(result)
    if not result.picked:
        print("No papers to preview.")
    for index, item in enumerate(result.picked, start=1):
        paper = item.paper
        print(f"{index:2}. {item.score:5.2f}  {_topics(item)}")
        print(f"    {paper.title}")
        print(f"    {format_authors(paper.authors, limit=4)}")
        venue = paper.journal or paper.source
        when = paper.published.isoformat() if paper.published else "undated"
        print(f"    {venue} · {when} · {paper.url}")
        print()
    return 1 if result.all_sources_failed else 0


def _run(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    anchor = _anchor(args.date)
    with _client(settings) as http:
        result = run_digest(
            settings,
            anchor=anchor,
            lookback_days=args.lookback_days,
            dry_run=args.dry_run,
            http=http,
        )
    _print_result_header(result)
    if result.markdown_path:
        print(f"markdown: {result.markdown_path}")
    if result.html_path:
        print(f"html:     {result.html_path}")
    if args.dry_run:
        print("dry-run: email not sent, seen-state not updated")
    elif result.emailed:
        print("email sent")
    if result.all_sources_failed:
        print("error: every source failed", file=sys.stderr)
        return 1
    return 0


def _state_merge(args: argparse.Namespace) -> int:
    if not args.paths:
        raise ValueError("provide at least one seen-state file")
    for path in args.paths:
        if not path.is_file():
            raise StateError(f"seen-state file not found: {path}")
    combined = SeenStore(args.paths[0])
    for path in args.paths[1:]:
        combined.merge(SeenStore(path))
    combined.path = args.output
    combined.save()
    print(f"wrote {len(combined.papers)} keys to {args.output}")
    return 0


def _client(settings) -> HttpClient:
    interval = 0.12 if settings.ncbi_api_key else 0.34
    return HttpClient(
        user_agent=f"litradar/{__version__} (mailto:{settings.polite_email}; literature-digest)",
        min_interval=interval,
    )


def _anchor(value: str | None) -> date | None:
    if not value:
        return None
    parsed = parse_date(value)
    if parsed is None:
        raise ValueError(f"--date must be YYYY-MM-DD, got {value!r}")
    return parsed


def _print_result_header(result) -> None:
    print(
        f"window {result.start.isoformat()} to {result.end.isoformat()} · "
        f"fetched {result.fetched} · fresh {result.fresh} · picked {len(result.picked)}"
    )
    for warning in result.warnings:
        print(f"warning: {warning}")
    if result.picked:
        print(f"summaries: {result.summary_mode}")
        print()


def _topics(item) -> str:
    names = [match.interest.name for match in item.enabled_matches[:3]]
    if item.author_hit:
        names.append("author match")
    return "; ".join(names) if names else "—"
