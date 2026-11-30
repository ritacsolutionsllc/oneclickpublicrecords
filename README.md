# County Tax-Sale Surplus Funds Scraper

A modular, production-ready Python pipeline that discovers, downloads, parses,
and normalizes county tax-sale **surplus funds / excess proceeds** public
records into a single clean dataset (CSV + SQLite), with change detection,
politeness controls, resume support, and new/high-value alerts.

## Project structure

```
surplus-scraper/
├── main.py                  # CLI entry point (in scraper/ package, run via -m)
├── scraper/
│   ├── config.py            # paths, rate limits, thresholds, schema constants
│   ├── discovery.py         # sources.csv loading, keyword crawling, link harvest
│   ├── downloader.py        # polite fetching, retries, caching, checkpoint
│   ├── parsers.py           # HTML / PDF (incl. OCR) / XLSX / XLS / CSV / DOCX
│   ├── normalizer.py        # schema mapping, dates, currency, dedupe, flags
│   ├── storage.py           # SQLite upserts, CSV export, failed-file log
│   ├── main.py              # pipeline orchestration
│   ├── bootstrap.py         # nationwide sources.csv generator (all US counties)
│   └── utils.py             # logging, hashing, per-domain rate limiter
├── us_counties_list.xlsx    # all 3,143 Census counties (scope for bootstrap)
├── sources.csv              # seed list of target sources (generated, editable)
├── tests/                   # pytest unit tests with generated sample data
├── requirements.txt
└── data/                    # runtime output (gitignored): raw/, out/, checkpoint.json
```

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

Optional but recommended:

```bash
# OCR for scanned PDFs — install the tesseract binary:
sudo apt-get install tesseract-ocr          # Debian/Ubuntu
brew install tesseract                      # macOS

# JavaScript-rendered portals:
playwright install chromium
```

### Windows (PowerShell)

```powershell
py -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python -m pytest tests\ -q          # sanity check

# OCR binary: winget install UB-Mannheim.TesseractOCR
# (default installer path is picked up from PATH automatically; otherwise point
# the scraper at tesseract.exe explicitly — forward slashes are fine)
$env:SURPLUS_TESSERACT_CMD = "C:/Program Files/Tesseract-OCR/tesseract.exe"

# Optional, for JS-rendered county portals:
.venv\Scripts\playwright install chromium

# Example: demo across California and Texas
$env:SURPLUS_WORKERS = "4"
.venv\Scripts\python -m scraper.main --state CA --state TX
```

Runs are incremental and resumable — interrupt (Ctrl+C) and re-run the same
command to pick up where it left off.

## Nationwide bootstrap (all 3,143 US counties)

`sources.csv` ships pre-generated for every county in `us_counties_list.xlsx`:
3,041 counties are seeded from a community-maintained registry of county
government sites (best available: direct excess-proceeds page → tax-sale page →
treasurer page → county homepage in crawl mode); 102 counties have no known
site and ship disabled with empty `seed_url`.

```bash
# Regenerate sources.csv (downloads the latest registry, cached in data/)
python -m scraper.bootstrap --refresh

# Check ALL counties — the first run is long, but it is resumable and
# skips unchanged files on every subsequent run
python -m scraper.main

# Or work state-by-state / county-by-county
python -m scraper.main --state TX --state AZ
python -m scraper.main --county Mohave --county Harris
```

The per-county seed choice is recorded in the `notes` column. The listing
page itself is parsed in addition to linked documents (counties like Mohave
publish the excess-proceeds list as an HTML table on the page). Hand-tuned
entries live in the `OVERRIDES` dict in `scraper/bootstrap.py` and survive
generation.

## Configuring targets: `sources.csv`

One row per source; set `enabled=false` to disable without deleting.

| Column | Meaning |
|---|---|
| `state`, `county`, `fips` | Identifiers used in the output schema and dedup key |
| `seed_url` | Starting page: direct surplus list, treasurer page, or county home |
| `mode` | `seed` = harvest document links from the seed page; `crawl` = follow keyword-matching internal pages first |
| `keywords` | Comma-separated keywords for `crawl` mode (defaults: surplus, excess proceeds, unclaimed, tax sale) |
| `js_render` | `true` to render the page with Playwright (JS portals) |
| `enabled` | `true`/`false` |
| `css_overrides` | Optional `;`-separated CSS selectors restricting which anchors are harvested (per-county overrides), e.g. `table.listing a; div.content a` |

