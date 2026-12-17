"""Shared fixtures: sample files covering every supported format."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from scraper import config  # noqa: E402

SAMPLE_HTML = """<html><body>
<table>
  <tr><th>Case Number</th><th>Owner Name</th><th>Property Address</th>
      <th>Sale Date</th><th>Excess Proceeds</th><th>Claim Deadline</th></tr>
  <tr><td>2024-00123</td><td>  Jane Q. Public </td><td>123 Main St, Springfield</td>
      <td>3/15/2024</td><td>$12,345.67</td><td>June 14, 2024</td></tr>
  <tr><td>2024-00124</td><td>ACME Holdings LLC</td><td>456 Oak Ave</td>
      <td>04-02-2024</td><td>(500.00)</td><td></td></tr>
  <tr><td colspan="6">Total</td></tr>
  <tr><td></td><td></td><td></td><td></td><td></td><td></td></tr>
</table>
</body></html>"""


SAMPLE_CSV = """Parcel ID,Taxpayer,Situs Address,Date of Sale,Overbid,Claim By
APN-99887-22,Bob Smith,789 Elm Rd,2024-05-01,"$101,000.25",2024-11-01
APN-99887-23,City of Example,0 Null Way,2024-05-01,$250,2024-11-01
,,,,
"""


@pytest.fixture(scope="session")
def sample_html(tmp_path_factory) -> Path:
    p = tmp_path_factory.mktemp("samples") / "sample.html"
    p.write_text(SAMPLE_HTML, encoding="utf-8")
    return p


@pytest.fixture(scope="session")
def sample_csv(tmp_path_factory) -> Path:
    p = tmp_path_factory.mktemp("samples") / "sample.csv"
    p.write_text(SAMPLE_CSV, encoding="utf-8")
    return p


@pytest.fixture(scope="session")
def sample_xlsx(tmp_path_factory) -> Path:
    import pandas as pd

    p = tmp_path_factory.mktemp("samples") / "sample.xlsx"
    df = pd.DataFrame({
        "Case #": ["TC-2024-777", "TC-2024-778", "TOTAL"],
        "Owner": ["Dana White", "Estate of Black", ""],
        "Address": ["10 Cedar Ln", "22 Birch Dr", ""],
        "SaleDate": ["05/10/2024", "5/10/24", ""],
        "Excess Amount": ["$5,000", "USD 32000.50", ""],
    })
    df.to_excel(p, index=False)
    return p


@pytest.fixture(scope="session")
def sample_docx(tmp_path_factory) -> Path:
    from docx import Document

    p = tmp_path_factory.mktemp("samples") / "sample.docx"
    doc = Document()
    table = doc.add_table(rows=2, cols=3)
    hdr = table.rows[0].cells
    hdr[0].text, hdr[1].text, hdr[2].text = "Item Number", "Owner", "Amount"
    row = table.rows[1].cells
    row[0].text, row[1].text, row[2].text = "ITEM-42", "Grace Hopper", "$7,777.00"
    doc.save(str(p))
    return p


@pytest.fixture(scope="session")
def sample_pdf(tmp_path_factory) -> Path:
    """Generate a small native-text PDF with PyMuPDF."""
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz

    p = tmp_path_factory.mktemp("samples") / "sample.pdf"
    doc = fitz.open()
    page = doc.new_page()
    y = 72
    page.insert_text((72, y), "Case Number  Owner Name  Excess Proceeds", fontsize=11)
    page.insert_text((72, y + 20), "2024-00999  John Doe  $3,250.00", fontsize=11)
    page.insert_text((72, y + 40), "2024-01000  Mary Roe  $45,000.00", fontsize=11)
    doc.save(p)
    doc.close()
    return p


@pytest.fixture(autouse=True)
def isolated_config(tmp_path):
    """Point config output dirs at a temp dir for every test."""
    data = tmp_path / "data"
    config.DATA_DIR = data
    config.RAW_DIR = data / "raw"
    config.OUT_DIR = data / "out"
    config.CHECKPOINT_PATH = data / "checkpoint.json"
    config.FAILED_LOG_PATH = data / "out" / "failed_files.log"
    config.CSV_OUT_PATH = data / "out" / "surplus_records.csv"
    config.DB_PATH = data / "out" / "surplus_records.sqlite3"
    yield
