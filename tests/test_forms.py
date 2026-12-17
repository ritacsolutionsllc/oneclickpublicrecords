"""Unit tests for the forms/requirements discovery module."""

from __future__ import annotations

import csv
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from scraper import forms as forms_mod  # noqa: E402


SAMPLE_PAGE = """
<html><body>
<a href="/forms/claim-form.pdf">Unclaimed Property Claim Form</a>
<a href="/forms/poa.pdf">Power of Attorney for Claims</a>
<a href="https://external.example.com/claim.pdf">Claim form on another site</a>
<a href="/contact">Contact us</a>
<a href="/ heirship affidavit (pdf)">Heirship Affidavit Instructions</a>
</body></html>
"""


def test_match_form_links_finds_claim_and_poa():
    hits = forms_mod.match_form_links(SAMPLE_PAGE, "https://treasure.example.gov/programs/up",
                                      "example.gov")
    urls = {h["doc_url"] for h in hits}
    assert "https://treasure.example.gov/forms/claim-form.pdf" in urls
    assert "https://treasure.example.gov/forms/poa.pdf" in urls
    assert all(url.startswith("https://treasure.example.gov") for url in urls)


def test_match_form_links_rejects_foreign_domain_and_unmatched():
    hits = forms_mod.match_form_links(SAMPLE_PAGE, "https://treasure.example.gov/x",
                                      "example.gov")
    assert not any("external.example.com" in h["doc_url"] for h in hits)
    assert not any("/contact" in h["doc_url"] for h in hits)


def test_load_reference_has_all_states():
    rows = forms_mod.load_reference()
    states = {r["state"] for r in rows}
    assert len(rows) == 51
    for st in ("CA", "TX", "NY", "WY", "DC"):
        assert st in states
    assert all(r["poa_policy"] for r in rows)
    assert all(r["unclaimed_property_url"].startswith("http") for r in rows)


def test_reference_columns_aligned(tmp_path):
    rows = forms_mod.load_reference()
    for r in rows:
        assert "POA" not in r["poa_form_url"] or r["poa_form_url"].startswith("http")
        assert "verified" in r


def test_required_documents_scenarios():
    path = PROJECT_ROOT / "forms" / "required_documents.csv"
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    scenarios = {r["scenario"] for r in rows}
    assert "claim via power of attorney" in scenarios
    assert "heir / estate" in scenarios
    assert "county tax-sale surplus / excess proceeds" in scenarios
    assert all(r["doc_type"] and r["required_or_conditional"] for r in rows)
