"""Tax-sale surplus-funds scraper.

Pipeline: discover -> download (cached) -> parse -> normalize -> dedupe ->
store (SQLite + CSV), with failed-file logging and new/high-value alerts.

Run from the project root:
    python -m scraper.main --sources sources.csv --incremental
"""

from __future__ import annotations

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import requests

if __package__ in (None, ""):  # allow `python scraper/main.py` too
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from . import config, discovery, parsers, storage
    from .downloader import Checkpoint, Downloader
    from .normalizer import dedupe, enrich_flags, normalize_rows, record_key
    from .utils import get_logger, safe_filename
except ImportError:  # pragma: no cover
    import config
    import discovery
    import parsers
    import storage
    from downloader import Checkpoint, Downloader
    from normalizer import dedupe, enrich_flags, normalize_rows, record_key
    from utils import get_logger, safe_filename

logger = get_logger(__name__)


def _store_records(raw_records: list[dict], source, conn, totals: dict,
                   known_keys: set, high_value: float,
                   file_last_updated: str = "") -> None:
    records = dedupe(raw_records)
    enrich_flags(records, known_keys, high_value)
    counts = storage.upsert_records(conn, records)
    totals["records"] += len(records)
    totals["new"] += counts["new"]
    totals["updated"] += counts["updated"]
    for rec in records:
        if rec["is_new"] and rec["is_high_value"]:
            logger.warning("NEW HIGH-VALUE: %s %s %s $%.2f %s",
                           rec["state"], rec["county"],
                           rec["case_or_parcel_id"], rec["surplus_amount"],
                           rec["source_url"])
    known_keys |= {record_key(r) for r in records}


def _seed_page_records(source, downloader, totals: dict) -> list[dict]:
    """Many counties publish the surplus list as an HTML table on the page
    itself rather than as a downloadable file; parse the seed page too."""
    if discovery.DOC_EXT_RE.search(source.seed_url):
        return []
    page = downloader.fetch_html(source.seed_url)
    if not page:
        return []
    final_url, html = page
    local = config.RAW_DIR / safe_filename(source.county) / "seed_page.html"
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text(html, encoding="utf-8")
    try:
        raw_rows = parsers.parse_html(local)
    except Exception as exc:  # noqa: BLE001 - a broken page must not stop the run
        totals["failures"] += 1
        storage.log_failure(source.seed_url, str(local), str(exc))
        return []
    if not raw_rows:
        return []
    logger.info("[%s/%s] seed page yielded %d raw rows", source.state,
                source.county, len(raw_rows))
    return normalize_rows(raw_rows, source_url=final_url,
                          county=source.county, state=source.state)


def _process_source(source, downloader, checkpoint, totals: dict) -> list[dict]:
    """Discover, download, and parse one county. Runs in a worker thread.
    Storage/alerting happen in the main thread."""
    records: list[dict] = []

    def fetch_html(url: str, _src=source):
        if _src.js_render:
            rendered = discovery.fetch_rendered(url)
            if rendered:
                return rendered
        return downloader.fetch_html(url)

    for doc_url in discovery.discover(source, fetch_html):
        result = downloader.fetch_document(doc_url, source.county)
        if not result.local_path:
            totals["failures"] += 1
            storage.log_failure(doc_url, "", result.error or "download_failed")
            continue
        if not result.changed:
            logger.info("[%s/%s] skipping unchanged: %s", source.state,
                        source.county, doc_url)
            continue
        totals["files"] += 1
        file_last_updated = checkpoint.get(doc_url).get("last_modified") or ""
        try:
            raw_rows = parsers.parse_any(result.local_path)
        except ValueError as exc:
            totals["failures"] += 1
            storage.log_failure(doc_url, result.local_path, str(exc))
            continue
        records.extend(normalize_rows(
            raw_rows, source_url=doc_url, county=source.county,
            state=source.state, file_last_updated=file_last_updated))

    records.extend(_seed_page_records(source, downloader, totals))
    return records


