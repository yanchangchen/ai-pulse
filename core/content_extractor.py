"""Phase 10.1 — full-text article acquisition (evidence depth).

The archive has always been built from ``title + RSS summary`` (<=1,500 chars)
and prompted on ~300 chars per article.  This module fetches the article page,
extracts the body with **trafilatura** (readability fallback), and records the
result on ``articles``:

- ``content_text``      — the extracted body (empty when extraction failed)
- ``content_status``    — ``pending`` / ``full`` / ``summary_only`` / ``failed`` / ``skipped``
- ``content_fetched_at``— when the attempt last ran
- ``extractor``         — ``trafilatura`` / ``readability`` / ``none``
- ``content_error``     — short diagnostic (HTTP code, non-html, robots, ...)
- ``content_attempts``  — bounded retries for transient failures

Contracts:

* **Best-effort.** A failed fetch never raises into the ingestion pipeline;
  it records the failure and the article keeps its RSS summary.
* **Resumable by the database.** ``get_articles_for_content_backfill`` returns
  pending rows (and failed rows under the attempt cap), so re-running the
  backfill simply resumes where the previous run stopped.
* **Polite.** Per-host rate limiting, robots.txt checks (cached per origin),
  a descriptive User-Agent, and a hard cap on downloaded HTML.
* **Explicit fallback.** ``summary_only`` means "we fetched the page but could
  not extract a body; use the stored summary".  Consumers should always read
  ``COALESCE(content_text, summary)``.

The extraction body lives in ``extract_text``; the network policy lives in
``fetch_html`` / ``_robots_allowed`` / ``_throttle``.  Both halves are pure
enough to test without the network.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

STATUS_PENDING = "pending"
STATUS_FULL = "full"
STATUS_SUMMARY_ONLY = "summary_only"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"

_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
_ROBOTS_TTL_SECONDS = 3600.0
_ROBOTS_CACHE: Dict[str, tuple[float, bool]] = {}
_ROBOTS_LOCK = threading.Lock()
_HOST_LAST: Dict[str, float] = {}
_RATE_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# Network helpers
# ---------------------------------------------------------------------------

def fetch_html(
    url: str,
    timeout: float = 15.0,
    max_bytes: int = 2_000_000,
    user_agent: str = "",
) -> Dict:
    """Fetch an article page with a hard size cap.

    Returns a dict rather than raising:
    ``{ok, html, status_code, content_type, final_url, error, skipped, elapsed}``.
    """
    started = time.monotonic()
    headers = {"User-Agent": user_agent or "AIPulse/1.0", "Accept": _ACCEPT}
    try:
        resp = requests.get(
            url, headers=headers, timeout=timeout, allow_redirects=True
        )
    except requests.RequestException as exc:
        return {
            "ok": False, "html": "", "status_code": None,
            "content_type": "", "final_url": url,
            "error": f"request_error: {exc}", "skipped": False,
            "elapsed": time.monotonic() - started,
        }

    elapsed = time.monotonic() - started
    content_type = (resp.headers.get("Content-Type") or "").lower()
    final_url = getattr(resp, "url", url) or url

    if resp.status_code != 200:
        return {
            "ok": False, "html": "", "status_code": resp.status_code,
            "content_type": content_type, "final_url": final_url,
            "error": f"http_{resp.status_code}", "skipped": False,
            "elapsed": elapsed,
        }

    # A PDF or image is not an article page; mark it skipped rather than
    # retrying it forever.
    if content_type and "html" not in content_type and "xml" not in content_type:
        return {
            "ok": False, "html": "", "status_code": resp.status_code,
            "content_type": content_type, "final_url": final_url,
            "error": f"non_html: {content_type.split(';')[0]}", "skipped": True,
            "elapsed": elapsed,
        }

    raw = resp.content[:max_bytes]
    encoding = resp.encoding or "utf-8"
    try:
        html = raw.decode(encoding, errors="replace")
    except LookupError:
        html = raw.decode("utf-8", errors="replace")

    return {
        "ok": True, "html": html, "status_code": resp.status_code,
        "content_type": content_type, "final_url": final_url,
        "error": "", "skipped": False, "elapsed": elapsed,
    }


def _robots_allowed(url: str, user_agent: str, timeout: float) -> bool:
    """Cached robots.txt check. Unknown / unreachable -> allow (and log)."""
    from urllib.robotparser import RobotFileParser

    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    now = time.monotonic()
    with _ROBOTS_LOCK:
        cached = _ROBOTS_CACHE.get(origin)
        if cached and now - cached[0] < _ROBOTS_TTL_SECONDS:
            return cached[1]

    allowed = True
    robots_url = origin + "/robots.txt"
    try:
        resp = requests.get(
            robots_url,
            headers={"User-Agent": user_agent or "AIPulse/1.0"},
            timeout=min(timeout, 5.0),
        )
        if resp.status_code == 200:
            parser = RobotFileParser()
            parser.parse(resp.text.splitlines())
            allowed = parser.can_fetch(user_agent or "AIPulse", url)
        elif resp.status_code in (401, 403):
            allowed = False
        # 404 / other 4xx -> no robots file, allow.
    except Exception as exc:  # pragma: no cover - network dependent
        logger.debug("robots.txt check failed for %s: %s", origin, exc)

    with _ROBOTS_LOCK:
        _ROBOTS_CACHE[origin] = (now, allowed)
    return allowed


def _throttle(host: str, delay: float) -> None:
    """Per-host politeness delay (monotonic, thread-safe)."""
    if delay <= 0 or not host:
        return
    while True:
        with _RATE_LOCK:
            now = time.monotonic()
            last = _HOST_LAST.get(host, 0.0)
            if now - last >= delay:
                _HOST_LAST[host] = now
                return
            wait = delay - (now - last)
        time.sleep(wait)


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------

def _trafilatura_extract(html: str, url: str) -> str:
    try:
        import trafilatura

        return trafilatura.extract(
            html,
            url=url,
            include_comments=False,
            include_tables=False,
            favor_recall=True,
        ) or ""
    except Exception as exc:  # pragma: no cover - library dependent
        logger.debug("trafilatura extraction failed for %s: %s", url, exc)
        return ""


def _readability_extract(html: str, url: str) -> str:
    try:
        from readability import Document

        summary_html = Document(html).summary(html_partial=True)
        return BeautifulSoup(summary_html, "html.parser").get_text("\n", strip=True)
    except Exception as exc:  # pragma: no cover - library dependent
        logger.debug("readability extraction failed for %s: %s", url, exc)
        return ""


def _normalise_text(text: str) -> str:
    """Collapse whitespace and excessive blank lines without losing paragraphs."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    out: List[str] = []
    blank = False
    for line in lines:
        if line:
            out.append(line)
            blank = False
        elif not blank:
            out.append("")
            blank = True
    return "\n".join(out).strip()


