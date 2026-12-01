"""Schema mapping, cleaning, normalization, deduplication, and alert flags."""

from __future__ import annotations

import re
from datetime import datetime, timezone

try:
    from . import config
    from .utils import get_logger
except ImportError:  # pragma: no cover
    import config
    from utils import get_logger

logger = get_logger(__name__)

OUTPUT_FIELDS = [
    "state", "county", "case_or_parcel_id", "owner_name", "property_address",
    "sale_date", "surplus_amount", "claim_deadline", "source_url",
    "file_last_updated", "scraped_at",
]

# Header aliases -> canonical field (matched lowercase, alphanumeric only).
FIELD_ALIASES = {
    "case_or_parcel_id": [
        "case", "casenumber", "case_no", "case_number", "parcel", "parcelid",
        "parcelnumber", "apn", "ain", "accountnumber", "taxsale", "sale",
        "certificate", "itemnumber", "item", "id", "defaultnumber",
    ],
    "owner_name": ["owner", "ownername", "recordowner", "previousowner",
                   "defendant", "taxpayer", "trustor", "name"],
    "property_address": [
        "address", "propertyaddress", "situs", "situsaddress", "location",
        "propertylocation", "streetaddress",
    ],
    "sale_date": ["saledate", "dateofsale", "auctiondate", "taxsaledate",
                  "depositdate"],
    "surplus_amount": [
        "surplus", "surplusamount", "surplusfunds", "excess", "excessproceeds",
        "excessamount", "excessfunds", "amount", "depositamount",
        "overbid", "overbidamount", "overage", "availableamount", "balance",
        "currentbalance", "value",
    ],
    "claim_deadline": [
        "deadline", "claimdeadline", "claimby", "filingdeadline",
        "expirationdate", "expires",
    ],
}

SUMMARY_ROW_RE = re.compile(r"^\s*(total|totals|subtotal|grand total|sum)\b", re.IGNORECASE)

DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y",
                "%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%Y/%m/%d", "%Y%m%d")


def canon_header(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", header.lower())


def map_headers(raw_row: dict[str, str]) -> dict[str, str]:
    """Map one raw row's keys onto canonical output fields."""
    mapped: dict[str, str] = {}
    for key, value in raw_row.items():
        canon = canon_header(key)
        for field, aliases in FIELD_ALIASES.items():
            if canon in {canon_header(a) for a in aliases} and not mapped.get(field):
                mapped[field] = str(value).strip()
    return mapped


def normalize_date(value: str) -> str | None:
    """Standardize to YYYY-MM-DD; returns None when not a recognizable date."""
    value = (value or "").strip()
    if not value:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    # A bare year is not enough to be a usable date.
    if re.fullmatch(r"\d{4}", value):
        return None
    logger.debug("Unparseable date: %r", value)
    return None


def normalize_amount(value: str) -> float | None:
    """'$12,345.67' / 'USD 12345' / '(500.00)' -> float; None when not money."""
    value = (value or "").strip()
    if not value:
        return None
    negative = value.startswith("(") and value.endswith(")")
    value = value.strip("()").replace("$", "").replace("USD", "")
    value = re.sub(r"[,\s]", "", value)
    if not re.fullmatch(r"-?\d+(\.\d+)?", value):
        return None
    amount = float(value)
    return -amount if negative else amount


def skip_reason(mapped: dict[str, str]) -> str | None:
    """Why a raw row cannot become a record, or None when it can."""
    mapped = {k: str(v).strip() for k, v in mapped.items() if str(v).strip()}
    if not mapped:
        return "empty row"
    if any(SUMMARY_ROW_RE.match(v) for v in mapped.values()):
        return "summary/total row"
    case_id = mapped.get("case_or_parcel_id", "")
    amount_raw = mapped.get("surplus_amount", "")
    amount = normalize_amount(amount_raw)
    if amount_raw and amount is None:
        return f"unparseable money value: {amount_raw!r}"
    has_subject = case_id or mapped.get("owner_name") or mapped.get("property_address")
    if not has_subject:
        return "no case id, owner, or address"
    if not case_id and amount is None:
        return "neither case id nor amount"
    return None


def normalize_row(mapped: dict[str, str], source_url: str, county: str, state: str,
                  file_last_updated: str | None = None,
                  scraped_at: str | None = None) -> dict | None:
    """Build one canonical record; None when the row is unusable
    (summary/total rows, empty rows, unparseable money, or rows with neither
    ID nor amount)."""
    mapped = {k: str(v).strip() for k, v in mapped.items() if str(v).strip()}
    if skip_reason(mapped):
        return None

    case_id = mapped.get("case_or_parcel_id", "")
    amount = normalize_amount(mapped.get("surplus_amount", ""))

    return {
        "state": state,
        "county": county,
        "case_or_parcel_id": case_id,
        "owner_name": mapped.get("owner_name", ""),
        "property_address": mapped.get("property_address", ""),
        "sale_date": normalize_date(mapped.get("sale_date", "")) or "",
        "surplus_amount": amount if amount is not None else "",
        "claim_deadline": normalize_date(mapped.get("claim_deadline", "")) or "",
        "source_url": source_url,
        "file_last_updated": file_last_updated or "",
        "scraped_at": scraped_at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def record_key(record: dict) -> tuple:
    """Deduplication key: county + case_or_parcel_id + surplus_amount (+ state)."""
    return tuple(str(record.get(f, "")).strip() for f in config.DEDUP_FIELDS)


def dedupe(records: list[dict]) -> list[dict]:
    seen, out = set(), []
    for rec in records:
        key = record_key(rec)
        if key in seen:
            continue
        seen.add(key)
        out.append(rec)
    return out


def enrich_flags(records: list[dict], known_keys: set[tuple],
                 high_value: float = config.HIGH_VALUE_THRESHOLD) -> list[dict]:
    """Attach is_new / is_high_value flags for alerting on incremental runs."""
    for rec in records:
        rec["is_new"] = record_key(rec) not in known_keys
        amount = rec.get("surplus_amount")
        rec["is_high_value"] = isinstance(amount, (int, float)) and amount >= high_value
    return records


def normalize_rows(raw_rows: list[dict[str, str]], source_url: str, county: str,
                   state: str, file_last_updated: str | None = None) -> list[dict]:
    """Map + clean a batch of raw parser rows into canonical records.
    Rows that cannot be cleaned are skipped and the skips are logged with
    their reasons (per-row at DEBUG, aggregated at INFO)."""
    from collections import Counter

    records = []
    reasons: Counter[str] = Counter()
    for raw in raw_rows:
        mapped = map_headers(raw)
        reason = skip_reason(mapped)
        if reason:
            reasons[reason.split(":")[0]] += 1
            logger.debug("[%s/%s] skipped row (%s): %r", state, county,
                         reason, raw)
            continue
        rec = normalize_row(mapped, source_url, county, state,
                            file_last_updated)
        if rec:
            records.append(rec)
    for reason, count in reasons.most_common():
        logger.info("[%s/%s] skipped %d row(s): %s", state, county, count,
                    reason)
    return records
