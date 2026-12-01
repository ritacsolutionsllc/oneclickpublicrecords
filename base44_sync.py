"""Push scraper results into a Base44 app via the Base44 Apps API.

Base44 apps expose a REST API (Dashboard -> API page -> create access token):
    https://app.base44.com/api/apps/{app_id}/...

Typical flow (entities must exist before pushing records):

    python base44_sync.py --list-entities      # see what exists in the app
    python base44_sync.py --ensure-entities    # create SurplusRecord + FormDoc if missing
    python base44_sync.py --entity SurplusRecord --from-db            # dry-run
    python base44_sync.py --push --entity SurplusRecord --from-db
    python base44_sync.py --push --entity FormDoc --from-csv data/out/forms_catalog.csv \
        --key-fields state,doc_url

To sync into an existing app entity instead (rename fields to match its
schema), e.g. an app with its own SurplusLead entity:

    python base44_sync.py --push --entity SurplusLead --from-db \
        --field-map "case_or_parcel_id=parcel_id,surplus_amount=amount,property_address=address,claim_deadline=deadline_date,external_key=dedupe_hash"

Environment:
    BASE44_APP_ID    app id from the Base44 dashboard URL
    BASE44_TOKEN     personal access token (full_access for --ensure-entities / --push)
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
BATCH = 100

TEXT = {"type": "string"}
NUMBER = {"type": "number"}
BOOL = {"type": "boolean"}

ENTITY_SCHEMAS: dict[str, dict] = {
    "SurplusRecord": {
        "properties": {
            "state": TEXT,
            "county": TEXT,
            "case_or_parcel_id": TEXT,
            "owner_name": TEXT,
            "property_address": TEXT,
            "sale_date": TEXT,
            "surplus_amount": NUMBER,
            "claim_deadline": TEXT,
            "source_url": TEXT,
            "file_last_updated": TEXT,
            "scraped_at": TEXT,
            "is_new": BOOL,
            "is_high_value": BOOL,
            "external_key": TEXT,
        },
        "required": ["state", "county", "case_or_parcel_id", "external_key"],
    },
    "FormDoc": {
        "properties": {
            "state": TEXT,
            "program_office": TEXT,
            "form_name": TEXT,
            "doc_url": TEXT,
            "page_url": TEXT,
            "matched_keyword": TEXT,
            "file_ext": TEXT,
            "local_path": TEXT,
            "sha256": TEXT,
            "scraped_at": TEXT,
            "external_key": TEXT,
        },
        "required": ["state", "form_name", "external_key"],
    },
}


def _auth() -> tuple[str, str]:
    app_id = os.environ.get("BASE44_APP_ID", "")
    token = os.environ.get("BASE44_TOKEN", "")
    if not app_id or not token:
        sys.exit("Set BASE44_APP_ID and BASE44_TOKEN (see module docstring).")
    return app_id, token


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}",
            "Content-Type": "application/json"}


def _die_http(resp, hint: str = "") -> None:
    body = ""
    try:
        body = resp.text[:500]
    except Exception:
        pass
    sys.exit(f"HTTP {resp.status_code} for {resp.url}\nResponse: {body}\n{hint}")


def list_entities() -> None:
    import requests

    app_id, token = _auth()
    resp = requests.get(f"{API_BASE}/{app_id}/entity-schemas",
                        headers=_headers(token), timeout=60)
    if resp.status_code != 200:
        _die_http(resp, "If this is a 404/401, check BASE44_APP_ID and that the "
                        "token is valid (Dashboard -> API page).")
    payload = resp.json()
    schemas = payload.get("schemas", [])
    print(f"App {app_id} has {len(schemas)} entities:")
    for s in schemas:
        name = s.get("entity_name", "?")
        schema = s.get("entity_schema") or {}
        props = ", ".join((schema.get("properties") or {}).keys())
        required = schema.get("required") or []
        req_note = f"  [required: {', '.join(required)}]" if required else ""
        print(f"  - {name}" + (f"  ({props})" if props else "") + req_note)
    if not schemas:
        print("  (none — run with --ensure-entities to create SurplusRecord and FormDoc)")


def ensure_entities() -> None:
    import requests

    app_id, token = _auth()
    root = f"{API_BASE}/{app_id}"
    headers = _headers(token)

    resp = requests.get(f"{root}/entity-schemas", headers=headers, timeout=60)
    if resp.status_code != 200:
        _die_http(resp, "Could not read existing entities; check BASE44_APP_ID/token.")
    existing = {s.get("entity_name") for s in resp.json().get("schemas", [])}

    for name, spec in ENTITY_SCHEMAS.items():
        if name in existing:
            print(f"  = {name} already exists, skipping")
            continue
        body = {"entity_name": name,
                "entity_schema": {"name": name, "type": "object",
                                  "properties": spec["properties"],
                                  "required": spec["required"]}}
        resp = requests.post(f"{root}/entity-schemas", headers=headers,
                             json=body, timeout=60)
        if resp.status_code in (200, 201):
            print(f"  + created {name}")
        else:
            _die_http(resp, f"Could not create {name}. You can create it in the "
                            "builder chat instead (see docs/BASE44_INTEGRATION.md Part 1.1).")
    print("Done. If your app UI does not show them yet, reload the builder — "
          "note the API-created schema may need a matching entities config file; "
          "the builder-chat route (docs/BASE44_INTEGRATION.md Part 1.1) is the durable one.")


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


def _coerce(v, ptype):
    """Coerce a value to the entity schema's declared property type."""
    if ptype in ("number", "integer"):
        if isinstance(v, bool):
            return None
        if isinstance(v, (int, float)):
            return v
        if isinstance(v, str):
            s = v.replace("$", "").replace(",", "").strip()
            if not s:
                return None
            try:
                return float(s) if ptype == "number" else int(float(s))
            except ValueError:
                return None
        return None
    if ptype == "boolean":
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            return v.strip().lower() in ("true", "1", "yes", "y")
        return None
    if ptype == "string":
        if v is None:
            return None
        s = str(v).strip()
        return s or None
    return v


