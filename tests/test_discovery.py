"""Tests for discovery: redirect/subdomain handling and direct-document seeds."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from scraper.discovery import Source, discover, harvest_links, load_sources


def _source(seed_url="https://www.foo.gov/treasurer/", mode="seed") -> Source:
    return Source(state="CA", county="Test", seed_url=seed_url, mode=mode,
                  keywords=["surplus", "tax sale"])


def test_harvest_links_allows_redirect_subdomain():
    src = _source()  # seed host www.foo.gov
    html = '<a href="https://treasurer.foo.gov/list.pdf">Surplus Funds</a>'
    docs, pages = harvest_links(html, "https://treasurer.foo.gov/", src)
    assert docs == ["https://treasurer.foo.gov/list.pdf"]


def test_harvest_links_rejects_foreign_domains():
    src = _source()
    html = ('<a href="https://unrelated.example.com/a.pdf">pdf</a>'
            '<a href="https://evil.foo.org/a.pdf">lookalike</a>')
    docs, _ = harvest_links(html, "https://treasurer.foo.gov/", src)
    assert docs == []


def test_crawl_mode_follows_keyword_pages():
    src = _source(mode="crawl")
    html = ('<a href="/surplus-funds/">Surplus Funds List</a>'
            '<a href="/contact/">Contact</a>')
    docs, pages = harvest_links(html, "https://treasurer.foo.gov/", src)
    assert docs == []
    assert "https://treasurer.foo.gov/surplus-funds/" in pages
    assert "https://treasurer.foo.gov/contact/" not in pages


def test_discover_yields_seed_document_without_fetching():
    src = _source(seed_url="https://treasurer.foo.gov/surplus-list.pdf")

    def fetch_html(url):  # must not be called for a direct-document seed
        raise AssertionError("fetch_html called for document seed")

    assert list(discover(src, fetch_html)) == ["https://treasurer.foo.gov/surplus-list.pdf"]


def test_discover_uses_final_url_after_redirect():
    src = _source()  # seed host www.foo.gov; server redirects to treasurer subdomain

    def fetch_html(url):
        return ("https://treasurer.foo.gov/treasurer/",
                '<a href="/surplus.pdf">Surplus List</a>')

    docs = list(discover(src, fetch_html))
    assert docs == ["https://treasurer.foo.gov/surplus.pdf"]


def test_discover_warns_but_survives_failed_pages(capsys):
    src = _source(mode="crawl")

    def fetch_html(url):
        return None

    assert list(discover(src, fetch_html)) == []


def test_load_sources_parses_enabled_rows(tmp_path):
    csv = tmp_path / "sources.csv"
    csv.write_text(
        "state,county,seed_url,mode,keywords,js_render,enabled,css_overrides,notes\n"
        "CA,Alameda,https://x.gov/,seed,\"surplus,excess\",true,true,tbl a;div a,\n"
        "CA,Disabled,https://y.gov/,seed,,false,false,,\n",
        encoding="utf-8",
    )
    sources = load_sources(str(csv))
    assert len(sources) == 1
    s = sources[0]
    assert s.county == "Alameda"
    assert s.keywords == ["surplus", "excess"]
    assert s.js_render is True
    assert s.css_selectors() == ["tbl a", "div a"]
