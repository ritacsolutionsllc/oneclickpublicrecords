# Integrating the scraper with Base44 — full step-by-step

[Base44](https://www.base44.com) apps store data in Base44's managed database
("entities") and expose a documented **Apps API** for reading/writing them.
Base44 has no external-database connector, so the integration is:

```
scraper (Python, your PC)  --Apps API-->  Base44 entities  -->  your app UI
```

The repo ships **`base44_sync.py`** which does the moving. Two entities carry
everything: `SurplusRecord` (scraped surplus/excess records) and `FormDoc`
(state claim/POA forms catalog).

---

## Part 1 — One-time setup inside Base44 (~10 minutes)

### 1.1 Create the entities

Open your app in Base44. In the builder chat, paste this prompt:

> Create two entities for me.
>
> 1. **SurplusRecord** with fields: state (text), county (text),
>    case_or_parcel_id (text), owner_name (text), property_address (text),
>    sale_date (text), surplus_amount (number), claim_deadline (text),
>    source_url (text), file_last_updated (text), scraped_at (text),
>    is_high_value (Yes/No), external_key (text, unique identifier for sync).
>
> 2. **FormDoc** with fields: state (text), program_office (text),
>    form_name (text), doc_url (text), page_url (text), matched_keyword
>    (text), file_ext (text), local_path (text), sha256 (text), scraped_at
>    (text), external_key (text).
>
> Then build a simple SurplusRecord list page: search box for owner name and
> county, filter by state, sort by surplus_amount descending, and highlight
> rows where is_high_value is true.

You can adjust the UI however you like later; the field names above are what
the sync script sends, so keep them.

### 1.2 Create an API access token

1. App editor → **Dashboard** (left sidebar) → **API** page.
2. Click **Create access token** and choose **full_access** (needed to write
   records).
3. Copy the token immediately — it is shown once. Treat it like a password:
   never paste it into the builder chat, a ticket, or a repo.
4. From the same page, note your **app id** — it appears in the API code
   samples (`/api/apps/{app_id}/...`) and in your app's URL.

### 1.3 (Optional) initial bulk import

For a first load you can either let `base44_sync.py` push everything (Part 3),
or import once through the builder chat: upload
`data/out/surplus_records.csv` (≤10 MB) and ask it to import into
`SurplusRecord`, then run the sync script anyway to fill `external_key`.

---

## Part 2 — Configure the machine that runs the scraper

On your Windows PC (PowerShell), set the credentials as **user** environment
variables so they survive reboots:

```powershell
setx BASE44_APP_ID "<app id>"
setx BASE44_TOKEN  "<access token>"
```

Close and reopen the terminal, then verify:

```powershell
echo $env:BASE44_APP_ID
```

`base44_sync.py` reads only these two variables — nothing is written to disk
or git. (`.gitignore` already covers all runtime output.)

---

## Part 3 — Sync the data

From the repo root (`C:\Users\ritac\oneclickpublicrecords`):

```powershell
# 1. Dry-run: shows what WOULD be created/updated. Writes nothing.
.venv\Scripts\python base44_sync.py --entity SurplusRecord --from-db

# 2. Push for real (bulk-create new, bulk-update changed):
.venv\Scripts\python base44_sync.py --push --entity SurplusRecord --from-db

# 3. Push the forms catalog (from the forms scraper output):
.venv\Scripts\python base44_sync.py --push --entity FormDoc --from-csv data\out\forms_catalog.csv --key-fields state,doc_url
```

How it stays idempotent: every record carries `external_key` — for surplus
records it is the scraper's dedup key (`state|county|case_or_parcel_id|surplus_amount`),
for forms `state|doc_url`. Before writing, the script pages through the app's
existing records and turns repeats into updates instead of duplicates.
Re-running after every scrape is therefore always safe.

What appears in the app immediately: all scraped records, with `is_high_value`
already computed (surplus ≥ $25,000 by default; change
`HIGH_VALUE_THRESHOLD` in `scraper/config.py`).

### Syncing into the app's own entities (recommended for OneClickSurplusFunds)

If the app already has its own surplus model (`SurplusLead`), push directly
into it with field renames, constant pipeline fields, and county linking:

```powershell
.venv\Scripts\python base44_sync.py --push --entity SurplusLead --from-db ^
  --field-map "county=county_name,case_or_parcel_id=parcel_id,property_address=property_addr,external_key=dedupe_hash" ^
  --set "status=new,source=tax_sale_scraper" ^
  --link-counties
```

- `--set "field=value,..."` stamps constant fields on every record (useful
  for pipeline fields like `status`/`source`).
- `--link-counties` loads the app's `County` entity and fills `county_id` and
  `county_slug` on each record by matching state + county name, so leads join
  to county pages. Records with no matching County row are pushed anyway with
  those fields empty, and a count is reported.
- Records missing the entity's required fields are skipped (with reasons),
  never fail the batch.

### GitHub snapshot backup

`github_snapshot.py` commits a dated copy of the CSV output to a **private**
repo (surplus records contain owner names — never snapshot to a public repo):

```powershell
.venv\Scripts\python github_snapshot.py --extra data\out\forms_catalog.csv
```

Defaults to `ritacsolutionsllc/oneclicksurplusfunds` under `data/snapshots/`.
Requires git auth for that repo on the machine (the same one the Base44
export uses). Snapshotting is independent of the API sync — it is a backup,
not the integration path.

---

## Part 4 — Keep it fresh (Task Scheduler)

Run the scraper nightly, then sync:

```powershell
schtasks /create /tn "OneClickPublicRecords" /sc daily /st 03:00 /tr ^
 "cmd /c cd /d C:\Users\ritac\oneclickpublicrecords && .venv\Scripts\python -m scraper.main --state CA --state TX >> data\out\cron.log 2>&1 && .venv\Scripts\python base44_sync.py --push --entity SurplusRecord --from-db >> data\out\cron.log 2>&1 && .venv\Scripts\python base44_sync.py --push --entity FormDoc --from-csv data\out\forms_catalog.csv --key-fields state,doc_url >> data\out\cron.log 2>&1"
```

The scraper itself is incremental (SHA-256/ETag checkpoint), so unchanged
counties cost seconds; the sync then pushes only new/changed records.

---

## Part 5 — In-app usage tips

- **Alerts page**: filter `is_high_value = true` and `scraped_at` in the last
  7 days — that is your new high-value leads list.
- **County detail page**: link each record's `source_url` straight to the
  county document, and cross-reference `FormDoc` by state for the claim
  package (claim form, POA policy — see `forms/POA_GUIDE.md`).
- **Security**: surplus records contain owner names. Keep the entities'
  row-level security (rls) on so only signed-in users read them — the sync
  script writes with a full-access token and bypasses rls, which is exactly
  what you want.

---

## Alternative patterns (when to deviate)

| Pattern | Use when | How |
| --- | --- | --- |
| **Public JSON feed** | Display-only county registry / forms catalog, no tokens | Publish JSON to GitHub raw/Pages; a Base44 backend function fetches the public URL. **Never** publish surplus records this way (personal data). |
| **Inbound webhook** | You want the app to trigger a scrape on demand | Expose a small HTTP endpoint (e.g., GitHub Action on `repository_dispatch`) that runs the scraper and returns incremental records; call it from a Base44 backend function. |
| **CSV chat import only** | One-time prototypes | Upload CSV in builder chat (≤10 MB). No updates afterwards — chat import appends and duplicates. Not for production. |

## Troubleshooting

- **401 on sync** → token missing/expired; recreate on the API page, re-set
  `BASE44_TOKEN`.
- **404 on `/entities/...`** → the entity does not exist yet (most common), or
  the name is misspelled/case-mismatched (`SurplusRecord`, not
  `surplusrecords`). Diagnose and fix in one step:
  `python base44_sync.py --list-entities` (shows what exists), then
  `python base44_sync.py --ensure-entities` (auto-creates `SurplusRecord` and
  `FormDoc` if missing), then retry the push. If `--list-entities` itself
  404s, `BASE44_APP_ID` is wrong or your plan lacks the Apps API — check the
  Dashboard → API page.
- **Duplicates appearing** → you imported the same CSV via chat *and* the API;
  chat import doesn't set `external_key`. Delete those rows (Data → table →
  delete) and rely on the sync script only.
- **400 on `/v2/list`** → old script version sent `offset`, which the
  cursor-based endpoint doesn't accept. `git pull` to get the current script
  (it paginates with `cursor`/`has_more`), then retry.
- **Syncing into your app's own entities** → if your app already has a
  surplus-lead entity (e.g. `SurplusLead`), you can push straight into it and
  rename fields to match its schema instead of creating parallel entities:
  ```
  python base44_sync.py --push --entity SurplusLead --from-db \
      --field-map "case_or_parcel_id=parcel_id,surplus_amount=amount,property_address=address,claim_deadline=deadline_date,external_key=dedupe_hash"
  ```
  Check exact field names with `--list-entities` first.
- **Sync slow on first run** → first push creates every record; later runs
  only push deltas.
