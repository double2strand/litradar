# litradar

Daily scientific-literature alerts for a personal reading list. litradar collects new papers, drops ones you have already been sent, ranks them against the topics you care about, and emails a short digest. Each pick has a summary and, when the full text is open, links to the methods, figures, and tables that match your interests.

The packaged reading list is aimed at SELEX and aptamers, transcription-factor DNA binding, chromatin and epigenetics, sequencing methods, nucleic-acid engineering, and single-cell genomics. The same file turns the broader life-sciences topics on or off.

No API key is required. Summaries are extractive. If you add an LLM key, the same digest gains a model-written summary and a “why this matters” note, and if that call fails the extractive summary is used instead.

## What a run does

1. Fetch recent records from the bioRxiv details API, PubMed (NCBI E-utilities), and the public RSS feeds for Nature, Science, Cell, and the sister journals listed in `config.yaml`. If a journal RSS feed fails, that journal is read from Crossref instead.
2. Deduplicate on DOI, then on a normalised title.
3. Skip papers already recorded in `data/seen.json`.
4. Score every paper against the taxonomy with keyword hits plus a small in-process TF-IDF model. Nothing is downloaded and no paid API is called for this step.
5. Keep the top 10. Papers by a must-include author take a seat even when the topic score is low.
6. For those ten, read open full text when it exists: bioRxiv JATS, Europe PMC full text, or the PubMed Central BioC API. Section, figure, and table captions are scored against your keywords and linked. Paywalled publisher pages are not fetched.
7. Write `digests/YYYY-MM-DD.md` and `.html`, refresh the static site under `docs/`, and send a multipart email (HTML plus plain text).

One source failing is reported at the top of the digest. The other sources still run.

## Install

Python 3.11 or newer.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest
```

Run the commands from the repository root so `config.yaml`, `digests/`, and `data/seen.json` resolve.

```bash
litradar categories
litradar preview
litradar run --dry-run
```

`preview` prints the ranked titles without fetching full text. `run --dry-run` writes the digest and does not send mail or update the seen-paper list. A normal `litradar run` does both.

Useful overrides: `--date 2026-12-14`, `--lookback-days 3`, `--config path/to/config.yaml`.

## Configure the reading list

Edit `config.yaml`.

- `enabled: false` parks a topic. It is still printed as a secondary label when a paper happens to match, and it does not compete for the ten slots.
- `weight` is relative. A 1.7 topic outranks an equally good match in a 1.2 topic.
- `extra_keywords` appends phrases to a built-in topic. A `keywords` list replaces that topic’s list.
- A new `id` with `name` and `keywords` adds a topic that is not in the packaged taxonomy.
- `custom_keywords.terms` boosts papers that use those phrases even if they miss a topic.
- `must_include_authors` keeps papers by those people. `Warrier T` matches `Tushar Warrier` and `Warrier, T.`. Very short names match more than you want; prefer a surname plus an initial.

`litradar categories` prints the effective keyword list.

Journals are the `sources.journals` list. Set `enabled: false` to silence one, or add another with an `rss` URL and, ideally, an `issn` so Crossref can stand in when the feed is down. Nature Communications and Cell Reports are in the file and off, because they are high volume.

`lookback_days` defaults to 7 so a weekly issue of Nature, Science, or Cell is not missed when the job runs every morning. The seen-paper file stops a paper being sent again on the following days.

## Email with Gmail

litradar speaks SMTP. If `SMTP_HOST` is unset it uses `smtp.gmail.com` port `587` with STARTTLS. Gmail will refuse the account password. Use an app password.

1. Open the Google account that should send the mail.
2. Turn on 2-Step Verification: <https://myaccount.google.com/signinoptions/two-step-verification>
3. Create an app password: <https://myaccount.google.com/apppasswords>
   - If the page says app passwords are unavailable, finish 2-Step Verification first. Workspace accounts sometimes need an admin to allow them.
   - Choose **Mail** (or **Other**), name it `litradar`, and copy the 16-character password. Spaces in the password do not matter.
4. `SMTP_USER` and `EMAIL_FROM` must both be that Gmail address. Gmail rewrites or rejects a From address that does not match the logged-in account.
5. `EMAIL_TO` is the recipient. Several addresses are allowed, separated by commas.

## GitHub Actions secrets

Repository → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**. Add these:

| Secret | Required | Value |
| --- | --- | --- |
| `SMTP_USER` | yes, to send mail | the Gmail address |
| `SMTP_PASSWORD` | yes, to send mail | the 16-character app password |
| `EMAIL_TO` | yes, to send mail | recipient or comma-separated recipients |
| `EMAIL_FROM` | yes, to send mail | the same Gmail address as `SMTP_USER` |
| `SMTP_HOST` | no | `smtp.gmail.com` if you want to set it explicitly. This is the default |
| `SMTP_PORT` | no | `587` (default). Use `465` only if you intend implicit TLS |
| `NCBI_API_KEY` | no | from <https://www.ncbi.nlm.nih.gov/account/settings/>. Raises the PubMed rate limit from 3 to 10 requests per second |
| `OPENAI_API_KEY` | no | turns on model summaries |
| `OPENAI_MODEL` | no | default `gpt-4o-mini` |
| `OPENAI_BASE_URL` | no | for an OpenAI-compatible host. Default `https://api.openai.com/v1` |
| `ANTHROPIC_API_KEY` | no | used when `LITRADAR_LLM_PROVIDER=anthropic`, or when it is the only key set |
| `ANTHROPIC_MODEL` | no | default `claude-3-5-haiku-latest` |
| `LITRADAR_LLM_PROVIDER` | no | `openai`, `openai-compatible`, or `anthropic`. If unset, a key for OpenAI is preferred, then Anthropic |

