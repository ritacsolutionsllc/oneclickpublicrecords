"""Shared helpers: logging, hashing, per-domain rate limiting, filesystem paths."""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

try:  # package import (python -m scraper.main) or direct script run
    from . import config
except ImportError:  # pragma: no cover
    import config


def get_logger(name: str) -> logging.Logger:
    """Module logger writing to console and data/out/scraper.log."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        logger.setLevel(logging.INFO)
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        logger.addHandler(sh)
        config.OUT_DIR.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(config.OUT_DIR / "scraper.log", encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    return logger


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def domain_of(url: str) -> str:
    return urlsplit(url).netloc.lower()


def registrable_domain(host: str) -> str:
    """Last two labels of a host so subdomains count as the same site
    (e.g. www.acgov.org and treasurer.acgov.org -> acgov.org)."""
    host = host.lower().strip(".")
    labels = host.split(".") if host else []
    return ".".join(labels[-2:]) if len(labels) >= 2 else host


class DomainRateLimiter:
    """Enforce a minimum delay between requests to the same domain (thread-safe)."""

    def __init__(self, delay: float = config.RATE_LIMIT_SECONDS) -> None:
        self.delay = delay
        self._next_allowed: dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, domain: str) -> None:
        with self._lock:
            now = time.monotonic()
            ready = self._next_allowed.get(domain, 0.0)
            sleep_for = max(0.0, ready - now)
            self._next_allowed[domain] = max(now, ready) + self.delay
        if sleep_for > 0:
            time.sleep(sleep_for)


def safe_filename(name: str, max_len: int = 120) -> str:
    keep = "".join(c if c.isalnum() or c in "._-" else "_" for c in name)
    return keep[:max_len] or "unnamed"


def raw_file_path(county: str, url: str) -> Path:
    """Deterministic local path for a downloaded document."""
    path_part = urlsplit(url).path.strip("/").replace("/", "_") or "index"
    return config.RAW_DIR / safe_filename(county) / safe_filename(path_part)
