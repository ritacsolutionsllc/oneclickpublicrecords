---
applyTo: "**/*.py"
---

# Scraper coding instructions

Apply these rules to every Python file in this repository.

## Money values

- Clean money values (`"$1,234.56"`, `"(1,234)"`, blanks) to floats, or skip
  the row with a logged reason.
- Use `scraper/normalizer.py::normalize_amount` — it handles `$`, commas,
  `USD`, and parenthesized negatives, and returns `None` for blanks and
  unparseable values.
- A row whose non-empty money value cannot be cleaned is skipped by
  `normalize_row`, and the skip is counted and logged with its reason
  (see `normalize_rows` — per-row reasons at DEBUG, an aggregate summary
  at INFO).

## Dates

- Dates go out as ISO `YYYY-MM-DD` (`scraper/normalizer.py::normalize_date`).
  Bare years are rejected; unparseable dates become an empty string, never a
  guessed value.

## Bulk pushes

- Send bulk pushes in chunks of 100 so one bad row can't fail the batch
  (`BATCH = 100` in `base44_sync.py`). Note Base44 validates every record in
  a chunk before writing any, so also pre-filter records against the target
  entity's schema and skip-with-reason anything that can't satisfy a
  required field (the sync script does this; keep it that way).

## Dry runs

- Every script needs a `--dry-run` flag that performs the work except the
  durable writes:
  - `python -m scraper.main --dry-run` — full discover/download/parse cycle,
    but no SQLite upserts and no CSV export.
  - `python -m scraper.forms --dry-run` — discover and match form links,
    but no downloads and no catalog CSV.
  - `python -m scraper.bootstrap --dry-run` — build the county source rows
    and print the summary, but don't write `sources.csv`.
  - `base44_sync.py` — dry-run is the default; `--push` is the explicit
    write.
  - `github_snapshot.py --dry-run` — verify inputs and print the snapshot
    plan, but no clone/commit/push.