US_STATE_NAMES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR",
    "california": "CA", "colorado": "CO", "connecticut": "CT",
    "delaware": "DE", "florida": "FL", "georgia": "GA", "hawaii": "HI",
    "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA",
    "kansas": "KS", "kentucky": "KY", "louisiana": "LA", "maine": "ME",
    "maryland": "MD", "massachusetts": "MA", "michigan": "MI",
    "minnesota": "MN", "mississippi": "MS", "missouri": "MO",
    "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM",
    "new york": "NY", "north carolina": "NC", "north dakota": "ND",
    "ohio": "OH", "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA",
    "rhode island": "RI", "south carolina": "SC", "south dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT",
    "virginia": "VA", "washington": "WA", "west virginia": "WV",
    "wisconsin": "WI", "wyoming": "WY", "district of columbia": "DC",
}


US_STATE_ABBR = {v: k for k, v in US_STATE_NAMES.items()}


def _state_variants(state: str) -> set[str]:
    s = state.strip().lower()
    if not s:
        return {""}
    variants = {s}
    if s in US_STATE_NAMES:
        variants.add(US_STATE_NAMES[s])
    if s.upper() in US_STATE_ABBR:
        variants.add(US_STATE_ABBR[s.upper()])
    return variants


def _fetch_counties(app_id: str, headers: dict) -> tuple[dict, dict]:
    """Load County rows as ({(state, name): rec}, {slug: rec})."""
    import requests

    by_key: dict[tuple[str, str], dict] = {}
    by_slug: dict[str, dict] = {}
    cursor = None
    while True:
        params = {"limit": 1000, "fields": "slug,name,state"}
        if cursor:
            params["cursor"] = cursor
        resp = requests.get(f"{API_BASE}/{app_id}/entities/County/v2/list",
                            params=params, headers=headers, timeout=60)
        if resp.status_code != 200:
            print(f"  warning: could not load County rows for linking "
                  f"(HTTP {resp.status_code})")
            return by_key, by_slug
        payload = resp.json()
        for c in payload.get("items") or []:
            name = str(c.get("name", "")).strip().lower()
            for s in _state_variants(str(c.get("state", ""))):
                by_key[(s, name)] = c
            slug = str(c.get("slug", "")).strip().lower()
            if slug:
                by_slug[slug] = c
        if not payload.get("has_more"):
            break
        cursor = payload.get("next_cursor")
        if not cursor:
            break
    return by_key, by_slug


