"""Persistence: SQLite database, CSV export, failed-file log."""

from __future__ import annotations

import csv
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

try:
    from . import config
    from .normalizer import OUTPUT_FIELDS
    from .utils import get_logger
except ImportError:  # pragma: no cover
    import config
    from normalizer import OUTPUT_FIELDS
    from utils import get_logger

logger = get_logger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS surplus_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    state TEXT NOT NULL,
    county TEXT NOT NULL,
    case_or_parcel_id TEXT NOT NULL DEFAULT '',
    owner_name TEXT DEFAULT '',
    property_address TEXT DEFAULT '',
    sale_date TEXT DEFAULT '',
    surplus_amount REAL,
    claim_deadline TEXT DEFAULT '',
    source_url TEXT DEFAULT '',
    file_last_updated TEXT DEFAULT '',
    scraped_at TEXT DEFAULT '',
    first_seen TEXT DEFAULT '',
    last_seen TEXT DEFAULT '',
    is_high_value INTEGER DEFAULT 0,
    UNIQUE(state, county, case_or_parcel_id, surplus_amount)
);
CREATE INDEX IF NOT EXISTS idx_county ON surplus_records(county);
CREATE INDEX IF NOT EXISTS idx_amount ON surplus_records(surplus_amount);
"""


def init_db(db_path: Path | None = None) -> sqlite3.Connection:
    db_path = db_path or config.DB_PATH
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    return conn


def upsert_records(conn: sqlite3.Connection, records: list[dict]) -> dict:
    """Upsert records; returns counts of new/updated rows for alerting."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    new = updated = 0
    for rec in records:
        row = {f: rec.get(f, "") for f in OUTPUT_FIELDS}
        row["surplus_amount"] = (
            float(rec["surplus_amount"]) if rec.get("surplus_amount") != "" else None
        )
        row["is_high_value"] = 1 if rec.get("is_high_value") else 0
        existing = conn.execute(
            "SELECT id FROM surplus_records WHERE state=? AND county=? "
            "AND case_or_parcel_id=? AND surplus_amount IS ? "
            "AND surplus_amount IS NOT NULL",
            (row["state"], row["county"], row["case_or_parcel_id"],
             row["surplus_amount"]),
        ).fetchone()
        if existing is None:
            # allow duplicate keys when amount is NULL/empty
            dup = conn.execute(
                "SELECT id FROM surplus_records WHERE state=? AND county=? "
                "AND case_or_parcel_id=? AND surplus_amount IS NULL",
                (row["state"], row["county"], row["case_or_parcel_id"]),
            ).fetchone() if row["surplus_amount"] is None else None
            if dup:
                conn.execute(
                    "UPDATE surplus_records SET last_seen=?, scraped_at=?, "
                    "owner_name=?, property_address=?, sale_date=?, "
                    "claim_deadline=?, source_url=?, file_last_updated=?, "
                    "is_high_value=? WHERE id=?",
                    (now, row["scraped_at"], row["owner_name"],
                     row["property_address"], row["sale_date"],
                     row["claim_deadline"], row["source_url"],
                     row["file_last_updated"], row["is_high_value"], dup[0]),
                )
                updated += 1
            else:
                conn.execute(
                    f"INSERT INTO surplus_records ({', '.join(OUTPUT_FIELDS)}, "
                    "first_seen, last_seen, is_high_value) "
                    f"VALUES ({', '.join('?' for _ in OUTPUT_FIELDS)}, ?, ?, ?)",
                    (*[row[f] for f in OUTPUT_FIELDS], now, now,
                     row["is_high_value"]),
                )
                new += 1
        else:
            conn.execute(
                "UPDATE surplus_records SET last_seen=?, scraped_at=?, "
                "owner_name=?, property_address=?, sale_date=?, "
                "claim_deadline=?, source_url=?, file_last_updated=?, "
                "is_high_value=? WHERE id=?",
                (now, row["scraped_at"], row["owner_name"],
                 row["property_address"], row["sale_date"], row["claim_deadline"],
                 row["source_url"], row["file_last_updated"],
                 row["is_high_value"], existing[0]),
            )
            updated += 1
    conn.commit()
    return {"new": new, "updated": updated}


def export_csv(conn: sqlite3.Connection, path: Path | None = None) -> Path:
    path = path or config.CSV_OUT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = OUTPUT_FIELDS + ["first_seen", "last_seen", "is_high_value"]
    rows = conn.execute(f"SELECT {', '.join(cols)} FROM surplus_records").fetchall()
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(cols)
        writer.writerows(rows)
    logger.info("Exported %d rows to %s", len(rows), path)
    return path


def log_failure(source_url: str, local_path: str, error: str,
                path: Path | None = None) -> None:
    """Append unparsable/failed files to data/out/failed_files.log."""
    path = path or config.FAILED_LOG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')}\t"
                 f"{source_url}\t{local_path}\t{error}\n")
