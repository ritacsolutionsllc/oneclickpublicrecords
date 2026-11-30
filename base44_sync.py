"""Push scraper results into a Base44 app via the Base44 Apps API.

Base44 apps expose a REST API (Dashboard -> API page -> create access token):
    https://app.base44.com/api/apps/{app_id}/entities/{Entity}/...

In your Base44 app, create entities named ``SurplusRecord`` and ``FormDoc``
(or set them via env). Then sync:

    python base44_sync.py                       # both datasets, dry-run by default
    python base44_sync.py --push --entity SurplusRecord --from-db
    python base44_sync.py --push --entity FormDoc --from-csv data/out/forms_catalog.csv

Environment:
    BASE44_APP_ID    app id from the Base44 dashboard URL
    BASE44_TOKEN     personal access token (full_access for writes)
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sqlite3
import sys
from pathlib import Path

API_BASE = "https://app.base44.com/api/apps"
BATCH = 200


def _auth() -> tuple[str, str]:
    app_id = os.environ.get("BASE44_APP_ID", "")
    token = os.environ.get("BASE44_TOKEN", "")
    if not app_id or not token:
        sys.exit("Set BASE44_APP_ID and BASE44_TOKEN (see module docstring).")
    return app_id, token


def records_from_db(db_path: Path) -> list[dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM surplus_records ORDER BY state, county, case_or_parcel_id")]
    conn.close()
    for r in rows:
        r["external_key"] = "|".join(str(r.get(f, "")) for f in
                                     ("state", "county", "case_or_parcel_id",
                                      "surplus_amount"))
    return rows


def records_from_csv(csv_path: Path, key_fields: list[str]) -> list[dict]:
    with csv_path.open(newline="", encoding="utf-8-sig") as fh:
        rows = [dict(r) for r in csv.DictReader(fh)]
    for r in rows:
        r["external_key"] = "|".join(str(r.get(f, "")) for f in key_fields)
    return rows


def push(records: list[dict], entity: str, dry_run: bool) -> None:
    import requests

    app_id, token = _auth()
    base = f"{API_BASE}/{app_id}/entities/{entity}"
    headers = {"Authorization": f"Bearer {token}",
               "Content-Type": "application/json"}

    # Existing keys -> update instead of create (no duplicate re-imports).
    existing: dict[str, str] = {}
    offset = 0
    while True:
        resp = requests.get(f"{base}/v2/list",
                            params={"offset": offset, "limit": BATCH},
                            headers=headers, timeout=60)
        resp.raise_for_status()
        payload = resp.json()
        data = payload.get("data", payload if isinstance(payload, list) else [])
        for rec in data:
            if rec.get("external_key"):
                existing[rec["external_key"]] = rec.get("id", "")
        if len(data) < BATCH:
            break
        offset += BATCH

    to_create = [r for r in records if r["external_key"] not in existing]
    to_update = [dict(r, id=existing[r["external_key"]])
                 for r in records if r["external_key"] in existing]
    print(f"{entity}: {len(records)} records -> {len(to_create)} create, "
          f"{len(to_update)} update")
    if dry_run:
        for r in to_create[:5]:
            print("  would create:", r["external_key"])
        return

    for i in range(0, len(to_create), BATCH):
        chunk = to_create[i:i + BATCH]
        resp = requests.post(f"{base}/bulk", json=chunk,
                             headers=headers, timeout=120)
        resp.raise_for_status()
        print(f"  created {i + len(chunk)}/{len(to_create)}")
    for i in range(0, len(to_update), BATCH):
        chunk = to_update[i:i + BATCH]
        resp = requests.put(f"{base}/bulk", json=chunk,
                            headers=headers, timeout=120)
        resp.raise_for_status()
        print(f"  updated {i + len(chunk)}/{len(to_update)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync scraper output to Base44")
    parser.add_argument("--push", action="store_true",
                        help="actually write; default is a dry-run")
    parser.add_argument("--entity", required=True,
                        help="Base44 entity name, e.g. SurplusRecord or FormDoc")
    parser.add_argument("--from-db", action="store_true",
                        help="sync surplus_records from SQLite")
    parser.add_argument("--from-csv", help="sync from a CSV file")
    parser.add_argument("--key-fields", default="state,doc_url",
                        help="comma-separated CSV fields forming external_key")
    parser.add_argument("--db", default="data/out/surplus_records.sqlite3")
    args = parser.parse_args()

    if args.from_db:
        records = records_from_db(Path(args.db))
    elif args.from_csv:
        records = records_from_csv(Path(args.from_csv),
                                   [f.strip() for f in args.key_fields.split(",")])
    else:
        sys.exit("Choose --from-db or --from-csv <path>.")
    push(records, args.entity, dry_run=not args.push)


if __name__ == "__main__":
    main()