def run(sources_path: str, incremental: bool = True,
        high_value: float = config.HIGH_VALUE_THRESHOLD,
        dry_run: bool = False) -> dict:
    checkpoint = Checkpoint()
    downloader = Downloader(checkpoint=checkpoint)
    conn = None if dry_run else storage.init_db()

    known_keys: set[tuple] = set()
    if incremental:
        known_keys = {
            tuple(r) for r in conn.execute(
                "SELECT state, county, case_or_parcel_id, surplus_amount "
                "FROM surplus_records"
            )
        }

    totals = {"records": 0, "new": 0, "updated": 0, "failures": 0, "files": 0}
    sources = discovery.load_sources(sources_path)

    with ThreadPoolExecutor(max_workers=config.WORKERS) as pool:
        futures = {
            pool.submit(_process_source, source, downloader, checkpoint, totals):
            source for source in sources
        }
        for future in as_completed(futures):
            source = futures[future]
            try:
                records = future.result()
            except Exception as exc:  # noqa: BLE001 - one county must not kill the run
                logger.error("[%s/%s] worker failed: %s", source.state,
                             source.county, exc)
                continue
            totals["failures"] = totals.get("failures", 0)
            if dry_run:
                records = dedupe(records)
                enrich_flags(records, known_keys, high_value)
                totals["records"] += len(records)
                totals["new"] += sum(1 for r in records if r["is_new"])
                for rec in records:
                    if rec["is_new"] and rec["is_high_value"]:
                        logger.warning("NEW HIGH-VALUE (dry-run): %s %s %s $%.2f %s",
                                       rec["state"], rec["county"],
                                       rec["case_or_parcel_id"],
                                       rec["surplus_amount"], rec["source_url"])
            else:
                _store_records(records, source, conn, totals, known_keys,
                               high_value)
            logger.info("=== %s / %s done: +%d records (run totals: %s) ===",
                        source.state, source.county, len(records), totals)

    if not dry_run:
        storage.export_csv(conn)
    if conn:
        conn.close()
    if dry_run:
        logger.info("Dry-run complete — nothing was written: %s", totals)
    logger.info("Run complete: %s", totals)
    return totals


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="surplus-scraper",
        description="Scrape county tax-sale surplus/excess-proceeds records.",
    )
    ap.add_argument("--sources", default=str(config.PROJECT_ROOT / "sources.csv"),
                    help="Path to the seed sources CSV")
    ap.add_argument("--county", action="append",
                    help="Limit run to one or more counties (repeatable)")
    ap.add_argument("--state", action="append",
                    help="Limit run to one or more state abbreviations (repeatable)")
    ap.add_argument("--full", action="store_true",
                    help="Re-scrape even unchanged files (default: incremental)")
    ap.add_argument("--high-value", type=float, default=config.HIGH_VALUE_THRESHOLD,
                    help="USD threshold for high-value alerts")
    ap.add_argument("--dry-run", action="store_true",
                    help="discover/download/parse but write no database or CSV")
    args = ap.parse_args(argv)

    if args.county or args.state:
        args.sources = _filter_sources(args.sources, args.county or [],
                                       args.state or [])

    started = datetime.now(timezone.utc)
    totals = run(args.sources, incremental=not args.full, high_value=args.high_value,
                 dry_run=args.dry_run)
    print(f"Finished in {(datetime.now(timezone.utc) - started).total_seconds():.0f}s "
          f"-> {config.CSV_OUT_PATH}")
    return 0


def _filter_sources(sources_path: str, counties: list[str],
                    states: list[str]) -> str:
    """Write a filtered temp CSV for this run and return its path."""
    import csv as _csv

    wanted_counties = {c.lower() for c in counties}
    wanted_states = {s.lower() for s in states}
    rows = list(_csv.DictReader(open(sources_path, newline="", encoding="utf-8-sig")))
    fields = rows[0].keys() if rows else []
    filtered = [
        r for r in rows
        if r.get("county", "").lower() in wanted_counties
        or r.get("state", "").lower() in wanted_states
    ]
    tmp = Path(sources_path).with_suffix(".filtered.csv")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        writer = _csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(filtered)
    logger.info("Filtered sources: %d of %d rows", len(filtered), len(rows))
    return str(tmp)


if __name__ == "__main__":
    raise SystemExit(main())
