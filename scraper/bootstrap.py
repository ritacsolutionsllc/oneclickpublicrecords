"""Generate sources.csv entries for every U.S. county.

Combines a Census-based county workbook (us_counties_list.xlsx) with a
community-maintained registry of county government sites to pick the best
available seed URL per county:

  1. direct excess-proceeds page  2. tax-sale page  3. treasurer page
  4. county homepage (crawl mode)  5. none -> disabled row

Registry source: github.com/ShamarRobinson/us-tax-sale-dashboard
(data/registry.json, fetched fresh with --refresh and cached locally).

Usage:
    python -m scraper.bootstrap                    # use cached registry
    python -m scraper.bootstrap --refresh          # re-download registry
    python -m scraper.bootstrap --counties-file my.xlsx --out sources.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

import requests

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from . import config
    from .utils import get_logger
except ImportError:  # pragma: no cover
    import config
    from utils import get_logger

logger = get_logger(__name__)

REGISTRY_URL = ("https://raw.githubusercontent.com/ShamarRobinson/"
                "us-tax-sale-dashboard/main/data/registry.json")
DEFAULT_COUNTIES_FILE = "us_counties_list.xlsx"
CACHE_PATH = config.DATA_DIR / "registry_cache.json"

DEFAULT_KEYWORDS = ("surplus funds,excess proceeds,tax sale,tax defaulted,"
                    "unclaimed funds")

SEED_PRIORITY = ("excess", "taxsale", "treasurer", "site")

# Hand-tuned rows take precedence over registry defaults, keyed by FIPS.
OVERRIDES: dict[str, dict] = {
    "06001": {  # Alameda County, CA: JS-rendered page on a redirecting subdomain
        "seed_url": "https://treasurer.acgov.org/tax-defaulted-land/",
        "mode": "crawl",
        "js_render": True,
    },
}

SOURCE_FIELDS = ["state", "county", "fips", "seed_url", "mode", "keywords",
                 "js_render", "enabled", "css_overrides", "notes"]

NAME_SUFFIX_RE = re.compile(
    r"\s+(County|Parish|Borough|Census Area|Municipality)$", re.IGNORECASE)


def clean_county_name(name: str) -> str:
    return NAME_SUFFIX_RE.sub("", (name or "").strip())


def read_county_workbook(path: Path) -> list[dict]:
    """Rows: state_abbr, county_name, fips from the Census-style workbook."""
    import pandas as pd

    df = pd.read_excel(path, dtype=str, header=None)
    counties = []
    for _, row in df.iterrows():
        state_abbr, name, fips = row[1], row[2], row[3]
        if not fips or not re.fullmatch(r"\d{5}", str(fips).strip()):
            continue  # title row / header row / blanks
        counties.append({
            "state": str(state_abbr).strip().upper(),
            "county": clean_county_name(str(name)),
            "fips": str(fips).strip().zfill(5),
        })
    return counties


def fetch_registry(cache_path: Path = CACHE_PATH, refresh: bool = False) -> dict:
    """Load the county-site registry, downloading it when stale or forced."""
    if not refresh and cache_path.exists():
        return json.loads(cache_path.read_text(encoding="utf-8"))
    logger.info("Downloading registry from %s", REGISTRY_URL)
    resp = requests.get(REGISTRY_URL, timeout=config.REQUEST_TIMEOUT,
                        headers={"User-Agent": config.USER_AGENTS[0]})
    resp.raise_for_status()
    registry = resp.json()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(registry), encoding="utf-8")
    return registry


def registry_by_fips(registry: dict) -> dict[str, dict]:
    return {c["fips"].zfill(5): c for c in registry.get("counties", [])}


def choose_seed(entry: dict) -> tuple[str, str]:
    """Best seed URL and mode: specific pages -> seed mode; homepage -> crawl."""
    for key in SEED_PRIORITY[:3]:
        url = (entry.get(key) or "").strip()
        if url:
            return url, "seed"
    site = (entry.get("site") or "").strip()
    if site:
        return site, "crawl"
    return "", ""


def build_rows(counties: list[dict], registry: dict) -> list[dict]:
    """Merge workbook counties with registry entries into sources.csv rows."""
    by_fips = registry_by_fips(registry)
    rows = []
    for c in counties:
        entry = by_fips.get(c["fips"], {})
        seed_url, mode = choose_seed(entry)
        override = dict(OVERRIDES.get(c["fips"], {}))
        seed_url = override.pop("seed_url", seed_url)
        mode = override.pop("mode", mode)
        enabled = "true" if seed_url else "false"
        notes_parts = []
        if not seed_url:
            notes_parts.append("No registry entry or site known; set seed_url manually")
        elif c["fips"] in OVERRIDES:
            notes_parts.append("Manually tuned entry")
        if entry.get("excess"):
            notes_parts.append("Registry has direct excess-proceeds page")
        notes = "; ".join(notes_parts)
        if not notes and seed_url:
            kind = next((k for k in SEED_PRIORITY if entry.get(k)), "")
            notes = f"registry seed: {kind}"
        rows.append({
            "state": c["state"],
            "county": c["county"],
            "fips": c["fips"],
            "seed_url": seed_url,
            "mode": mode,
            "keywords": DEFAULT_KEYWORDS,
            "js_render": str(override.pop("js_render", False)).lower(),
            "enabled": enabled,
            "css_overrides": "",
            "notes": notes,
        })
    return rows


def write_sources_csv(rows: list[dict], path: Path) -> Path:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=SOURCE_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return path


def bootstrap(counties_file: str | None = None, out_path: str | None = None,
              refresh: bool = False, dry_run: bool = False) -> dict:
    counties_file = counties_file or str(config.PROJECT_ROOT / DEFAULT_COUNTIES_FILE)
    out_path = out_path or str(config.PROJECT_ROOT / "sources.csv")
    counties = read_county_workbook(Path(counties_file))
    registry = fetch_registry(refresh=refresh)
    rows = build_rows(counties, registry)
    if dry_run:
        seeded = sum(1 for r in rows if r["seed_url"])
        summary = {"counties": len(rows), "seeded": seeded,
                   "unseeded": len(rows) - seeded, "out": out_path,
                   "dry_run": True}
        logger.info("Dry-run — sources.csv not written: %s", summary)
        return summary
    write_sources_csv(rows, Path(out_path))
    seeded = sum(1 for r in rows if r["seed_url"])
    summary = {"counties": len(rows), "seeded": seeded,
               "unseeded": len(rows) - seeded, "out": out_path}
    logger.info("Bootstrap complete: %s", summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="bootstrap",
        description="Generate sources.csv for every U.S. county workbook row.")
    ap.add_argument("--counties-file", default=None,
                    help="County workbook xlsx (default: us_counties_list.xlsx)")
    ap.add_argument("--out", default=None, help="Output CSV path (default: sources.csv)")
    ap.add_argument("--refresh", action="store_true",
                    help="Re-download the county-site registry")
    ap.add_argument("--dry-run", action="store_true",
                    help="Build rows and print the summary without writing sources.csv")
    args = ap.parse_args(argv)
    bootstrap(args.counties_file, args.out, refresh=args.refresh,
              dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