def extract_text(html: str, url: str, min_chars: int = 400) -> tuple[str, str]:
    """Return ``(text, extractor)``; ``("", "none")`` when both extractors fail.

    Trafilatura is the primary extractor; readability is the fallback.  A body
    shorter than ``min_chars`` is treated as failed so a cookie banner or a
    one-line "enable JavaScript" page cannot masquerade as full text.
    """
    primary = _normalise_text(_trafilatura_extract(html, url))
    if len(primary) >= min_chars:
        return primary, "trafilatura"

    fallback = _normalise_text(_readability_extract(html, url))
    if len(fallback) >= min_chars:
        return fallback, "readability"

    return "", "none"


# ---------------------------------------------------------------------------
# Per-article orchestration
# ---------------------------------------------------------------------------

def _result(
    url: str,
    status: str,
    *,
    text: str = "",
    extractor: str = "none",
    error: str = "",
    http_status: Optional[int] = None,
    elapsed_ms: float = 0.0,
    final_url: str = "",
) -> Dict:
    return {
        "url": url,
        "status": status,
        "content_text": text,
        "extractor": extractor,
        "content_error": error[:500],
        "http_status": http_status,
        "elapsed_ms": round(elapsed_ms, 1),
        "final_url": final_url or url,
    }


def extract_article(
    url: str,
    summary: str = "",
    settings: Optional[Dict] = None,
) -> Dict:
    """Fetch and extract one article. Never raises.

    Status semantics:
    * ``full``         — an extractor produced >= ``content_min_chars``.
    * ``summary_only`` — the page was fetched but no body was extracted; the
      caller should use the RSS summary.
    * ``failed``       — network/HTTP error, or no body and no summary.
    * ``skipped``      — disabled, invalid/absent URL, robots-disallowed, or
      non-HTML content.  Not retried.
    """
    settings = settings or _settings()
    url = (url or "").strip()
    summary = (summary or "").strip()

    if not settings.get("content_extraction_enabled", True):
        return _result(url, STATUS_SKIPPED, error="extraction_disabled")

    parsed = urlparse(url)
    if not url or parsed.scheme not in ("http", "https") or not parsed.netloc:
        return _result(url, STATUS_SKIPPED, error="invalid_or_missing_url")

    ua = settings.get("content_user_agent") or "AIPulse/1.0"
    timeout = float(settings.get("content_fetch_timeout", 15))
    if settings.get("content_respect_robots", True) and not _robots_allowed(
        url, ua, timeout
    ):
        return _result(url, STATUS_SKIPPED, error="robots_disallowed")

    _throttle(parsed.netloc, float(settings.get("content_per_host_delay", 1.0)))

    fetched = fetch_html(
        url,
        timeout=timeout,
        max_bytes=int(settings.get("content_max_html_bytes", 2_000_000)),
        user_agent=ua,
    )
    elapsed_ms = float(fetched.get("elapsed") or 0.0) * 1000.0
    if not fetched.get("ok"):
        status = STATUS_SKIPPED if fetched.get("skipped") else STATUS_FAILED
        return _result(
            url, status,
            error=fetched.get("error") or "fetch_failed",
            http_status=fetched.get("status_code"),
            elapsed_ms=elapsed_ms,
            final_url=fetched.get("final_url", url),
        )

    text, extractor = extract_text(
        fetched.get("html", ""),
        fetched.get("final_url") or url,
        int(settings.get("content_min_chars", 400)),
    )
    if text:
        max_chars = int(settings.get("content_max_chars", 200_000))
        return _result(
            url, STATUS_FULL,
            text=text[:max_chars],
            extractor=extractor,
            http_status=fetched.get("status_code"),
            elapsed_ms=elapsed_ms,
            final_url=fetched.get("final_url", url),
        )

    # Fetched the page, but no usable body.
    status = STATUS_SUMMARY_ONLY if summary else STATUS_FAILED
    return _result(
        url, status,
        error="extraction_empty",
        http_status=fetched.get("status_code"),
        elapsed_ms=elapsed_ms,
        final_url=fetched.get("final_url", url),
    )


