"""Format-specific extraction: HTML tables, PDF, XLSX/XLS, CSV, DOCX.

Every public ``parse_*`` function returns ``list[dict[str, str]]`` — raw rows
with string keys/values. Normalization happens in normalizer.py.
"""

from __future__ import annotations

import re
from io import BytesIO
from pathlib import Path

try:
    from . import config
    from .utils import get_logger
except ImportError:  # pragma: no cover
    import config
    from utils import get_logger

logger = get_logger(__name__)

SUPPORTED_EXTS = {".html", ".htm", ".pdf", ".xlsx", ".xls", ".csv", ".docx"}


# --- HTML ---------------------------------------------------------------------
def parse_html(path: str | Path) -> list[dict[str, str]]:
    """Extract rows from every <table> on a page, using <th> as headers."""
    from bs4 import BeautifulSoup

    html = Path(path).read_text(encoding="utf-8", errors="replace")
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict[str, str]] = []
    for table in soup.find_all("table"):
        headers = [
            th.get_text(" ", strip=True) or f"col_{i}"
            for i, th in enumerate(table.find_all("th"))
        ]
        body_rows = table.find_all("tr")
        start = 1 if headers else 0
        if not headers and body_rows:
            first_cells = body_rows[0].find_all(["td", "th"])
            headers = [c.get_text(" ", strip=True) or f"col_{i}"
                       for i, c in enumerate(first_cells)]
            start = 1
        for tr in body_rows[start:]:
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
            if not any(cells):
                continue
            if len(cells) > len(headers):
                headers += [f"col_{i}" for i in range(len(headers), len(cells))]
            rows.append(dict(zip(headers, cells)))
    return rows


# --- Spreadsheets ---------------------------------------------------------------
def parse_spreadsheet(path: str | Path) -> list[dict[str, str]]:
    """Read .xlsx/.xls with pandas; every sheet, header in first row."""
    import pandas as pd

    rows: list[dict[str, str]] = []
    sheets = pd.read_excel(path, sheet_name=None, dtype=str, engine=None)
    for sheet_name, df in sheets.items():
        df = df.dropna(how="all")
        df.columns = [str(c).strip() for c in df.columns]
        for record in df.to_dict(orient="records"):
            cleaned = {
                str(k).strip(): ("" if v is None else str(v).strip())
                for k, v in record.items()
                if k and not str(k).startswith("Unnamed:")
            }
            if any(cleaned.values()):
                rows.append(cleaned)
    return rows


# --- CSV --------------------------------------------------------------------------
def parse_csv(path: str | Path) -> list[dict[str, str]]:
    import pandas as pd

    df = pd.read_csv(path, dtype=str, keep_default_na=False, on_bad_lines="skip")
    df.columns = [str(c).strip() for c in df.columns]
    return [
        {k: str(v).strip() for k, v in rec.items() if k}
        for rec in df.to_dict(orient="records")
        if any(str(v).strip() for v in rec.values())
    ]


# --- DOCX -----------------------------------------------------------------------
def parse_docx(path: str | Path) -> list[dict[str, str]]:
    """Extract tables from Word docs; falls back to one row of paragraph text."""
    from docx import Document

    doc = Document(str(path))
    rows: list[dict[str, str]] = []
    for table in doc.tables:
        grid = [[c.text.strip() for c in row.cells] for row in table.rows]
        if not grid:
            continue
        headers = grid[0]
        for cells in grid[1:]:
            if any(cells):
                rows.append(dict(zip(headers, cells)))
    if not rows:
        text = "\n".join(p.text.strip() for p in doc.paragraphs if p.text.strip())
        if text:
            rows.append({"text": text})
    return rows


# --- PDF (native text -> PyMuPDF fallback -> OCR) ---------------------------------
def _load_fitz():
    try:
        import pymupdf as fitz
        return fitz
    except ImportError:
        try:
            import fitz
            return fitz
        except ImportError:
            return None


