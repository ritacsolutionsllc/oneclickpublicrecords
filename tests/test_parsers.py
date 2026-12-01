"""Unit tests for parsers and the normalizer using local sample data."""

from __future__ import annotations

import sqlite3

import pytest

from scraper import parsers, storage
from scraper import config
from scraper.normalizer import (
    dedupe,
    enrich_flags,
    map_headers,
    normalize_amount,
    normalize_date,
    normalize_rows,
    normalize_row,
    record_key,
)


# --- parsers --------------------------------------------------------------------
def test_parse_html_extracts_headers_and_rows(sample_html):
    rows = parsers.parse_html(sample_html)
    assert len(rows) == 3  # Total row kept, blank row dropped; normalizer filters Total
    assert rows[0]["Case Number"] == "2024-00123"
    assert "Excess Proceeds" in rows[0]


def test_parse_csv(sample_csv):
    rows = parsers.parse_csv(sample_csv)
    assert len(rows) == 2  # blank trailing line dropped
    assert rows[0]["Parcel ID"] == "APN-99887-22"
    assert rows[0]["Overbid"] == "$101,000.25"


def test_parse_xlsx_all_sheets(sample_xlsx):
    rows = parsers.parse_spreadsheet(sample_xlsx)
    assert len(rows) == 3
    assert rows[1]["Excess Amount"] == "USD 32000.50"


def test_parse_docx_table(sample_docx):
    rows = parsers.parse_docx(sample_docx)
    assert rows[0] == {"Item Number": "ITEM-42", "Owner": "Grace Hopper",
                       "Amount": "$7,777.00"}


def test_parse_pdf_native_text(sample_pdf):
    rows = parsers.parse_pdf(sample_pdf)
    assert rows, "expected rows from native-text PDF"
    joined = " ".join(str(v) for r in rows for v in r.values())
    assert "2024-00999" in joined
    assert "45,000.00" in joined


def test_parse_pdf_column_layout_from_word_coordinates(tmp_path):
    fitz = pytest.importorskip("pymupdf")
    path = tmp_path / "excess.pdf"
    doc = fitz.open()
    page = doc.new_page()
    header = [("Item Number", 30), ("Parcel Number", 95),
              ("Previous Owner", 200), ("Excess Proceeds", 330)]
    for text, x in header:
        page.insert_text((x, 80), text, fontsize=9)
    data = [("1", 30), ("0123-456-000", 95), ("DOE, JANE TR", 200),
            ("$ 12,345.67", 330)]
    for text, x in data:
        page.insert_text((x, 100), text, fontsize=9)
    doc.save(path)
    rows = parsers.parse_pdf(path)
    assert rows, "expected reconstructed rows from column-layout PDF"
    from scraper.normalizer import map_headers

    mapped = map_headers(rows[0])
    assert mapped["case_or_parcel_id"] == "1"
    assert "DOE" in mapped["owner_name"]
    assert normalize_amount(mapped["surplus_amount"]) == 12345.67


def test_normalize_row_requires_subject():
    from scraper.normalizer import map_headers, normalize_row

    assert normalize_row(map_headers({"Excess Proceeds": "$ 443,933.15"}),
                         "u", "c", "s") is None
    assert normalize_row(map_headers({"Excess Proceeds": "$ 443,933.15",
                                      "Previous Owner": "DOE JANE"}),
                         "u", "c", "s") is not None


def test_parse_any_rejects_unsupported(tmp_path):
    bad = tmp_path / "file.xyz"
    bad.write_text("nope")
    with pytest.raises(ValueError):
        parsers.parse_any(bad)


# --- normalization ----------------------------------------------------------------
def test_normalize_date_formats():
    assert normalize_date("3/15/2024") == "2024-03-15"
    assert normalize_date("June 14, 2024") == "2024-06-14"
    assert normalize_date("2024-05-01") == "2024-05-01"
    assert normalize_date("") is None
    assert normalize_date("not a date") is None
    assert normalize_date("2024") is None  # bare year is not actionable


def test_normalize_amount_formats():
    assert normalize_amount("$12,345.67") == 12345.67
    assert normalize_amount("USD 32000.50") == 32000.50
    assert normalize_amount("(500.00)") == -500.00
    assert normalize_amount("2,500") == 2500.0
    assert normalize_amount("") is None
    assert normalize_amount("N/A") is None


def test_map_headers_aliases():
    mapped = map_headers({"Parcel ID": "X1", "Taxpayer": "X2",
                          "Overbid": "X3", "Date of Sale": "X4"})
    assert mapped["case_or_parcel_id"] == "X1"
    assert mapped["owner_name"] == "X2"
    assert mapped["surplus_amount"] == "X3"
    assert mapped["sale_date"] == "X4"


def test_map_headers_common_county_variants():
    mapped = map_headers({"Case #": "C9", "Excess Amount": "$99,999.99"})
    assert mapped["case_or_parcel_id"] == "C9"
    assert normalize_amount(mapped["surplus_amount"]) == 99999.99


