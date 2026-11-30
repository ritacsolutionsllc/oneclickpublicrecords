"""Central configuration for the surplus-funds scraper."""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DATA_DIR = Path(os.environ.get("SURPLUS_DATA_DIR", PROJECT_ROOT / "data"))
RAW_DIR = DATA_DIR / "raw"
OUT_DIR = DATA_DIR / "out"
CHECKPOINT_PATH = DATA_DIR / "checkpoint.json"
FAILED_LOG_PATH = OUT_DIR / "failed_files.log"
CSV_OUT_PATH = OUT_DIR / "surplus_records.csv"
DB_PATH = OUT_DIR / "surplus_records.sqlite3"

# --- Politeness / resilience -------------------------------------------------
REQUEST_TIMEOUT = 30          # seconds per HTTP request
RATE_LIMIT_SECONDS = 2.0      # minimum delay between hits to the same domain
MAX_RETRIES = 4               # attempts per URL
BACKOFF_BASE = 2.0            # exponential backoff base (2s, 4s, 8s, ...)
BACKOFF_MAX = 60.0            # backoff ceiling
CRAWL_MAX_DEPTH = int(os.environ.get("SURPLUS_CRAWL_MAX_DEPTH", 2))
MAX_PAGES_PER_SOURCE = int(os.environ.get("SURPLUS_MAX_PAGES_PER_SOURCE", 200))
WORKERS = int(os.environ.get("SURPLUS_WORKERS", 3))  # concurrent county workers

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64; rv:125.0) Gecko/20100101 Firefox/125.0",
]

# --- Parsing -----------------------------------------------------------------
PDF_TEXT_MIN_CHARS = 25       # below this a PDF page is considered scanned
OCR_DPI = 200                 # rasterization resolution for OCR fallback
TESSERACT_CMD = os.environ.get("SURPLUS_TESSERACT_CMD", "")  # e.g. C:/Program Files/Tesseract-OCR/tesseract.exe

# --- Output / alerts ---------------------------------------------------------
# Deduplication key (order matters); see normalizer.record_key().
DEDUP_FIELDS = ("state", "county", "case_or_parcel_id", "surplus_amount")
HIGH_VALUE_THRESHOLD = 25000.0   # USD; records at/above this are flagged