## Running

```bash
# Incremental run (default: skips unchanged files, flags new records)
python -m scraper.main

# Point at a different source list, filter by state/county, custom alert
python -m scraper.main --sources sources.csv --state CA --county Alameda --high-value 50000

# Full refresh: re-parse even unchanged files
python -m scraper.main --full
```

### Outputs

- `data/out/surplus_records.sqlite3` — normalized records with `first_seen`,
  `last_seen`, and `is_high_value` columns.
- `data/out/surplus_records.csv` — flat export of the same data.
- `data/out/failed_files.log` — every file that failed to download or parse,
  with reason (tab-separated: timestamp, source_url, local_path, error).
- `data/checkpoint.json` — per-URL state (ETag, Last-Modified, SHA-256) for
  change detection and resume. Delete it to force a full re-fetch.
- `data/out/scraper.log` — run log; NEW HIGH-VALUE records are logged at
  WARNING level for easy alerting.

## Data schema

| Field | Cleaning rule |
|---|---|
| `state`, `county` | From `sources.csv` |
| `case_or_parcel_id` | Header-alias mapping (case #, parcel, APN, AIN, item #, ...) |
| `owner_name`, `property_address` | Whitespace-trimmed |
| `sale_date`, `claim_deadline` | Normalized to `YYYY-MM-DD` (many input formats) |
| `surplus_amount` | Currency → float; `(...)` = negative; non-numeric → blank |
| `source_url` | Document URL the record was parsed from |
| `file_last_updated` | Server `Last-Modified` header, when provided |
| `scraped_at` | UTC ISO-8601 timestamp of the run |

**Dedup key:** `state + county + case_or_parcel_id + surplus_amount`
(configurable via `DEDUP_FIELDS` in `scraper/config.py`). Summary/total rows
and fully empty rows are dropped before dedup.

## Politeness & resilience

- `robots.txt` is checked for every URL (requests are skipped when disallowed).
- Max one request per domain every 2 s (`RATE_LIMIT_SECONDS`), thread-safe.
- Exponential backoff with jitter on 408/429/5xx and network errors
  (4 attempts by default; `MAX_RETRIES`).
- Rotating User-Agent header per request.
- Interrupted runs resume: unchanged files (304 / matching SHA-256) are
  skipped, so re-running is cheap and idempotent. Checkpoint keys are scoped
  per county (`county::url`), so counties sharing a document URL are parsed
  independently.

### Performance tuning (env vars)

| Variable | Default | Purpose |
| --- | --- | --- |
| `SURPLUS_WORKERS` | `3` | Counties processed concurrently. Raise for faster scans; lower if memory-constrained (PDF parsing is the peak consumer). |
| `SURPLUS_CRAWL_MAX_DEPTH` | `2` | Link-follow depth per county site. |
| `SURPLUS_MAX_PAGES_PER_SOURCE` | `200` | Crawl budget per county. |
| `SURPLUS_DATA_DIR` | `data` | Root for raw downloads, checkpoint, and outputs. |

Counties run in parallel with 3 workers by default; the database is written
only from the main thread, keeping SQLite safe without extra locking.

## Tests

```bash
pytest tests/ -v
```

The suite generates its own sample HTML, CSV, XLSX, DOCX, and native-text PDF
fixtures and covers parsers, header mapping, date/currency normalization,
summary-row filtering, dedup, alert flags, and SQLite upsert semantics.

## Scheduling

Any cron/systemd timer works; runs are incremental by default:

```cron
0 6 * * 1  cd /path/to/surplus-scraper && .venv/bin/python -m scraper.main >> data/out/cron.log 2>&1
```

New records are visible via `is_new`-style queries (compare `first_seen` to
the run date) and `is_high_value = 1` flags the entries at/above
`HIGH_VALUE_THRESHOLD`.

## Extending

- New field: add an alias in `normalizer.FIELD_ALIASES` and the column in
  `normalizer.OUTPUT_FIELDS` + `storage.SCHEMA`.
- New format: add a `parse_<fmt>` function in `parsers.py`, register it in
  `SUPPORTED_EXTS` / `parse_any`.
- New source: append a row to `sources.csv`.