def _settings() -> Dict:
    from config.settings import get_content_settings

    return get_content_settings()


# ---------------------------------------------------------------------------
# Database-backed backfill
# ---------------------------------------------------------------------------

def backfill_content(
    total_limit: int = 0,
    dry_run: bool = False,
    between_pages_sleep: Optional[float] = None,
    source_filter: Optional[str] = None,
    include_failed: bool = False,
    progress: Optional[Callable[[str], None]] = None,
) -> Dict[str, int]:
    """Drain the content backlog. Returns a status -> count summary.

    ``total_limit`` 0 means "until the pending set is empty".  Resumability is
    the database: each successful update removes the row from the next RPC
    result.  A failed DB update is retried on the next run; the loop breaks if
    a whole page fails to update so it cannot spin.
    """
    settings = _settings()
    if not settings.get("content_extraction_enabled", True):
        return {"processed": 0, "disabled": 1}

    try:
        from core.supabase_client import get_supabase_manager

        manager = get_supabase_manager()
        if not manager or not manager.is_available():
            return {"processed": 0, "supabase_unavailable": 1}
    except Exception as exc:
        logger.debug("Content backfill skipped (no Supabase manager): %s", exc)
        return {"processed": 0, "supabase_unavailable": 1}

    page_size = max(1, int(settings.get("content_backfill_limit", 50)))
    max_attempts = max(1, int(settings.get("content_max_attempts", 3)))
    counts: Counter = Counter()
    total = 0
    seen: set[str] = set()

    while True:
        remaining = (total_limit - total) if total_limit else page_size
        if remaining <= 0:
            break
        rows = manager.get_articles_for_content_backfill(
            limit=min(page_size, remaining),
            source_filter=source_filter,
            include_failed=include_failed,
            max_attempts=max_attempts,
        ) or []
        if not rows:
            break

        updated_this_page = 0
        for row in rows:
            article_id = str(row.get("article_id") or row.get("id") or "")
            if not article_id or article_id in seen:
                continue
            seen.add(article_id)

            result = extract_article(
                row.get("link") or row.get("url") or "",
                row.get("summary") or "",
                settings,
            )
            counts[result["status"]] += 1
            total += 1
            if progress:
                progress(
                    f"[CONTENT] {total} processed "
                    f"({result['status']}: {result['content_error'] or 'ok'})"
                )

            if not dry_run:
                attempts = int(row.get("content_attempts") or 0) + 1
                if manager.update_article_content(
                    article_id=article_id,
                    content_text=result["content_text"] or None,
                    content_status=result["status"],
                    extractor=result["extractor"],
                    content_error=result["content_error"],
                    attempts=attempts,
                ):
                    updated_this_page += 1

            if total_limit and total >= total_limit:
                break

        # Dry runs never mutate rows, so one page is the whole answer.
        if dry_run:
            break
        # If nothing on the page could be written, stop rather than spin.
        if updated_this_page == 0:
            logger.warning("Content backfill: a page produced no DB updates; stopping.")
            break
        if between_pages_sleep:
            time.sleep(between_pages_sleep)

    counts["processed"] = total
    return dict(counts)


def extract_unfetched_articles(
    limit: int = 50,
    progress: Optional[Callable[[str], None]] = None,
    dry_run: bool = False,
) -> int:
    """Pipeline helper: fetch up to ``limit`` pending articles' full text.

    Returns the number of articles attempted.  Never raises.
    """
    try:
        result = backfill_content(
            total_limit=limit, dry_run=dry_run, progress=progress
        )
        return int(result.get("processed", 0))
    except Exception as exc:  # defensive: acquisition is advisory
        logger.warning("Full-text acquisition failed: %s", exc)
        return 0