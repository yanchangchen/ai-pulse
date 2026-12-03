"""Tests for Phase 10.1 — full-text acquisition (no network)."""
from core import content_extractor as cx


SETTINGS = {
    "content_extraction_enabled": True,
    "content_fetch_timeout": 5.0,
    "content_min_chars": 400,
    "content_max_chars": 100_000,
    "content_max_html_bytes": 2_000_000,
    "content_per_host_delay": 0.0,
    "content_respect_robots": True,
    "content_backfill_limit": 10,
    "content_max_attempts": 3,
    "content_user_agent": "AIPulse-test",
}


def _fetched(html="<html><body><p>text</p></body></html>", **overrides):
    row = {
        "ok": True,
        "html": html,
        "status_code": 200,
        "content_type": "text/html; charset=utf-8",
        "final_url": "https://example.com/post",
        "error": "",
        "skipped": False,
        "elapsed": 0.01,
    }
    row.update(overrides)
    return row


# ---------------------------------------------------------------------------
# extract_text
# ---------------------------------------------------------------------------

def test_extract_text_prefers_trafilatura(monkeypatch):
    monkeypatch.setattr(cx, "_trafilatura_extract", lambda html, url: "A" * 500)
    monkeypatch.setattr(cx, "_readability_extract", lambda html, url: "B" * 500)
    text, extractor = cx.extract_text("<html/>", "https://example.com", min_chars=100)
    assert extractor == "trafilatura"
    assert text.startswith("A")


def test_extract_text_falls_back_to_readability(monkeypatch):
    monkeypatch.setattr(cx, "_trafilatura_extract", lambda html, url: "short")
    monkeypatch.setattr(cx, "_readability_extract", lambda html, url: "B" * 500)
    text, extractor = cx.extract_text("<html/>", "https://example.com", min_chars=100)
    assert extractor == "readability"
    assert text.startswith("B")


def test_extract_text_returns_none_when_both_short(monkeypatch):
    monkeypatch.setattr(cx, "_trafilatura_extract", lambda html, url: "short")
    monkeypatch.setattr(cx, "_readability_extract", lambda html, url: "also short")
    text, extractor = cx.extract_text("<html/>", "https://example.com", min_chars=100)
    assert (text, extractor) == ("", "none")


# ---------------------------------------------------------------------------
# extract_article status semantics
# ---------------------------------------------------------------------------

def _no_robots(monkeypatch):
    monkeypatch.setattr(cx, "_robots_allowed", lambda url, ua, timeout: True)
    monkeypatch.setattr(cx, "_settings", lambda: dict(SETTINGS))


def test_extract_article_full(monkeypatch):
    _no_robots(monkeypatch)
    monkeypatch.setattr(cx, "fetch_html", lambda *a, **k: _fetched())
    monkeypatch.setattr(cx, "extract_text", lambda html, url, min_chars: ("C" * 800, "trafilatura"))
    result = cx.extract_article("https://example.com/post", "summary")
    assert result["status"] == cx.STATUS_FULL
    assert result["extractor"] == "trafilatura"
    assert len(result["content_text"]) == 800


def test_extract_article_caps_content(monkeypatch):
    _no_robots(monkeypatch)
    monkeypatch.setattr(cx, "_settings", lambda: dict(SETTINGS, content_max_chars=120))
    monkeypatch.setattr(cx, "fetch_html", lambda *a, **k: _fetched())
    monkeypatch.setattr(cx, "extract_text", lambda html, url, min_chars: ("C" * 800, "trafilatura"))
    result = cx.extract_article("https://example.com/post", "summary")
    assert result["status"] == cx.STATUS_FULL
    assert len(result["content_text"]) == 120


def test_extract_article_summary_only_when_extraction_empty(monkeypatch):
    _no_robots(monkeypatch)
    monkeypatch.setattr(cx, "fetch_html", lambda *a, **k: _fetched())
    monkeypatch.setattr(cx, "extract_text", lambda html, url, min_chars: ("", "none"))
    result = cx.extract_article("https://example.com/post", "the RSS summary")
    assert result["status"] == cx.STATUS_SUMMARY_ONLY
    assert result["content_error"] == "extraction_empty"


def test_extract_article_failed_without_summary(monkeypatch):
    _no_robots(monkeypatch)
    monkeypatch.setattr(cx, "fetch_html", lambda *a, **k: _fetched())
    monkeypatch.setattr(cx, "extract_text", lambda html, url, min_chars: ("", "none"))
    result = cx.extract_article("https://example.com/post", "")
    assert result["status"] == cx.STATUS_FAILED


