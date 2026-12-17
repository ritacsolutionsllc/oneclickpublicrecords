"""Tests for the sources.csv bootstrap generator."""

from __future__ import annotations

import csv
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from scraper import discovery
from scraper.bootstrap import (
    build_rows,
    choose_seed,
    clean_county_name,
    read_county_workbook,
    write_sources_csv,
)


def test_choose_seed_priority():
    entry = {"site": "http://site.gov", "treasurer": "http://t.gov",
             "taxsale": "http://sale.gov", "excess": "http://excess.gov"}
    assert choose_seed(entry) == ("http://excess.gov", "seed")
    assert choose_seed({"site": "http://site.gov", "treasurer": "http://t.gov"}) \
        == ("http://t.gov", "seed")
    assert choose_seed({"site": "http://site.gov"}) == ("http://site.gov", "crawl")
    assert choose_seed({}) == ("", "")


def test_clean_county_name():
    assert clean_county_name("Autauga County") == "Autauga"
    assert clean_county_name("Ascension Parish") == "Ascension"
    assert clean_county_name("Aleutians East Borough") == "Aleutians East"
    assert clean_county_name("Yukon-Koyukuk Census Area") == "Yukon-Koyukuk"
    assert clean_county_name("Miami-Dade County") == "Miami-Dade"


def test_build_rows_maps_by_fips_with_override():
    counties = [
        {"state": "AZ", "county": "Mohave", "fips": "04015"},
        {"state": "CA", "county": "Alameda", "fips": "06001"},
        {"state": "XX", "county": "Nowhere", "fips": "99999"},
    ]
    registry = {"counties": [{
        "fips": "04015", "label": "Mohave County",
        "site": "https://www.mohave.gov/",
        "treasurer": "https://www.mohave.gov/treasurer/",
        "excess": "https://www.mohave.gov/excess/",
    }]}
    rows = build_rows(counties, registry)
    assert len(rows) == 3

    mohave = rows[0]
    assert mohave["seed_url"] == "https://www.mohave.gov/excess/"
    assert mohave["mode"] == "seed" and mohave["enabled"] == "true"
    assert "excess-proceeds" in mohave["notes"]

    alameda = rows[1]
    assert alameda["seed_url"] == "https://treasurer.acgov.org/tax-defaulted-land/"
    assert alameda["js_render"] == "true"
    assert alameda["mode"] == "crawl"

    nowhere = rows[2]
    assert nowhere["seed_url"] == "" and nowhere["enabled"] == "false"


def test_write_and_reload_roundtrip(tmp_path):
    counties = [{"state": "AZ", "county": "Mohave", "fips": "04015"},
                {"state": "XX", "county": "Nowhere", "fips": "99999"}]
    registry = {"counties": [{
        "fips": "04015", "site": "https://www.mohave.gov/",
        "treasurer": "https://www.mohave.gov/treasurer/",
    }]}
    out = tmp_path / "sources.csv"
    write_sources_csv(build_rows(counties, registry), out)

    sources = discovery.load_sources(str(out))
    assert len(sources) == 1  # unseeded row skipped
    assert sources[0].county == "Mohave"
    assert sources[0].fips == "04015"
    assert sources[0].seed_url == "https://www.mohave.gov/treasurer/"


def test_read_county_workbook_skips_header_rows():
    pytest.importorskip("openpyxl")
    wb = PROJECT_ROOT / "us_counties_list.xlsx"
    if not wb.exists():
        pytest.skip("workbook not bundled")
    counties = read_county_workbook(wb)
    assert len(counties) >= 3000
    fips_list = [c["fips"] for c in counties]
    assert len(fips_list) == len(set(fips_list))
    assert all(len(c["fips"]) == 5 for c in counties)
    assert {"AL", "TX", "CA"} <= {c["state"] for c in counties}
