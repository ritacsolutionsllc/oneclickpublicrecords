# Integrating the scraper with Base44

[Base44](https://www.base44.com) is the app builder behind the
oneclickpublicrecords front end. It has no external-database connector —
apps store data in Base44's own managed database ("entities") — so integration
is about **moving scraper output into entities** and keeping it fresh. Three
workable patterns, in order of recommendation.

## Recommended: periodic sync via the Base44 Apps API

Base44 documents a REST API for every app (open the app → **Dashboard → API
page** → create a personal access token; code samples there cover the exact
current endpoints). This repo ships **`base44_sync.py`**, which:

1. reads `data/out/surplus_records.sqlite3` (or any catalog CSV),
2. computes an `external_key` (the dedup key: state + county + case/parcel +
   amount — so re-syncs update instead of duplicating),
3. lists existing records from the app, then bulk-creates the new ones and
   bulk-updates the changed ones.

```powershell
$env:BASE44_APP_ID = "<app id from dashboard URL>"
$env:BASE44_TOKEN  = "<personal access token, full_access>"
python base44_sync.py --entity SurplusRecord --from-db          # dry-run
python base44_sync.py --push --entity SurplusRecord --from-db   # write
python base44_sync.py --push --entity FormDoc --from-csv data/out/forms_catalog.csv --key-fields state,doc_url
```

**In the app**, create entities matching the scraper schema:

- `SurplusRecord`: state, county, case_or_parcel_id, owner_name,
  property_address, sale_date, surplus_amount, claim_deadline, source_url,
  file_last_updated, scraped_at, is_high_value (Yes/No), external_key
- `FormDoc`: state, program_office, form_name, doc_url, page_url,
  matched_keyword, local_path, sha256, scraped_at, external_key

Ask the Base44 builder to create these entities, then import the CSV once via
the AI chat (≤10 MB per file — the full 3,000-county seed fits), and run
`base44_sync.py` after each scrape (cron / Task Scheduler) for freshness.

## Pattern B: app fetches a public JSON/CSV feed

Publish the dataset as JSON from this repo (GitHub raw URL or GitHub Pages)
and have the app fetch it — Base44 supports fetching public URLs from
**backend functions**, and JSON/XLSX files can also be imported by pasting
their public link into the builder chat.

- Zero-token integration; good for read-only display of the county list and
  forms catalog (these are public data anyway).
- The surplus-records dataset is **customer-sensitive** (owner names) — do not
  publish it publicly. Use this pattern only for the county registry and the
  forms catalog, or gate the records behind the API pattern.

## Pattern C: Base44 calls this repo's pipeline (inbound)

Run the scraper on a small server (or GitHub Actions schedule) and have a
Base44 **backend function** call a small webhook endpoint that returns
incremental records (new since last cursor, filtered by `is_high_value`).
Useful when you want the app to trigger a scrape on demand.

## Data-safety notes

- Never paste the Base44 token into the builder chat or commit it — env var only.
- Surplus records contain personal data; keep the Base44 app's row-level
  security on (`rls`) so users only see records they are authorized to view.
- The scraper's dedup key is the natural upsert key for Base44 too — keep
  `external_key` on every entity row so syncs stay idempotent.
