"""Forms & requirements discovery.

Reads ``forms/state_forms_reference.csv``, visits each state program's pages,
and catalogs links to claim forms, POA / authorized-representative documents,
affidavits, and instructions into ``data/out/forms_catalog.csv``.

Optional ``--download`` stores matched documents under ``data/raw/forms/<STATE>/``.

Run:
    python -m scraper.forms --states CA,TX --download
    python -m scraper.forms            # catalog only, all states
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

try:
    from . import config
    from .discovery import DOC_EXT_RE
    from .downloader import Downloader
    from .utils import get_logger, registrable_domain
except ImportError:  # pragma: no cover
    import config
    from discovery import DOC_EXT_RE
    from downloader import Downloader
    from utils import get_logger, registrable_domain

logger = get_logger(__name__)

FORMS_REFERENCE = Path("forms/state_forms_reference.csv")

FORM_KEYWORDS = [
    "claim form", "power of attorney", "poa", "affidavit", "authorization",
    "authorized representative", "heir", "claimant", "claim instructions",
    "unclaimed property claim", "small estate", "how to claim",
]

CATALOG_FIELDS = [
    "state", "program_office", "form_name", "doc_url", "page_url",
    "matched_keyword", "file_ext", "local_path", "sha256", "scraped_at",
]


def load_reference(path: str | Path = FORMS_REFERENCE) -> list[dict]:
    path = Path(path)
    if not path.is_absolute():
        path = Path(__file__).resolve().parent.parent / path
    with path.open(newline="", encoding="utf-8-sig") as fh:
        return [dict(r) for r in csv.DictReader(fh) if r.get("state")]


def match_form_links(html: str, page_url: str, allowed_domain: str) -> list[dict]:
    """Return {form_name, doc_url, matched_keyword} for on-domain links whose
    text or href matches a form keyword."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")
    out: list[dict] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = urljoin(page_url, a["href"].strip())
        text = a.get_text(" ", strip=True)
        base = urlsplit(href)
        if base.scheme not in ("http", "https"):
            continue
        if registrable_domain(base.netloc) != allowed_domain:
            continue
        keyword = next((k for k in FORM_KEYWORDS if k in text.lower()), None)
        if not keyword or href in seen:
            continue
        seen.add(href)
        out.append({
            "form_name": text or base.path.rsplit("/", 1)[-1] or href,
            "doc_url": href,
            "matched_keyword": keyword,
        })
    return out


def run(states: list[str] | None = None, download: bool = False,
        reference: str | Path = FORMS_REFERENCE,
        dry_run: bool = False) -> list[dict]:
    rows = load_reference(reference)
    if states:
        wanted = {s.strip().upper() for s in states}
        rows = [r for r in rows if r["state"].upper() in wanted]

    downloader = Downloader()
    catalog: list[dict] = []
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    for ref in rows:
        state = ref["state"].upper()
        program = ref.get("program_office", "")
        domain = registrable_domain(urlsplit(ref["unclaimed_property_url"]).netloc)
        pages = [ref["unclaimed_property_url"]]
        for extra_col in ("claim_portal", "forms_url"):
            if ref.get(extra_col, "").strip():
                pages.append(ref[extra_col].strip())

        for page_url in pages:
            html = downloader.fetch_html(page_url)
            if html is None:
                logger.warning("[%s] could not fetch %s", state, page_url)
                continue
            final_url, html_text = html
            page_domain = registrable_domain(urlsplit(final_url).netloc)
            for hit in match_form_links(html_text, final_url, page_domain):
                entry = {
                    "state": state, "program_office": program,
                    "form_name": hit["form_name"], "doc_url": hit["doc_url"],
                    "page_url": final_url,
                    "matched_keyword": hit["matched_keyword"],
                    "file_ext": (DOC_EXT_RE.search(hit["doc_url"]).group(0)
                                 if DOC_EXT_RE.search(hit["doc_url"]) else "html"),
                    "local_path": "", "sha256": "", "scraped_at": now,
                }
                if download and entry["file_ext"] in ("pdf", "doc", "docx"):
                    result = downloader.fetch_document(hit["doc_url"], state)
                    if result.local_path:
                        entry["local_path"] = str(result.local_path)
                        entry["sha256"] = result.sha256
                catalog.append(entry)
        logger.info("[%s] catalogued %d form links", state,
                    sum(1 for c in catalog if c["state"] == state))

    out_path = config.OUT_DIR / "forms_catalog.csv"
    if dry_run:
        logger.info("Dry-run: %d form links matched, nothing downloaded "
                    "or written (catalog would be %s)", len(catalog), out_path)
        for entry in catalog[:10]:
            logger.info("  would catalog: [%s] %s -> %s", entry["state"],
                        entry["form_name"], entry["doc_url"])
        return catalog
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CATALOG_FIELDS)
        writer.writeheader()
        writer.writerows(catalog)
    logger.info("Forms catalog: %d entries -> %s", len(catalog), out_path)
    return catalog


def check_links(reference: str | Path = FORMS_REFERENCE) -> int:
    """Verify every URL in the reference; update the verified column
    (true = HTTP 200) and rewrite the file. Returns count of failures."""
    import concurrent.futures as cf

    import requests

    path = Path(reference)
    if not path.is_absolute():
        path = Path(__file__).resolve().parent.parent / path
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames or []
        rows = [dict(r) for r in reader]

    urls = sorted({r[c].strip() for r in rows
                   for c in ("unclaimed_property_url", "claim_portal",
                             "forms_url", "poa_form_url")
                   if r.get(c, "").strip()})

    def status(url: str) -> tuple[str, int | str]:
        try:
            resp = requests.get(
                url, timeout=config.REQUEST_TIMEOUT, stream=True,
                headers={"User-Agent": config.USER_AGENTS[0]})
            return url, resp.status_code
        except Exception as exc:  # noqa: BLE001
            return url, type(exc).__name__

    with cf.ThreadPoolExecutor(8) as ex:
        results = dict(ex.map(status, urls))

    failures = 0
    for row in rows:
        row["verified"] = ""
        for col in ("unclaimed_property_url", "claim_portal", "forms_url",
                    "poa_form_url"):
            url = row.get(col, "").strip()
            if not url:
                continue
            code = results.get(url, "?")
            if code == 200:
                row["verified"] = "true"
            else:
                failures += 1
                row["verified"] = row["verified"] or f"unverified ({code})"
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    logger.info("Link check: %d/%d URLs OK, %d not confirmed from this network",
                len(urls) - failures, len(urls), failures)
    return failures


def main() -> None:
    parser = argparse.ArgumentParser(description="Discover state claim/POA forms")
    parser.add_argument("--states", default="",
                        help="comma-separated state codes (default: all)")
    parser.add_argument("--reference", default=str(FORMS_REFERENCE))
    parser.add_argument("--download", action="store_true",
                        help="also download matched PDF/DOC documents")
    parser.add_argument("--check-links", action="store_true",
                        help="verify reference URLs and update the verified column")
    parser.add_argument("--dry-run", action="store_true",
                        help="discover and match form links but download nothing "
                             "and write no catalog")
    args = parser.parse_args()
    if args.check_links:
        sys.exit(0 if check_links(args.reference) == 0 else 1)
    states = [s for s in args.states.split(",") if s.strip()]
    run(states or None, download=args.download and not args.dry_run,
        reference=args.reference, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