def _match_county(by_key: dict, by_slug: dict, state: str, county: str) -> dict | None:
    name = str(county).strip().lower()
    if not name:
        return None
    for s in _state_variants(state):
        c = by_key.get((s, name))
        if c:
            return c
    slug = name.replace(" ", "-")
    c = by_slug.get(slug)
    if c:
        return c
    for s in sorted(_state_variants(state), key=len, reverse=True):
        c = by_slug.get(f"{slug}-{s.lower()}")
        if c:
            return c
    return None


def push(records: list[dict], entity: str, dry_run: bool,
         field_map: dict[str, str] | None = None, limit: int | None = None,
         set_fields: dict[str, str] | None = None,
         link_counties: bool = False) -> None:
    import requests

    app_id, token = _auth()
    base = f"{API_BASE}/{app_id}/entities/{entity}"
    headers = _headers(token)
    field_map = field_map or {}
    if limit is not None:
        records = records[:limit]
        print(f"--limit {limit}: pushing only the first {limit} record(s)")

    # Target entity's schema -> coerce values and enforce required fields.
    schema_props: dict = {}
    required: list[str] = []
    resp = requests.get(f"{API_BASE}/{app_id}/entity-schemas",
                        headers=headers, timeout=60)
    if resp.status_code == 200:
        for s in resp.json().get("schemas", []):
            if s.get("entity_name") == entity:
                es = s.get("entity_schema") or {}
                schema_props = es.get("properties") or {}
                required = es.get("required") or []
                break

    county_key, county_slug_idx = ({}, {})
    if link_counties:
        county_key, county_slug_idx = _fetch_counties(app_id, headers)
        print(f"  county link table: {len(county_key)} County rows loaded")

    prepared: list[tuple[str, dict]] = []
    skipped = 0
    unlinked = 0
    for r in records:
        key = str(r.get("external_key", ""))
        mapped = {field_map.get(k, k): v for k, v in r.items()}
        clean: dict = {}
        for k, v in mapped.items():
            prop = schema_props.get(k)
            ptype = prop.get("type") if isinstance(prop, dict) else prop
            v = _coerce(v, ptype)
            if v is None or v == "":
                continue
            clean[k] = v
        for k, v in (set_fields or {}).items():
            prop = schema_props.get(k)
            ptype = prop.get("type") if isinstance(prop, dict) else prop
            v = _coerce(v, ptype)
            if v is not None and v != "":
                clean[k] = v
        matched = True
        if link_counties:
            c = _match_county(county_key, county_slug_idx,
                              str(r.get("state", "")), str(r.get("county", "")))
            if c:
                if c.get("id"):
                    clean.setdefault("county_id", c["id"])
                if c.get("slug"):
                    clean.setdefault("county_slug", c["slug"])
            else:
                matched = False
        missing = [f for f in required if f not in clean]
        if missing:
            skipped += 1
            if skipped <= 3:
                print(f"  skipped (missing required {missing}): {key}")
            continue
        if not matched:
            unlinked += 1
        prepared.append((key, clean))
    if skipped:
        print(f"  skipped {skipped} record(s) missing required fields")
    if unlinked:
        print(f"  note: {unlinked} record(s) had no matching County row "
              "(county_id/county_slug left empty)")

    # Existing keys -> update instead of create (no duplicate re-imports).
    # v2/list is cursor-based: limit + cursor, response = items/next_cursor/has_more.
    # external_key may itself be renamed by --field-map (e.g. to dedupe_hash);
    # existing records must be read under that same name.
    key_field = field_map.get("external_key", "external_key")
    existing: dict[str, str] = {}
    cursor = None
    while True:
        params = {"limit": BATCH}
        if cursor:
            params["cursor"] = cursor
        resp = requests.get(f"{base}/v2/list", params=params,
                            headers=headers, timeout=60)
        if resp.status_code == 404:
            sys.exit(
                f"HTTP 404 for {resp.url}\n"
                f"Response: {resp.text[:300]}\n"
                f"The entity '{entity}' does not exist in app {app_id} "
                "(or the name's spelling/case differs).\n"
                "Fix: run  python base44_sync.py --list-entities  to see existing "
                "entities, then either\n"
                f"  python base44_sync.py --ensure-entities        (auto-create {entity})\n"
                "or create it in the builder chat (docs/BASE44_INTEGRATION.md Part 1.1), "
                "then retry this command.")
        if resp.status_code != 200:
            _die_http(resp, "Listing existing records failed. If this is a 400, "
                            "update to the latest base44_sync.py (git pull).")
        payload = resp.json()
        data = payload.get("items") or []
        for rec in data:
            if rec.get(key_field):
                existing[rec[key_field]] = rec.get("id", "")
        if not payload.get("has_more"):
            break
        cursor = payload.get("next_cursor")
        if not cursor:
            break

    to_create = [clean for key, clean in prepared if key not in existing]
    to_update = [dict(clean, entity_id=existing[key])
                 for key, clean in prepared if key in existing]
    print(f"{entity}: {len(prepared)} records -> {len(to_create)} create, "
          f"{len(to_update)} update")
    if dry_run:
        for clean in to_create[:5]:
            print("  would create:", clean.get(key_field, "?"))
        return

    for i in range(0, len(to_create), BATCH):
        chunk = to_create[i:i + BATCH]
        resp = requests.post(f"{base}/bulk", json=chunk,
                             headers=headers, timeout=120)
        if resp.status_code == 404:
            sys.exit(f"HTTP 404 creating records in {entity}: {resp.text[:300]}\n"
                     "Run --ensure-entities first.")
        if resp.status_code != 200 and resp.status_code != 201:
            _die_http(resp, "Bulk create failed — every record is validated before "
                            "any is written, so a bad field value rejects the whole "
                            "batch. The response body above names the problem.")
        print(f"  created {i + len(chunk)}/{len(to_create)}")
    for n, r in enumerate(to_update, 1):
        entity_id = r.pop("entity_id")
        resp = requests.put(f"{base}/{entity_id}", json=r,
                            headers=headers, timeout=60)
        if resp.status_code not in (200, 201):
            _die_http(resp, "Update failed.")
        if n % 50 == 0 or n == len(to_update):
            print(f"  updated {n}/{len(to_update)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync scraper output to Base44")
    parser.add_argument("--push", action="store_true",
                        help="actually write; default is a dry-run")
    parser.add_argument("--entity", default="",
                        help="Base44 entity name, e.g. SurplusRecord or FormDoc")
    parser.add_argument("--list-entities", action="store_true",
                        help="list entities that exist in the app and exit")
    parser.add_argument("--ensure-entities", action="store_true",
                        help="create SurplusRecord/FormDoc schemas if missing and exit")
    parser.add_argument("--from-db", action="store_true",
                        help="sync surplus_records from SQLite")
    parser.add_argument("--from-csv", help="sync from a CSV file")
    parser.add_argument("--key-fields", default="state,doc_url",
                        help="comma-separated CSV fields forming external_key")
    parser.add_argument("--field-map", default="",
                        help="rename fields before push: src=dst,src=dst "
                             "(to match an existing entity's schema)")
    parser.add_argument("--limit", type=int, default=None,
                        help="push only the first N records (test run)")
    parser.add_argument("--set", default="",
                        help="constant fields for every record: field=value,... "
                             "(e.g. status=new,source=tax_sale_scraper)")
    parser.add_argument("--link-counties", action="store_true",
                        help="resolve county_id/county_slug from the app's "
                             "County entity (state+county name match)")
    parser.add_argument("--db", default="data/out/surplus_records.sqlite3")
    args = parser.parse_args()

    if args.list_entities:
        list_entities()
        return
    if args.ensure_entities:
        ensure_entities()
        return

    if not args.entity:
        sys.exit("Choose --entity SurplusRecord or FormDoc "
                 "(or run --list-entities / --ensure-entities).")
    if args.from_db:
        records = records_from_db(Path(args.db))
    elif args.from_csv:
        records = records_from_csv(Path(args.from_csv),
                                   [f.strip() for f in args.key_fields.split(",")])
    else:
        sys.exit("Choose --from-db or --from-csv <path>.")
    field_map = {}
    if args.field_map:
        for pair in args.field_map.split(","):
            src, _, dst = pair.strip().partition("=")
            if src and dst:
                field_map[src] = dst
    set_fields = {}
    if args.set:
        for pair in args.set.split(","):
            k, _, v = pair.strip().partition("=")
            if k:
                set_fields[k] = v
    push(records, args.entity, dry_run=not args.push, field_map=field_map,
         limit=args.limit, set_fields=set_fields,
         link_counties=args.link_counties)


if __name__ == "__main__":
    main()
