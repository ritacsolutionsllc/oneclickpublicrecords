"""Source discovery.

Reads a seed CSV of county sources (sources.csv) and turns each enabled row
into a list of candidate document URLs:

- ``mode=seed``  : fetch the seed page and harvest document links from it.
- ``mode=crawl`` : follow internal pages whose text/URL matches the county
                   keywords (e.g. "surplus funds"), then harvest documents.

JS-rendered portals are handled by rendering with Playwright when the row has
``js_render=true`` (graceful fallback to plain HTML if Playwright is absent).
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from typing import Iterator
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

try:
    from . import config
    from .utils import domain_of, get_logger, registrable_domain
except ImportError:  # pragma: no cover
    import config
    from utils import domain_of, get_logger, registrable_domain

logger = get_logger(__name__)

DOC_EXT_RE = re.compile(
    r"\.(pdf|xlsx?|csv|docx?)(?:[?#].*)?$", re.IGNORECASE
)
DEFAULT_KEYWORDS = ["surplus", "excess proceeds", "unclaimed", "tax sale",
                    "tax defaulted", "auction"]


@dataclass
class Source:
    state: str
    county: str
    seed_url: str
    fips: str = ""
    mode: str = "seed"
    keywords: list[str] = field(default_factory=list)
    js_render: bool = False
    enabled: bool = True
    css_overrides: str = ""

    @property
    def domain(self) -> str:
        return domain_of(self.seed_url)

    def css_selectors(self) -> list[str]:
        """Per-county CSS/regex overrides come from the sources.csv column."""
        return [s.strip() for s in self.css_overrides.split(";") if s.strip()]


def load_sources(path: str | None = None) -> list[Source]:
    """Load enabled sources with a known seed URL from the seed CSV."""
    path = path or str(config.PROJECT_ROOT / "sources.csv")
    sources: list[Source] = []
    skipped_no_seed = skipped_disabled = 0
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            if str(row.get("enabled", "")).strip().lower() not in ("true", "1", "yes"):
                skipped_disabled += 1
                continue
            seed_url = (row.get("seed_url") or "").strip()
            if not seed_url:
                skipped_no_seed += 1
                continue
            keywords = [
                k.strip().lower()
                for k in (row.get("keywords") or "").split(",")
                if k.strip()
            ]
            sources.append(
                Source(
                    state=row["state"].strip(),
                    county=row["county"].strip(),
                    seed_url=seed_url,
                    fips=(row.get("fips") or "").strip(),
                    mode=(row.get("mode") or "seed").strip().lower(),
                    keywords=keywords or DEFAULT_KEYWORDS,
                    js_render=str(row.get("js_render", "")).lower() in ("true", "1", "yes"),
                    css_overrides=row.get("css_overrides") or "",
                )
            )
    logger.info("Loaded %d enabled sources from %s (disabled: %d, no seed URL: %d)",
                len(sources), path, skipped_disabled, skipped_no_seed)
    return sources


def fetch_rendered(url: str) -> tuple[str, str] | None:
    """Render a JS-heavy page with Playwright; return (final_url, html) or None."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.warning("js_render=true but playwright is not installed; using plain HTML")
        return None
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(user_agent=config.USER_AGENTS[0])
            page.goto(url, wait_until="networkidle", timeout=45_000)
            html = page.content()
            final_url = page.url
            browser.close()
            return (final_url, html)
    except Exception as exc:  # noqa: BLE001 - rendering failures fall back to HTML
        logger.warning("Playwright render failed for %s: %s", url, exc)
        return None


def keyword_match(url: str, text: str, keywords: list[str]) -> bool:
    haystack = f"{url} {text}".lower()
    return any(k in haystack for k in keywords)


def harvest_links(html: str, base_url: str, source: Source) -> tuple[list[str], list[str]]:
    """Split links into (document_urls, internal_page_urls).

    Links are kept when they resolve to the source's registrable domain OR
    the registrable domain of the page they were found on, so redirects to
    subdomains (www.foo.gov -> treasurer.foo.gov) do not discard results.
    """
    soup = BeautifulSoup(html, "lxml")
    selectors = source.css_selectors()
    anchors = soup.select(", ".join(selectors)) if selectors else soup.find_all("a")
    allowed = {registrable_domain(source.domain), registrable_domain(base_url)}
    docs, pages = [], []
    for a in anchors:
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("mailto:", "tel:", "javascript:")):
            continue
        absolute = urljoin(base_url, href)
        if registrable_domain(urlsplit(absolute).netloc) not in allowed:
            continue
        link_text = a.get_text(" ", strip=True)
        if DOC_EXT_RE.search(absolute):
            docs.append(absolute)
        elif source.mode == "crawl" and keyword_match(absolute, link_text, source.keywords):
            pages.append(absolute)
    return _dedupe(docs), _dedupe(pages)


def _dedupe(items: list[str]) -> list[str]:
    seen, out = set(), []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def discover(source: Source, fetch_html) -> Iterator[str]:
    """Yield candidate document URLs for one source.

    ``fetch_html`` is a callable(url) -> (final_url, html) | None injected by
    the caller (the downloader's polite fetch), keeping this module
    HTTP-agnostic. A seed_url that points directly at a document (PDF/XLSX/
    CSV/DOCX) is yielded as-is without fetching.
    """
    if DOC_EXT_RE.search(source.seed_url):
        yield source.seed_url
        return

    visited: set[str] = set()
    frontier: list[tuple[str, int]] = [(source.seed_url, 0)]
    doc_count = 0
    fetched = failed = 0

    while frontier and doc_count < config.MAX_PAGES_PER_SOURCE:
        url, depth = frontier.pop(0)
        if url in visited:
            continue
        visited.add(url)
        fetched_page = fetch_html(url)
        if not fetched_page:
            failed += 1
            logger.warning("[%s/%s] could not fetch page %s", source.state,
                           source.county, url)
            continue
        final_url, html = fetched_page
        fetched += 1
        docs, pages = harvest_links(html, final_url, source)
        for d in docs:
            doc_count += 1
            yield d
        if depth < config.CRAWL_MAX_DEPTH:
            for p in pages:
                if p not in visited:
                    frontier.append((p, depth + 1))

    logger.info("[%s/%s] discovered %d documents (pages fetched: %d, failed: %d)",
                source.state, source.county, doc_count, fetched, failed)
    if doc_count == 0 and fetched > 0:
        logger.warning(
            "[%s/%s] no documents found; try mode=crawl with broader keywords, "
            "a more specific seed_url, js_render=true for JS portals, or "
            "css_overrides to target the listing container", source.state,
            source.county)