def test_extract_article_failed_on_http_error(monkeypatch):
    _no_robots(monkeypatch)
    monkeypatch.setattr(
        cx, "fetch_html",
        lambda *a, **k: _fetched(ok=False, status_code=503, error="http_503", skipped=False),
    )
    result = cx.extract_article("https://example.com/post", "summary")
    assert result["status"] == cx.STATUS_FAILED
    assert result["http_status"] == 503


def test_extract_article_skips_non_html(monkeypatch):
    _no_robots(monkeypatch)
    monkeypatch.setattr(
        cx, "fetch_html",
        lambda *a, **k: _fetched(
            ok=False, content_type="application/pdf",
            error="non_html: application/pdf", skipped=True,
        ),
    )
    result = cx.extract_article("https://example.com/paper.pdf", "")
    assert result["status"] == cx.STATUS_SKIPPED
    assert "non_html" in result["content_error"]


def test_extract_article_respects_robots(monkeypatch):
    monkeypatch.setattr(cx, "_settings", lambda: dict(SETTINGS))
    monkeypatch.setattr(cx, "_robots_allowed", lambda url, ua, timeout: False)
    result = cx.extract_article("https://example.com/post", "summary")
    assert result["status"] == cx.STATUS_SKIPPED
    assert result["content_error"] == "robots_disallowed"


def test_extract_article_skips_invalid_url(monkeypatch):
    monkeypatch.setattr(cx, "_settings", lambda: dict(SETTINGS))
    result = cx.extract_article("", "summary")
    assert result["status"] == cx.STATUS_SKIPPED
    assert result["content_error"] == "invalid_or_missing_url"


def test_extract_article_disabled(monkeypatch):
    monkeypatch.setattr(
        cx, "_settings", lambda: dict(SETTINGS, content_extraction_enabled=False)
    )
    result = cx.extract_article("https://example.com/post", "summary")
    assert result["status"] == cx.STATUS_SKIPPED
    assert result["content_error"] == "extraction_disabled"


# ---------------------------------------------------------------------------
# Backfill orchestration
# ---------------------------------------------------------------------------

class _FakeManager:
    def __init__(self, pages):
        self.pages = list(pages)
        self.updates = []

    def is_available(self):
        return True

    def get_articles_for_content_backfill(self, **kwargs):
        return self.pages.pop(0) if self.pages else []

    def update_article_content(self, **kwargs):
        self.updates.append(kwargs)
        return True


def test_backfill_updates_manager_and_is_resumable(monkeypatch):
    page = [
        {"article_id": "a1", "link": "https://a/1", "summary": "s1", "content_attempts": 0},
        {"article_id": "a2", "link": "https://a/2", "summary": "s2", "content_attempts": 0},
    ]
    manager = _FakeManager([page])
    monkeypatch.setattr(cx, "_settings", lambda: dict(SETTINGS))
    monkeypatch.setattr(
        "core.supabase_client.get_supabase_manager", lambda: manager
    )
    monkeypatch.setattr(
        cx, "extract_article",
        lambda url, summary, settings=None: (
            cx._result(url, cx.STATUS_FULL, text="x" * 600, extractor="trafilatura")
            if url.endswith("1") else
            cx._result(url, cx.STATUS_SUMMARY_ONLY, error="extraction_empty")
        ),
    )

    result = cx.backfill_content(total_limit=2)
    assert result["processed"] == 2
    assert result["full"] == 1
    assert result["summary_only"] == 1
    assert [u["article_id"] for u in manager.updates] == ["a1", "a2"]
    assert manager.updates[0]["content_status"] == cx.STATUS_FULL
    assert manager.updates[0]["attempts"] == 1


def test_backfill_dry_run_never_writes(monkeypatch):
    page = [{"article_id": "a1", "link": "https://a/1", "summary": "s", "content_attempts": 0}]
    manager = _FakeManager([page])
    monkeypatch.setattr(cx, "_settings", lambda: dict(SETTINGS))
    monkeypatch.setattr("core.supabase_client.get_supabase_manager", lambda: manager)
    monkeypatch.setattr(
        cx, "extract_article",
        lambda url, summary, settings=None: cx._result(url, cx.STATUS_FULL, text="x" * 600),
    )

    result = cx.backfill_content(dry_run=True)
    assert result["processed"] == 1
    assert manager.updates == []


def test_backfill_unavailable_supabase_returns_zero(monkeypatch):
    monkeypatch.setattr(cx, "_settings", lambda: dict(SETTINGS))
    monkeypatch.setattr("core.supabase_client.get_supabase_manager", lambda: None)
    assert cx.backfill_content()["processed"] == 0