"""Tests for core/trend_synthesis.py — the Trend Analytics landscape briefing.

All gateway/context calls are mocked; no live LLM or Supabase access.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from core.trend_synthesis import (
    CACHE_KEY,
    build_landscape_prompt,
    generate_briefing,
    is_fresh,
    load_cached_briefing,
    save_cached_briefing,
    strip_citations,
)


# ---------------------------------------------------------------------------
# strip_citations
# ---------------------------------------------------------------------------

def test_strip_citations_removes_run_and_month_brackets():
    text = (
        "OpenAI shipped a new model [OpenAI & Frontier Models · Run 2026-11-03] "
        "and adoption grew [Robotics & Embodied AI · Month 2026-10]."
    )
    out = strip_citations(text)
    assert "[" not in out and "·" not in out
    assert "OpenAI shipped a new model and adoption grew." in out


def test_strip_citations_removes_linked_citations_and_demotes_other_links():
    text = (
        "See [OpenAI Blog · 2026-09-12](https://openai.com/post) for details; "
        "the [release notes](https://example.com/notes) explain more."
    )
    out = strip_citations(text)
    assert "https://" not in out
    assert "See for details; the release notes explain more." in out


def test_strip_citations_plain_text_untouched():
    text = "**What's happening.** Agents are consolidating."
    assert strip_citations(text) == text


# ---------------------------------------------------------------------------
# Prompt + freshness
# ---------------------------------------------------------------------------

def test_build_landscape_prompt_contains_persona_and_context():
    prompt = build_landscape_prompt("ARCHIVE-BODY")
    assert "ARCHIVE-BODY" in prompt
    assert "**What's happening.**" in prompt
    assert "**What's emerging.**" in prompt
    assert "**What to expect.**" in prompt
    assert "no citation brackets" in prompt


def test_is_fresh_requires_prose_and_matching_run():
    payload = {"response": "prose", "run_timestamp": "2026-11-29T06:00:00"}
    assert is_fresh(payload, "2026-11-29T06:00:00")
    assert not is_fresh(payload, "2026-11-30T06:00:00")  # newer run -> stale
    assert not is_fresh({"response": "  ", "run_timestamp": "x"}, "x")
    assert not is_fresh(None, "x")
    assert not is_fresh(payload, "")


# ---------------------------------------------------------------------------
# Cache helpers
# ---------------------------------------------------------------------------

def test_cache_roundtrip_uses_app_setting_key():
    supabase = MagicMock()
    supabase.get_app_setting.return_value = {"response": "cached"}
    assert load_cached_briefing(supabase) == {"response": "cached"}
    supabase.get_app_setting.assert_called_once_with(CACHE_KEY)

    payload = {"response": "new"}
    supabase.upsert_app_setting.return_value = True
    assert save_cached_briefing(supabase, payload)
    supabase.upsert_app_setting.assert_called_once_with(CACHE_KEY, payload)


def test_cache_read_never_raises():
    supabase = MagicMock()
    supabase.get_app_setting.side_effect = RuntimeError("offline")
    assert load_cached_briefing(supabase) is None


# ---------------------------------------------------------------------------
# generate_briefing
# ---------------------------------------------------------------------------

_WIKI = {
    "context": "WIKI-BODY",
    "run_count": 40,
    "date_count": 12,
    "date_range": "2026-11-01 → 2026-11-29",
    "article_count": 8,
    "tier3_block_count": 2,
    "tier3_months": ["2026-10"],
}


def _result(text="**What's happening.** Prose [Theme · Run 2026-11-03].",
            success=True, method="llm"):
    prov = SimpleNamespace(
        method=method, error=None if success else "boom",
        to_dict=lambda: {"provider": "qwen", "model": "qwen-max"},
    )
    return SimpleNamespace(
        is_success=lambda: success,
        result=text if success else None,
        provenance=prov,
    )


def _generate(result=None, wiki=None, gateway_exc=None):
    gw = MagicMock()
    if gateway_exc is not None:
        gw.execute = AsyncMock(side_effect=gateway_exc)
    else:
        gw.execute = AsyncMock(return_value=result or _result())
    with patch("core.trend_synthesis.build_wiki_context",
               return_value=wiki if wiki is not None else _WIKI), \
         patch("core.trend_synthesis.get_gateway", return_value=gw):
        return generate_briefing(MagicMock(), "2026-11-29T06:00:00")


def test_generate_success_payload_and_citation_strip():
    payload = _generate()
    assert "response" in payload and "notice" not in payload
    assert "[Theme · Run" not in payload["response"]
    assert payload["run_timestamp"] == "2026-11-29T06:00:00"
    assert payload["provenance"]["model"] == "qwen-max"
    assert payload["grounding"]["run_count"] == 40
    assert payload["grounding"]["tier3_months"] == ["2026-10"]
    assert payload["generated_at"]


def test_generate_gateway_failure_returns_notice_not_prose():
    payload = _generate(result=_result(success=False))
    assert "response" not in payload and "notice" in payload


def test_generate_gateway_exception_returns_notice():
    payload = _generate(gateway_exc=RuntimeError("no loop"))
    assert "response" not in payload and "notice" in payload


def test_generate_empty_context_short_circuits():
    payload = _generate(wiki={**_WIKI, "context": "  "})
    assert "response" not in payload and "notice" in payload


def test_generate_deterministic_fallback_refused():
    payload = _generate(result=_result(method="deterministic"))
    assert "response" not in payload and "notice" in payload