Do not put any of these in `config.yaml` or in the git history. A missing mail secret still writes the digest files, then the job fails so you can see that nothing was sent.

The workflow also needs permission to push the digest and `data/seen.json` back to the default branch: **Settings** → **Actions** → **General** → **Workflow permissions** → **Read and write**. If the default branch requires a pull request, the push step fails and the Actions cache is the fallback for seen-state (see below).

## Schedule and manual runs

`.github/workflows/daily.yml` runs at 05:00 and 06:00 UTC. The job continues only when the clock in `Europe/London` says 06:xx, which is 06:00 GMT in winter and 06:00 BST in summer. GitHub’s cron is UTC and does not know about daylight saving, so both hours are scheduled and one of them exits immediately.

To run it by hand: **Actions** → **Daily digest** → **Run workflow**. Tick **dry run** to build the digest without email and without marking papers as seen. You can also set **lookback days** for that run only.

After a real run the workflow commits that day’s files under `digests/` and `docs/`, and updates `data/seen.json`. It also unions the committed file with the Actions cache, so a paper is not resent when a previous push was rejected. Cache is a backup. The committed JSON is the record that survives a cache eviction.

Seen-state is a JSON file, not an account. To merge two copies locally:

```bash
litradar state-merge data/seen.json other-seen.json --output data/seen.json
```

## GitHub Pages

The daily run rewrites `docs/index.html`, `docs/categories.html`, and `docs/digests/`. To publish them: **Settings** → **Pages** → **Build and deployment** → **GitHub Actions**. The workflow `.github/workflows/pages.yml` deploys the `docs/` folder on each push to `main` that touches it. Until the first real digest, the index simply describes the archive.

## How papers are chosen

A paper has to hit at least one keyword (word boundaries, so `NGS` does not match inside another word, and `CUT&Tag` matches `CUT and Tag`). TF-IDF then raises papers whose wording sits closer to that topic. The score is multiplied by the topic weight and faded gently with age (half-life of 14 days).

PubMed is searched with a separate query per enabled topic, capped by `sources.pubmed.retmax`, sorted by relevance inside the date window. It is not a dump of every new PubMed record. bioRxiv is read newest-day first from the details API, then the same local ranker, so a busy week does not fill the cap with the oldest posts. Journal items outside the window are dropped, including feed entries with no date, because those are often reprints of older papers.

## Full text and paywalls

Open preprints are read from the JATS URL bioRxiv publishes. Open articles are read from Europe PMC full text XML, then from the PMC BioC API if XML is missing. The PMC OA package service is consulted only as a hint; the text itself comes from Europe PMC or BioC.

If none of those are available, the digest says so in the paper’s note and summarises the abstract only. It does not download paywalled HTML or PDFs. Figure and table links are anchors on the open copy (`#F1`, a Europe PMC figure id), not images rehosted here.

bioRxiv’s website sometimes answers JATS downloads with HTTP 429. After the first 429, litradar stops requesting preprint XML for that run and continues with abstracts, and each note says so. Retrying in a loop only extends the block.

## LLM summaries

With no key, each summary is two or three abstract sentences that contain your terms, plus a sentence listing the matched topics. With a key, the model is asked for JSON `summary` and `why`, and is told to use only the supplied text. A bad response falls back to the extractive summary and the digest records that.

`LITRADAR_LLM_PROVIDER=openai-compatible` plus `OPENAI_BASE_URL` and `OPENAI_API_KEY` points at any chat-completions server.

## Tests

```bash
pytest
```

Tests mock HTTP and SMTP. They do not call bioRxiv, NCBI, or Gmail. CI runs them on Python 3.11 and 3.12.

## Limitations

- Paywalled papers are abstract-only, on purpose.
- Keyword ranking is not a curator. A paper that uses `chromatin` or `CRISPR` in passing can outrank a quieter methods paper on a quiet day. Tighten `min_score`, lower a weight, or edit `keywords` when that happens.
- PubMed returns the most relevant hits up to `retmax` per topic, not every new record in the window.
- Journal RSS feeds describe the current issue. A feed that publishes no date is treated as new until it has been sent once.
- Corrections, retractions, editorials, and news items are skipped by title and section. A research letter is kept.
- The Europe PMC and bioRxiv full-text hosts rate-limit. A failed download does not drop the paper; the abstract is used and the failure is written in the note.
- Model summaries can still over-read a sentence. The prompt forbids inventing results, and the extractive path does not call a model.
- The scheduled job commits to the branch it runs on (the default branch). Branch protection that blocks the Actions token will make that step fail; the cache still holds seen-state until it expires after a week without a successful save.
- This does not store passwords. SMTP and API keys are environment variables or Actions secrets only.
