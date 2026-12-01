"""Polite, resilient downloading with change detection and checkpoint resume.

Guarantees per the spec:
- robots.txt compliance per domain
- per-domain rate limiting (default 2s)
- exponential backoff retries on transient failures
- rotating User-Agent
- resume from checkpoint (data/checkpoint.json)
- change detection via ETag / Last-Modified / content SHA-256
"""

from __future__ import annotations

import json
import random
import threading
import time
import urllib.robotparser
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlsplit

import requests

try:
    from . import config
    from .utils import (
        DomainRateLimiter,
        get_logger,
        raw_file_path,
        sha256_bytes,
    )
except ImportError:  # pragma: no cover
    import config
    from utils import DomainRateLimiter, get_logger, raw_file_path, sha256_bytes

logger = get_logger(__name__)

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


@dataclass
class FetchResult:
    url: str
    status: int
    local_path: str | None
    sha256: str | None
    changed: bool          # True when new content was (re)written to disk
    error: str | None = None
    content: bytes | None = None   # populated for HTML page fetches
    final_url: str | None = None   # URL after redirects


class Checkpoint:
    """Persistent per-URL state enabling resume + change detection.

    Thread-safe: workers update concurrently during parallel runs.
    """

    def __init__(self, path: Path = config.CHECKPOINT_PATH) -> None:
        self.path = path
        self.state: dict[str, dict] = {}
        self._lock = threading.Lock()
        if path.exists():
            self.state = json.loads(path.read_text(encoding="utf-8"))
        path.parent.mkdir(parents=True, exist_ok=True)

    def get(self, url: str) -> dict:
        with self._lock:
            return dict(self.state.get(url, {}))

    def update(self, url: str, **fields) -> None:
        with self._lock:
            self.state.setdefault(url, {}).update(fields)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
            tmp.replace(self.path)