def test_normalize_row_drops_summary_and_empty():
    assert normalize_row({"Case Number": "Total", "Owner Name": ""},
                        "http://x", "Alameda", "CA") is None
    assert normalize_row({"Case Number": "", "Excess": ""},
                        "http://x", "Alameda", "CA") is None


def test_normalize_row_mohave_style_excess_list():
    rec = normalize_row(
        map_headers({"Case Number": "2024-02336", "Trustor": "ROBERT C. GINGRICH",
                     "Deposit Date": "12/30/2024",
                     "Deposit Amount": "$77,786.38",
                     "Current Balance": "$25,928.80"}),
        "https://www.mohave.gov/excess/", "Mohave", "AZ")
    assert rec["case_or_parcel_id"] == "2024-02336"
    assert rec["owner_name"] == "ROBERT C. GINGRICH"
    assert rec["sale_date"] == "2024-12-30"
    assert rec["surplus_amount"] == 77786.38


def test_normalize_row_full_record(sample_html):
    rows = parsers.parse_html(sample_html)
    records = normalize_rows(rows, "http://example.gov/list", "Alameda", "CA")
    assert len(records) == 2  # Total row and blank row dropped
    rec = records[0]
    assert rec["case_or_parcel_id"] == "2024-00123"
    assert rec["owner_name"] == "Jane Q. Public"
    assert rec["sale_date"] == "2024-03-15"
    assert rec["surplus_amount"] == 12345.67
    assert rec["claim_deadline"] == "2024-06-14"
    assert rec["source_url"] == "http://example.gov/list"
    assert rec["scraped_at"]


def test_negative_surplus_preserved():
    rec = normalize_row(map_headers({"Case Number": "2024-00124",
                                     "Excess Proceeds": "(500.00)"}),
                        "http://x", "Alameda", "CA")
    assert rec["surplus_amount"] == -500.0


# --- dedup + flags ------------------------------------------------------------------
def _rec(case_id, amount):
    return {"state": "CA", "county": "Alameda", "case_or_parcel_id": case_id,
            "owner_name": "", "property_address": "", "sale_date": "",
            "surplus_amount": amount, "claim_deadline": "",
            "source_url": "u", "file_last_updated": "", "scraped_at": ""}


def test_dedupe_key():
    assert len(dedupe([_rec("A", 100.0), _rec("A", 100.0), _rec("A", 200.0)])) == 2
    assert record_key(_rec("A", 100.0)) == ("CA", "Alameda", "A", "100.0")


def test_enrich_flags_new_and_high_value():
    known = {record_key(_rec("OLD", 10.0))}
    records = enrich_flags([_rec("NEW", 99999.0), _rec("OLD", 10.0)], known,
                           high_value=25000.0)
    by_id = {r["case_or_parcel_id"]: r for r in records}
    assert by_id["NEW"]["is_new"] is True
    assert by_id["NEW"]["is_high_value"] is True
    assert by_id["OLD"]["is_new"] is False
    assert by_id["OLD"]["is_high_value"] is False


# --- storage --------------------------------------------------------------------------
def test_upsert_and_export_csv(isolated_config):
    conn = storage.init_db()
    records = dedupe(normalize_rows(
        parsers.parse_html(_write_html()), "http://x/list", "Alameda", "CA"))
    counts = storage.upsert_records(conn, records)
    assert counts["new"] == 2
    counts2 = storage.upsert_records(conn, records)
    assert counts2["new"] == 0
    assert counts2["updated"] == 2
    out = storage.export_csv(conn)
    assert out.exists() and out.read_text().count("\n") >= 3
    conn.close()


def test_failed_log(isolated_config):
    storage.log_failure("http://x/a.pdf", "/tmp/a.pdf", "corrupt")
    content = config.FAILED_LOG_PATH.read_text()
    assert "http://x/a.pdf" in content and "corrupt" in content


def test_sqlite_uniqueness(isolated_config):
    conn = storage.init_db()
    rec = _rec("DUP", 5.0)
    storage.upsert_records(conn, [rec, dict(rec)])
    n = conn.execute("SELECT COUNT(*) FROM surplus_records").fetchone()[0]
    assert n == 1
    conn.close()


def _write_html():
    import tempfile

    path = tempfile.NamedTemporaryFile(suffix=".html", delete=False)
    path.write(b"<table><tr><th>Case Number</th><th>Excess Proceeds</th></tr>"
               b"<tr><td>C1</td><td>$10.00</td></tr>"
               b"<tr><td>C2</td><td>$20.00</td></tr></table>")
    return path.name


def test_normalize_row_skips_unparseable_money_with_case_id():
    row = {"Parcel ID": "001-113-03", "Excess": "N/A", "Owner": "SMITH JOHN"}
    records = normalize_rows([row], source_url="http://x", county="Lincoln",
                             state="NV")
    assert records == []


def test_normalize_row_keeps_blank_money_with_case_id():
    row = {"Parcel ID": "001-121-13", "Excess": "", "Owner": "SMITH JOHN"}
    records = normalize_rows([row], source_url="http://x", county="Lincoln",
                             state="NV")
    assert len(records) == 1
    assert records[0]["surplus_amount"] == ""