# --- PDF word-coordinate table reconstruction -------------------------------------
_Y_TOL = 3.0          # points: words within this vertical distance share a line
_LABEL_GAP_MIN = 4.0  # points: minimum gap that can split two column labels
_AMOUNT_RE = re.compile(r"\d[\d,]*\.\d{2}")


def _band_lines(words: list[tuple]) -> list[dict]:
    """Group PyMuPDF word tuples into visual lines, sorted top-to-bottom."""
    lines: list[dict] = []
    for w in sorted(words, key=lambda w: (w[1], w[0])):
        for line in lines:
            if abs(line["y"] - w[1]) <= _Y_TOL:
                line["words"].append(w)
                break
        else:
            lines.append({"y": w[1], "words": [w]})
    for line in lines:
        line["words"].sort(key=lambda w: w[0])
    lines.sort(key=lambda l: l["y"])
    return lines


def _band_text(line: dict) -> str:
    return " ".join(w[4] for w in line["words"])


def _band_is_headerish(line: dict) -> bool:
    text = _band_text(line)
    if _AMOUNT_RE.search(text):
        return False
    canon = re.sub(r"[^a-z0-9]", "", text.lower())
    if not canon:
        return False
    from .normalizer import FIELD_ALIASES

    for aliases in FIELD_ALIASES.values():
        for alias in aliases:
            a = re.sub(r"[^a-z0-9]", "", alias.lower())
            if (len(a) >= 5 and a in canon) or canon == a:
                return True
    return False


def _band_is_label(line: dict) -> bool:
    """Continuation of a stacked header block: short text, no digits."""
    text = _band_text(line)
    return bool(text) and len(line["words"]) <= 4 and not any(
        ch.isdigit() for ch in text)