class Downloader:
    """Thread-safe when used concurrently: sessions are per-thread, while the
    rate limiter, robots cache, and checkpoint are shared (and locked)."""

    def __init__(self, session: requests.Session | None = None,
                 checkpoint: Checkpoint | None = None) -> None:
        self._local = threading.local()
        if session is not None:
            self._local.session = session
        self.checkpoint = checkpoint or Checkpoint()
        self.rate_limiter = DomainRateLimiter()
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._robots_lock = threading.Lock()

    @property
    def session(self) -> requests.Session:
        if not hasattr(self._local, "session"):
            self._local.session = requests.Session()
        return self._local.session

    # --- robots.txt -----------------------------------------------------------
    def _allowed(self, url: str) -> bool:
        domain = urlsplit(url).netloc.lower()
        with self._robots_lock:
            if domain not in self._robots:
                rp = urllib.robotparser.RobotFileParser()
                robots_url = f"{urlsplit(url).scheme}://{domain}/robots.txt"
                try:
                    resp = self.session.get(
                        robots_url, timeout=config.REQUEST_TIMEOUT,
                        headers=self._headers(),
                    )
                    rp.parse(resp.text.splitlines() if resp.status_code == 200 else [])
                except requests.RequestException as exc:
                    logger.warning("robots.txt fetch failed for %s: %s", domain, exc)
                    rp.parse([])  # fail open only if we could not read robots at all
                self._robots[domain] = rp
        rp = self._robots[domain]
        allowed = rp.can_fetch(config.USER_AGENTS[0], url)
        if not allowed:
            logger.info("robots.txt disallows %s", url)
        return allowed

    # --- headers --------------------------------------------------------------
    def _headers(self, extra: dict | None = None) -> dict:
        headers = {
            "User-Agent": random.choice(config.USER_AGENTS),
            "Accept": "text/html,application/pdf,application/vnd.ms-excel,"
                      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,*/*",
            "Accept-Language": "en-US,en;q=0.9",
        }
        headers.update(extra or {})
        return headers

    # --- fetch ----------------------------------------------------------------
    @staticmethod
    def _key(url: str, county: str = "") -> str:
        """Checkpoint key. County-scoped so a shared URL (state portal, common
        form) downloaded for one county is not treated as 'unchanged' for all."""
        return f"{county.lower()}::{url}" if county else url

    def fetch_html(self, url: str) -> tuple[str, str] | None:
        """Fetch a page as text (used by discovery). Returns
        (final_url, html) after redirects, or None on failure."""
        if not self._allowed(url):
            return None
        result = self._fetch_with_retries(url, "html")
        if result is None or result.content is None:
            return None
        return (result.final_url or result.url,
                result.content.decode("utf-8", errors="replace"))

    def fetch_document(self, url: str, county: str) -> FetchResult:
        """Download a document with caching/change detection. Never raises."""
        if not self._allowed(url):
            return FetchResult(url, 0, None, None, changed=False, error="robots_disallowed")
        try:
            result = self._fetch_with_retries(url, "document", county=county)
        except Exception as exc:  # noqa: BLE001 - downloader never raises to callers
            logger.error("Download failed %s: %s", url, exc)
            self.checkpoint.update(self._key(url, county),
                                   last_status="error", last_error=str(exc))
            return FetchResult(url, 0, None, None, changed=False, error=str(exc))
        if result is None:
            return FetchResult(url, 0, None, None, changed=False, error="unreachable")
        return result

    def _fetch_with_retries(self, url: str, kind: str, county: str = ""):
        domain = urlsplit(url).netloc.lower()
        key = self._key(url, county) if kind == "document" else url
        prev = self.checkpoint.get(key)
        extra_headers = {}
        if prev.get("etag"):
            extra_headers["If-None-Match"] = prev["etag"]
        if prev.get("last_modified"):
            extra_headers["If-Modified-Since"] = prev["last_modified"]

        last_exc: Exception | None = None
        for attempt in range(1, config.MAX_RETRIES + 1):
            self.rate_limiter.wait(domain)
            try:
                resp = self.session.get(
                    url, headers=self._headers(extra_headers),
                    timeout=config.REQUEST_TIMEOUT, stream=False,
                )
                if resp.status_code == 304:
                    logger.info("Unchanged (304): %s", url)
                    return FetchResult(url, 304, prev.get("local_path"),
                                       prev.get("sha256"), changed=False)
                if kind == "html" and 300 <= resp.status_code < 400:
                    resp.raise_for_status()  # let requests resolve redirects first
                if resp.status_code in RETRYABLE_STATUS:
                    self._backoff(attempt, url, f"HTTP {resp.status_code}")
                    continue
                resp.raise_for_status()
            except requests.RequestException as exc:
                last_exc = exc
                self._backoff(attempt, url, str(exc))
                continue

            content = resp.content
            digest = sha256_bytes(content)
            if kind == "html":
                self.checkpoint.update(url, last_status="ok", sha256=digest)
                return FetchResult(url, resp.status_code, None, digest,
                                   changed=True, content=content,
                                   final_url=str(resp.url))

            if prev.get("sha256") == digest and prev.get("local_path") and \
                    Path(prev["local_path"]).exists():
                logger.info("Content unchanged, skipping write: %s", url)
                return FetchResult(url, resp.status_code, prev["local_path"],
                                   digest, changed=False)

            local = raw_file_path(county or domain, url)
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(content)
            self.checkpoint.update(
                key, last_status="ok", sha256=digest, local_path=str(local),
                etag=resp.headers.get("ETag"),
                last_modified=resp.headers.get("Last-Modified"),
                content_type=resp.headers.get("Content-Type", ""),
            )
            return FetchResult(url, resp.status_code, str(local), digest, changed=True)

        if last_exc:
            logger.error("Giving up on %s after %d attempts: %s",
                         url, config.MAX_RETRIES, last_exc)
        return None

    def _backoff(self, attempt: int, url: str, reason: str) -> None:
        delay = min(config.BACKOFF_BASE ** attempt, config.BACKOFF_MAX)
        jitter = random.uniform(0, delay * 0.1)
        logger.warning("Attempt %d failed for %s (%s); retrying in %.1fs",
                       attempt, url, reason, delay + jitter)
        time.sleep(delay + jitter)