def _split_labels(words: list[tuple]) -> list[tuple[float, float, str]]:
    """Split one header line into (x0, x1, text) labels. The gap threshold
    adapts to the line's own word spacing so tracked-out labels stay whole
    while true column gaps (usually 3x+ the intra-label gap) split."""
    gaps = [b[0] - a[2] for a, b in zip(words, words[1:])]
    median_gap = sorted(gaps)[len(gaps) // 2] if gaps else 0.0
    threshold = max(2.5 * median_gap, _LABEL_GAP_MIN)
    labels, group = [], [words[0]]
    for prev, w in zip(words, words[1:]):
        if w[0] - prev[2] > threshold:
            labels.append((group[0][0], group[-1][2],
                           " ".join(g[4] for g in group)))
            group = [w]
        else:
            group.append(w)
    labels.append((group[0][0], group[-1][2], " ".join(g[4] for g in group)))
    return labels


def _header_labels(region: list[dict]) -> list[tuple[float, str]]:
    """Merge label boxes from a stacked or single-line header block."""
    boxes: list[tuple[float, float, str]] = []
    for line in region:
        boxes.extend(_split_labels(line["words"]))
    merged: list[list] = []
    for x0, x1, text in sorted(boxes):
        for m in merged:
            if not (x1 < m[0] - 5 or x0 > m[1] + 5):
                m[0], m[1] = min(m[0], x0), max(m[1], x1)
                if text not in m[2]:
                    m[2] = (m[2] + " " + text).strip()
                break
        else:
            merged.append([x0, x1, text])
    return sorted((m[0], m[1], m[2].strip()) for m in merged)


def _region_len(lines: list[dict], start: int) -> int:
    """Number of stacked header bands starting at `start`."""
    n = 1
    for line in lines[start + 1:]:
        if _band_is_label(line) and n < 12:
            n += 1
        else:
            break
    return n


def _words_page_rows(words: list[tuple]) -> list[dict[str, str]]:
    lines = _band_lines(words)
    candidates = [i for i, l in enumerate(lines) if _band_is_headerish(l)]
    if not candidates:
        return []
    # Pick the header block yielding the most column labels: document titles
    # often contain alias words ("... Excess Proceeds List") and must not be
    # mistaken for the table header.
    start, labels, region_len = max(
        ((i, _header_labels(lines[i:i + _region_len(lines, i)]),
          _region_len(lines, i)) for i in candidates),
        key=lambda t: len(t[1]),
    )
    if len(labels) < 2:
        return []
    headers = [text for _, _, text in labels]
    # Numeric cells are usually right-aligned, so the nearest label center is
    # a more reliable column signal than label-edge midpoints.
    centers = [(x0 + x1) / 2 for x0, x1, _ in labels]
    header_canons = {
        re.sub(r"[^a-z0-9]", "", _band_text(l).lower())
        for l in lines[start:start + region_len]}

    rows: list[dict[str, str]] = []
    for line in lines[start + region_len:]:
        canon = re.sub(r"[^a-z0-9]", "", _band_text(line).lower())
        if canon in header_canons:
            continue
        cells = [""] * len(labels)
        for w in line["words"]:
            center = (w[0] + w[2]) / 2
            idx = min(range(len(centers)), key=lambda i: abs(center - centers[i]))
            cells[idx] = (cells[idx] + " " + w[4]).strip()
        if not any(cells):
            continue
        filled = [i for i, c in enumerate(cells) if c]
        if len(filled) == 1 and rows:
            key = headers[filled[0]]
            if rows[-1].get(key):
                rows[-1][key] = (rows[-1][key] + " " + cells[filled[0]]).strip()
                continue
        rows.append(dict(zip(headers, cells)))
    return rows


def _pdf_words_rows(path: Path) -> list[dict[str, str]]:
    """Reconstruct tables from word coordinates. Handles layouts where plain
    text extraction stacks each column header (and sometimes each cell) on
    its own line, which defeats line-based parsing."""
    fitz = _load_fitz()
    if fitz is None:
        return []
    rows: list[dict[str, str]] = []
    try:
        with fitz.open(path) as pdf:
            for page in pdf:
                words = page.get_text("words")
                if words:
                    rows.extend(_words_page_rows(words))
    except Exception as exc:  # noqa: BLE001 - a corrupt page must not kill the run
        logger.warning("PyMuPDF word-table failed on %s: %s", path.name, exc)
    return rows


def _positional_rows(lines: list[str]) -> list[dict[str, str]]:
    """Turn PDF text lines into rows. If the first line looks like a header
    (any part matches a known field alias), map later lines positionally."""
    def split(line: str) -> list[str]:
        parts = [p.strip() for p in line.split("  ") if p.strip()]
        return parts if len(parts) >= 2 else []

    rows: list[dict[str, str]] = []
    headers: list[str] | None = None
    for line in lines:
        parts = split(line)
        if not parts:
            continue
        if headers is None:
            if any(_is_header_token(p) for p in parts):
                headers = parts
            else:
                rows.append({f"col_{i}": p for i, p in enumerate(parts)})
        else:
            cells = parts + [""] * (len(headers) - len(parts))
            row = dict(zip(headers, cells))
            if any(row.values()):
                rows.append(row)
    return rows


def _is_header_token(token: str) -> bool:
    from .normalizer import FIELD_ALIASES

    canon = re.sub(r"[^a-z0-9]", "", token.lower())
    return any(
        canon == re.sub(r"[^a-z0-9]", "", alias)
        for aliases in FIELD_ALIASES.values() for alias in aliases
    )


def parse_pdf(path: str | Path) -> list[dict[str, str]]:
    """Text-based PDFs via pdfplumber (tables) or PyMuPDF (words);
    scanned PDFs via Tesseract OCR. Returns pseudo-rows keyed by column."""
    path = Path(path)
    rows = _pdf_tables_pdfplumber(path)
    if not rows:
        rows = _pdf_words_rows(path)
    if not rows:
        rows = _pdf_text_pymupdf(path)
    if not rows and _pdf_needs_ocr(path):
        rows = _pdf_ocr(path)
    return rows


def _pdf_tables_pdfplumber(path: Path) -> list[dict[str, str]]:
    try:
        import pdfplumber
    except ImportError:
        return []
    rows: list[dict[str, str]] = []
    try:
        with pdfplumber.open(path) as pdf:
            for page in pdf.pages:
                for table in page.extract_tables():
                    if not table:
                        continue
                    headers = [(h or f"col_{i}").strip() if isinstance(h, str)
                               else f"col_{i}" for i, h in enumerate(table[0])]
                    for cells in table[1:]:
                        cells = [("" if c is None else str(c).strip()) for c in cells]
                        if any(cells):
                            rows.append(dict(zip(headers, cells)))
    except Exception as exc:  # noqa: BLE001 - a corrupt page must not kill the run
        logger.warning("pdfplumber failed on %s: %s", path.name, exc)
    return rows


def _pdf_text_pymupdf(path: Path) -> list[dict[str, str]]:
    try:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
    except ImportError:
        return []
    rows: list[dict[str, str]] = []
    try:
        with fitz.open(path) as pdf:
            for page in pdf:
                lines = [ln.strip() for ln in page.get_text().splitlines() if ln.strip()]
                rows.extend(_positional_rows(lines))
    except Exception as exc:  # noqa: BLE001
        logger.warning("PyMuPDF failed on %s: %s", path.name, exc)
    return rows


def _pdf_page_text(path: Path, page_no: int = 0) -> str:
    try:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        with fitz.open(path) as pdf:
            return pdf[page_no].get_text() if len(pdf) else ""
    except ImportError:
        try:
            import pdfplumber
            with pdfplumber.open(path) as pdf:
                return pdf.pages[0].extract_text() or ""
        except Exception:  # noqa: BLE001
            return ""
    except Exception:  # noqa: BLE001
        return ""


def _pdf_needs_ocr(path: Path) -> bool:
    return len(_pdf_page_text(path).strip()) < config.PDF_TEXT_MIN_CHARS


def _pdf_ocr(path: Path) -> list[dict[str, str]]:
    """Rasterize pages with PyMuPDF and OCR them with Tesseract."""
    try:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        import pytesseract
        from PIL import Image
    except ImportError as exc:
        logger.warning("OCR dependencies missing (%s); skipping %s", exc, path.name)
        return []
    if config.TESSERACT_CMD:
        pytesseract.pytesseract.tesseract_cmd = config.TESSERACT_CMD
    try:
        pytesseract.get_tesseract_version()
    except Exception:
        logger.warning("tesseract binary not available; skipping OCR for %s",
                       path.name)
        return []
    rows: list[dict[str, str]] = []
    try:
        with fitz.open(path) as pdf:
            for page in pdf:
                pix = page.get_pixmap(dpi=config.OCR_DPI)
                image = Image.open(BytesIO(pix.tobytes("png")))
                text = pytesseract.image_to_string(image)
                del image, pix
                rows.extend(_positional_rows(
                    [ln.strip() for ln in text.splitlines() if ln.strip()]))
    except Exception as exc:  # noqa: BLE001
        logger.warning("OCR failed on %s: %s", path.name, exc)
    return rows


# --- Dispatch ----------------------------------------------------------------------
def parse_any(path: str | Path) -> list[dict[str, str]]:
    """Parse a local file by extension; returns raw rows. Raises ValueError
    for unsupported types so callers can log them to failed_files.log."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in SUPPORTED_EXTS:
        raise ValueError(f"Unsupported file type: {ext}")
    parsers = {
        ".html": parse_html, ".htm": parse_html,
        ".pdf": parse_pdf,
        ".xlsx": parse_spreadsheet, ".xls": parse_spreadsheet,
        ".csv": parse_csv, ".docx": parse_docx,
    }
    try:
        return parsers[ext](path)
    except Exception as exc:
        raise ValueError(f"Parser error for {path.name}: {exc}") from exc
