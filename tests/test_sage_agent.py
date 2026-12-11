"""Tests for the Sage agent module — relevance scoring, first-appearance
annotation, context building, and gateway-routed chat."""

import json

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from core.ai_gateway.contracts import AITaskResult, Provenance, TaskType
from core.sage_agent import (
    _tokenise,
    score_summary_relevance,
    annotate_first_appearances,
    build_wiki_context,
    chat_with_sage,
    condense_question,
    fold_conversation,
    is_notice_response,
    parse_reply_citations,
    suggest_followups,
    SAGE_SYSTEM_PROMPT,
    SAGE_INTRO,
)


def _gateway_result(
    status: str = "success",
    payload=None,
    error: str = None,
    fallback_used: bool = False,
) -> AITaskResult:
    """Build an AITaskResult shaped like a sage_chat gateway response."""
    provenance = Provenance(
        task="sage_chat",
        method="llm" if status == "success" else "failed",
        provider="qwen",
        model="qwen3.8-flash",
        latency_ms=1234,
        fallback_used=fallback_used,
        error=error,
    )
    if status == "success":
        return AITaskResult.success(payload, provenance)
    return AITaskResult.failure(error or "boom", provenance)


def _mock_gateway(result: AITaskResult) -> MagicMock:
    """A gateway stand-in whose execute() is an async mock returning ``result``."""
    gateway = MagicMock()
    gateway.execute = AsyncMock(return_value=result)
    return gateway


# ---------------------------------------------------------------------------
# Tokeniser
# ---------------------------------------------------------------------------

class TestTokenise:
    def test_basic_tokenisation(self):
        tokens = _tokenise("What are the biggest trends in agentic AI?")
        assert "biggest" in tokens
        assert "trends" in tokens
        assert "agentic" in tokens

    def test_stopwords_removed(self):
        tokens = _tokenise("the is a an for with")
        assert tokens == []

    def test_short_words_removed(self):
        tokens = _tokenise("AI is ok but MCP is key")
        # 'ok' has len 2, 'is' is stopword, 'ai' has len 2
        assert "mcp" in tokens
        assert "key" in tokens

    def test_empty_string(self):
        assert _tokenise("") == []


# ---------------------------------------------------------------------------
# Relevance scoring
# ---------------------------------------------------------------------------

class TestScoreSummaryRelevance:
    def test_high_overlap(self):
        block = {
            "what_is_happening": "Agentic systems are being adopted widely.",
            "why_it_matters": "Agents automate complex workflows.",
            "what_to_watch": "Watch for agentic framework consolidation.",
            "theme_name": "Agentic Systems",
        }
        kws = _tokenise("What are the latest agentic system trends?")
        score = score_summary_relevance(block, kws)
        assert score > 0

    def test_zero_overlap(self):
        block = {
            "what_is_happening": "Quantum computing advances.",
            "why_it_matters": "Qubits are more stable.",
            "what_to_watch": "Error correction.",
            "theme_name": "Quantum",
        }
        kws = _tokenise("agentic system trends")
        score = score_summary_relevance(block, kws)
        assert score == 0.0

    def test_empty_keywords(self):
        block = {"what_is_happening": "anything", "why_it_matters": "", "what_to_watch": "", "theme_name": ""}
        assert score_summary_relevance(block, []) == 0.0


# ---------------------------------------------------------------------------
# First-appearance annotation
# ---------------------------------------------------------------------------

class TestAnnotateFirstAppearances:
    def test_flags_first_and_subsequent(self):
        summaries = [
            {"theme_name": "AI Models", "run_timestamp": "2025-07-01"},
            {"theme_name": "AI Models", "run_timestamp": "2025-07-08"},
            {"theme_name": "Agentic Systems", "run_timestamp": "2025-07-08"},
            {"theme_name": "AI Models", "run_timestamp": "2025-07-15"},
        ]
        result = annotate_first_appearances(summaries)
        assert result[0]["_first_appearance"] is True   # AI Models first
        assert result[1]["_first_appearance"] is False   # AI Models second
        assert result[2]["_first_appearance"] is True    # Agentic first
        assert result[3]["_first_appearance"] is False   # AI Models third

    def test_empty_list(self):
        assert annotate_first_appearances([]) == []

    def test_single_entry(self):
        result = annotate_first_appearances([{"theme_name": "X", "run_timestamp": "2025-01-01"}])
        assert result[0]["_first_appearance"] is True


# ---------------------------------------------------------------------------
# Context builder
# ---------------------------------------------------------------------------

class TestBuildWikiContext:
    def test_local_fallback_produces_context(self):
        """When Supabase is unavailable, local history is used."""
        mock_supabase = MagicMock()
        mock_supabase.is_available.return_value = False

        history = {
            "2025-07-01 10:00:00": {
                "date": "2025-07-01",
                "summaries": {
                    "AI Models": {
                        "what_is_happening": "GPT-5 announced.",
                        "why_it_matters": "Major capability jump.",
                        "what_to_watch": "Benchmark results.",
                    }
                },
                "counts": {"AI Models": 5},
            }
        }

        result = build_wiki_context(
            supabase=mock_supabase,
            question="What happened with AI models?",
            history=history,
        )
        context = result["context"]

        assert "GPT-5 announced" in context
        assert "WIKI CONTEXT" in context
        assert "Run 2025-07-01" in context

    def test_empty_history_returns_no_data_message(self):
        mock_supabase = MagicMock()
        mock_supabase.is_available.return_value = False

        result = build_wiki_context(
            supabase=mock_supabase,
            question="anything",
            history={},
        )
        assert "No wiki data" in result["context"]
        assert result["run_count"] == 0
        assert result["date_count"] == 0

    def test_max_chars_respected(self):
        mock_supabase = MagicMock()
        mock_supabase.is_available.return_value = False

        # Create a history with many long summaries
        history = {}
        for i in range(50):
            ts = f"2025-07-{i+1:02d} 10:00:00"
            history[ts] = {
                "date": f"2025-07-{i+1:02d}",
                "summaries": {
                    "AI Models": {
                        "what_is_happening": "X " * 200,
                        "why_it_matters": "Y " * 200,
                        "what_to_watch": "Z " * 200,
                    }
                },
                "counts": {"AI Models": 10},
            }

        result = build_wiki_context(
            supabase=mock_supabase,
            question="anything",
            history=history,
            max_chars=2000,
        )
        # Allow slack for the metadata wrapper lines.
        assert len(result["context"]) <= 3000

    def test_supabase_path(self):
        """When Supabase returns data, it is used."""
        mock_supabase = MagicMock()
        mock_supabase.is_available.return_value = True
        mock_supabase.get_summaries_across_runs.return_value = [
            {
                "run_id": "abc",
                "run_timestamp": "2025-07-01 10:00:00",
                "run_date": "2025-07-01",
                "theme_name": "Agentic Systems",
                "what_is_happening": "Agent frameworks emerging.",
                "why_it_matters": "Automation potential.",
                "what_to_watch": "LangGraph vs CrewAI.",
                "article_count": 8,
            }
        ]

        result = build_wiki_context(
            supabase=mock_supabase,
            question="agentic systems trends",
        )

        assert "Agent frameworks emerging" in result["context"]
        assert "Agentic Systems" in result["context"]
        assert result["run_count"] == 1
        assert result["date_count"] == 1

    def test_return_dict_shape(self):
        """build_wiki_context returns a dict with all 6 expected keys."""
        mock_supabase = MagicMock()
        mock_supabase.is_available.return_value = True
        mock_supabase.get_summaries_across_runs.return_value = [
            {
                "run_id": "x",
                "run_timestamp": "2025-07-01 10:00:00",
                "run_date": "2025-07-01",
                "theme_name": "AI Models",
                "what_is_happening": "Something happened.",
                "why_it_matters": "It matters.",
                "what_to_watch": "Watch this.",
                "article_count": 3,
            }
        ]
        # history={} pins the local article fallback off so the real
        # history.json on this machine cannot leak into the test.
        result = build_wiki_context(supabase=mock_supabase, question="anything", history={})

        assert isinstance(result, dict)
        assert set(result.keys()) == {
            "context", "run_count", "date_count", "date_range", "article_count",
            "articles", "tier3_block_count", "tier3_months",
        }
        assert isinstance(result["context"], str)
        assert isinstance(result["run_count"], int)
        assert isinstance(result["date_count"], int)
        assert isinstance(result["date_range"], str)
        assert isinstance(result["article_count"], int)
        assert isinstance(result["articles"], list)
        assert isinstance(result["tier3_block_count"], int)
        assert isinstance(result["tier3_months"], list)

    def test_all_dates_in_window_are_represented(self):
        """With many dates and large blocks, every date must still appear in
        the context — older dates via condensed blocks, not dropped entirely."""
        mock_supabase = MagicMock()
        mock_supabase.is_available.return_value = True

        summaries = []
        for i in range(30):
            date = f"2025-07-{i+1:02d}"
            summaries.append({
                "run_id": f"r{i}",
                "run_timestamp": f"{date} 10:00:00",
                "run_date": date,
                "theme_name": "AI Models",
                "what_is_happening": ("A very long sentence. " * 20),
                "why_it_matters": ("Significance. " * 20),
                "what_to_watch": ("Watchlist item. " * 20),
                "article_count": 10,
            })
        mock_supabase.get_summaries_across_runs.return_value = summaries

        result = build_wiki_context(
            supabase=mock_supabase,
            question="AI models",
            max_chars=40_000,
        )

        # Every date from the 30-day window must be mentioned in the context.
        context = result["context"]
        for i in range(30):
            date = f"2025-07-{i+1:02d}"
            assert date in context, f"Date {date} missing from context"
        assert result["date_count"] == 30
        assert result["run_count"] == 30

    def test_recent_runs_get_full_blocks_older_get_condensed(self):
        """Recent-tier dates (last 2) use full 3-field blocks; older-tier
        dates use condensed (only what_is_happening, truncated)."""
        mock_supabase = MagicMock()
        mock_supabase.is_available.return_value = True

        summaries = []
        for i in range(10):
            date = f"2025-08-{i+1:02d}"
            summaries.append({
                "run_id": f"r{i}",
                "run_timestamp": f"{date} 10:00:00",
                "run_date": date,
                "theme_name": "AI Models",
                "what_is_happening": ("Event " + date + ". ") * 5,
                "why_it_matters": ("Significance " + date + ". ") * 5,
                "what_to_watch": ("Watch " + date + ". ") * 5,
                "article_count": 10,
            })
        mock_supabase.get_summaries_across_runs.return_value = summaries

        result = build_wiki_context(
            supabase=mock_supabase,
            question="AI models",
            max_chars=40_000,
        )
        context = result["context"]

        # Full blocks have "Significance:" label; condensed blocks do not.
        # RECENT_DETAIL_COUNT=2 → exactly 2 Significance lines.
        assert context.count("Significance:") == 2
        # Condensed blocks carry the ", condensed)" tag → 8 for older dates.
        assert context.count(", condensed)") == 8

    def test_condense_text_truncates_at_sentence_boundary(self):
        from core.sage_agent import _condense_text

        long_text = "First sentence. " * 100  # very long
        condensed = _condense_text(long_text, limit=100)
        assert len(condensed) <= 101  # up to 100 chars + ellipsis
        assert condensed.endswith("…")
        # Must not break mid-word at the truncation point.
        assert "…" in condensed

    def test_condense_text_short_text_unchanged(self):
        from core.sage_agent import _condense_text

        short = "Hello world."
        assert _condense_text(short, limit=100) == short


# ---------------------------------------------------------------------------
# Tier-1 article evidence (Phase 2.1)
# ---------------------------------------------------------------------------

def _article_row(
    title="Article title",
    summary="Some article summary.",
    theme="Frontier Models & Benchmarks",
    source="OpenAI Blog",
    published="2025-07-01T10:00:00",
    link="https://example.com/a",
):
    """A row shaped like Supabase articles / history themed_articles entries."""
    return {
        "run_id": "r1",
        "theme_name": theme,
        "title": title,
        "summary": summary,
        "source_name": source,
        "link": link,
        "published_at": published,
    }


def _summary_row(date="2025-07-01", theme="AI Models"):
    return {
        "run_id": "r1",
        "run_timestamp": f"{date} 10:00:00",
        "run_date": date,
        "theme_name": theme,
        "what_is_happening": "Models keep improving.",
        "why_it_matters": "Capability jumps matter.",
        "what_to_watch": "Benchmarks.",
        "article_count": 4,
    }


def _mock_supabase(articles=None, summaries=None):
    """Supabase stand-in returning explicit lists (or None when unset)."""
    mock = MagicMock()
    mock.is_available.return_value = True
    mock.get_summaries_across_runs.return_value = summaries
    mock.get_articles_for_context.return_value = articles
    return mock


class TestArticleContext:
    def test_article_section_rendered_after_wiki(self):
        articles = [_article_row(
            title="Claude 4.5 Opus released",
            summary="Anthropic ships Claude 4.5 Opus with major gains.",
        )]
        supabase = _mock_supabase(articles=articles, summaries=[_summary_row()])

        result = build_wiki_context(
            supabase=supabase, question="What happened with Claude releases?"
        )

        context = result["context"]
        assert "WIKI CONTEXT" in context
        assert "=== ARTICLE EVIDENCE" in context
        assert "Claude 4.5 Opus released" in context
        assert "[Frontier Models & Benchmarks · OpenAI Blog · 2025-07-01]" in context
        assert "Anthropic ships Claude" in context
        # Wiki narrative first, Tier-1 evidence after.
        assert context.index("=== END WIKI CONTEXT ===") < context.index("=== ARTICLE EVIDENCE")
        assert result["article_count"] == 1

    def test_question_flows_to_supabase_as_fts_query(self):
        # Phase 2.3: the raw question (not the tokenised keywords) reaches
        # Supabase so match_articles can fold it with websearch_to_tsquery.
        articles = [_article_row(title="Claude 4.5 Opus released")]
        supabase = _mock_supabase(articles=articles, summaries=[_summary_row()])

        build_wiki_context(
            supabase=supabase, question="What happened with Claude releases?"
        )

        kwargs = supabase.get_articles_for_context.call_args.kwargs
        assert kwargs["query"] == "What happened with Claude releases?"

    def test_keyword_match_ranks_above_non_match(self):
        articles = [
            _article_row(title="Unrelated storage story", summary="Disks got cheaper."),
            _article_row(title="Claude 4.5 Opus released", summary="Anthropic ships Claude."),
        ]
        supabase = _mock_supabase(articles=articles, summaries=[_summary_row()])

        result = build_wiki_context(
            supabase=supabase, question="What happened with Claude releases?"
        )

        context = result["context"]
        assert context.index("Claude 4.5 Opus released") < context.index("Unrelated storage story")

    def test_top_k_cap(self):
        articles = [
            _article_row(title=f"Article {i}", summary=f"Summary {i} claude release.", published=f"2025-07-{i+1:02d}T09:00:00")
            for i in range(30)
        ]
        supabase = _mock_supabase(articles=articles, summaries=[_summary_row()])

        result = build_wiki_context(supabase=supabase, question="claude release")

        from core.sage_agent import ARTICLE_TOP_K
        assert result["article_count"] == ARTICLE_TOP_K

    def test_no_keyword_match_falls_back_to_newest(self):
        # Question tokens match nothing → selection degrades to newest-first.
        articles = [
            _article_row(title=f"Story {i}", summary="filler text.", published=f"2025-07-{i+1:02d}T09:00:00")
            for i in range(5)
        ]
        supabase = _mock_supabase(articles=articles, summaries=[_summary_row()])

        result = build_wiki_context(supabase=supabase, question="zzz qqq")

        context = result["context"]
        assert result["article_count"] == 5
        # Within the article section, newest (2025-07-05) renders before the
        # oldest (2025-07-01).  (Compare inside the section: the wiki part
        # above also mentions dates.)
        section = context.split("=== ARTICLE EVIDENCE", 1)[1]
        assert section.index("2025-07-05") < section.index("2025-07-01")

    def test_article_budget_is_capped(self):
        from core.sage_agent import _render_article_section, ARTICLE_BUDGET_SHARE

        articles = [
            _article_row(title=f"Article {i}", summary="word " * 500, published=f"2025-07-{i+1:02d}T09:00:00")
            for i in range(20)
        ]
        section, rendered = _render_article_section(articles, int(10_000 * ARTICLE_BUDGET_SHARE))

        assert len(section) <= int(10_000 * ARTICLE_BUDGET_SHARE)
        assert len(rendered) < 20  # budget stopped the render before all 20

    def test_total_budget_respected_with_articles(self):
        articles = [
            _article_row(title=f"Article {i}", summary="word " * 300, published=f"2025-07-{i+1:02d}T09:00:00")
            for i in range(20)
        ]
        summaries = [_summary_row(date=f"2025-06-{i+1:02d}") for i in range(20)]
        supabase = _mock_supabase(articles=articles, summaries=summaries)

        result = build_wiki_context(supabase=supabase, question="claude", max_chars=2000)
        # Allow the same metadata slack as test_max_chars_respected.
        assert len(result["context"]) <= 3000

    def test_non_list_supabase_return_is_ignored(self):
        # A bare MagicMock (default return) must never crash the builder or
        # leak an article section — this is what keeps every pre-2.1 test
        # green once real keys/rows exist.
        mock = MagicMock()
        mock.is_available.return_value = True
        mock.get_summaries_across_runs.return_value = [_summary_row()]
        mock.get_articles_for_context.return_value = MagicMock()  # not a list

        # history={} also pins the local article fallback off, so the real
        # history.json on this machine cannot leak in.
        result = build_wiki_context(supabase=mock, question="anything", history={})

        assert "ARTICLE EVIDENCE" not in result["context"]
        assert result["article_count"] == 0

    def test_local_fallback_uses_themed_articles(self):
        mock_supabase = MagicMock()
        mock_supabase.is_available.return_value = False

        history = {
            "2025-07-01 10:00:00": {
                "date": "2025-07-01",
                "summaries": {
                    "AI Models": {
                        "what_is_happening": "GPT-5 announced.",
                        "why_it_matters": "Major capability jump.",
                        "what_to_watch": "Benchmark results.",
                    }
                },
                "counts": {"AI Models": 5},
                "themed_articles": {
                    "AI Models": [
                        {
                            "title": "GPT-5 launch coverage",
                            "summary": "OpenAI launched GPT-5 today.",
                            "source_name": "OpenAI Blog",
                            "link": "https://example.com/gpt5",
                            # No published date → falls back to the run date.
                        }
                    ]
                },
            }
        }

        result = build_wiki_context(
            supabase=mock_supabase, question="What happened with GPT-5?", history=history
        )

        context = result["context"]
        assert "=== ARTICLE EVIDENCE" in context
        assert "GPT-5 launch coverage" in context
        assert "[AI Models · OpenAI Blog · 2025-07-01]" in context
        assert result["article_count"] == 1

    def test_summaries_empty_articles_present(self):
        # history={} pins the local fallback off so the real history.json on
        # this machine can never leak into the test.
        supabase = _mock_supabase(articles=[_article_row()], summaries=None)

        result = build_wiki_context(
            supabase=supabase, question="claude release", history={}
        )

        context = result["context"]
        assert "ARTICLE EVIDENCE" in context
        assert "WIKI CONTEXT" not in context
        assert result["run_count"] == 0
        assert result["article_count"] == 1

    def test_local_fallback_respects_date_window(self):
        mock_supabase = MagicMock()
        mock_supabase.is_available.return_value = False

        history = {
            "2025-06-01 10:00:00": {
                "date": "2025-06-01",
                "summaries": {},
                "counts": {},
                "themed_articles": {"AI Models": [_article_row(title="Old June article", published="")],
                },
            },
            "2025-07-01 10:00:00": {
                "date": "2025-07-01",
                "summaries": {},
                "counts": {},
                "themed_articles": {"AI Models": [_article_row(title="July article", published="")]},
            },
        }

        result = build_wiki_context(
            supabase=mock_supabase,
            question="anything",
            history=history,
            date_from="2025-06-15",
            date_to="2025-07-15",
        )

        assert "July article" in result["context"]
        assert "Old June article" not in result["context"]


# ---------------------------------------------------------------------------
# Article citations (Phase 2.2)
# ---------------------------------------------------------------------------

class TestArticleCitations:
    """Links flow into the prompt briefs and back out to the UI evidence list."""

    def test_link_rendered_in_context_brief(self):
        articles = [_article_row(link="https://example.com/opus")]
        supabase = _mock_supabase(articles=articles, summaries=[_summary_row()])

        result = build_wiki_context(
            supabase=supabase, question="claude release", history={}
        )

        assert "Link: https://example.com/opus" in result["context"]

    def test_no_link_no_link_line(self):
        articles = [_article_row(link=None)]
        supabase = _mock_supabase(articles=articles, summaries=[_summary_row()])

        result = build_wiki_context(
            supabase=supabase, question="claude release", history={}
        )

        assert "Link:" not in result["context"]
        assert result["articles"][0]["link"] is None

    def test_unsafe_link_is_dropped(self):
        # Scraped link data is untrusted — non-http(s) schemes must never
        # reach the prompt or the UI hyperlink.
        articles = [_article_row(link="javascript:alert(1)")]
        supabase = _mock_supabase(articles=articles, summaries=[_summary_row()])

        result = build_wiki_context(
            supabase=supabase, question="claude release", history={}
        )

        assert "javascript" not in result["context"]
        assert result["articles"][0]["link"] is None

    def test_articles_list_flows_to_ui(self):
        articles = [
            _article_row(
                title="Claude 4.5 Opus released",
                summary="Anthropic ships Claude 4.5 Opus with major gains.",
                link="https://example.com/opus",
            )
        ]
        supabase = _mock_supabase(articles=articles, summaries=[_summary_row()])

        result = build_wiki_context(
            supabase=supabase, question="What happened with Claude releases?", history={}
        )

        arts = result["articles"]
        assert len(arts) == 1
        assert arts[0]["title"] == "Claude 4.5 Opus released"
        assert arts[0]["source_name"] == "OpenAI Blog"
        assert arts[0]["_date"] == "2025-07-01"
        assert arts[0]["link"] == "https://example.com/opus"
        assert arts[0]["snippet"] == "Anthropic ships Claude 4.5 Opus with major gains."
        assert result["article_count"] == len(arts)

    def test_articles_list_only_contains_rendered_briefs(self):
        # Budget cutoff must stop the UI list too — the popover may only
        # claim evidence that actually reached the prompt.
        from core.sage_agent import _render_article_section, ARTICLE_BUDGET_SHARE

        articles = [
            _article_row(title=f"Article {i}", summary="word " * 500, published=f"2025-07-{i+1:02d}T09:00:00")
            for i in range(20)
        ]
        section, rendered = _render_article_section(articles, int(10_000 * ARTICLE_BUDGET_SHARE))

        for a in rendered:
            assert a["title"] in section
        assert len(rendered) < 20

    def test_articles_empty_when_no_evidence(self):
        supabase = _mock_supabase(articles=None, summaries=[_summary_row()])

        result = build_wiki_context(
            supabase=supabase, question="claude release", history={}
        )

        assert result["articles"] == []
        assert result["article_count"] == 0

    def test_local_fallback_link_flows_through(self):
        mock_supabase = MagicMock()
        mock_supabase.is_available.return_value = False

        history = {
            "2025-07-01 10:00:00": {
                "date": "2025-07-01",
                "summaries": {},
                "counts": {},
                "themed_articles": {
                    "AI Models": [
                        {
                            "title": "GPT-5 launch coverage",
                            "summary": "OpenAI launched GPT-5 today.",
                            "source_name": "OpenAI Blog",
                            "link": "https://example.com/gpt5",
                        }
                    ]
                },
            }
        }

        result = build_wiki_context(
            supabase=mock_supabase, question="What happened with GPT-5?", history=history
        )

        assert "Link: https://example.com/gpt5" in result["context"]
        assert result["articles"][0]["link"] == "https://example.com/gpt5"

    def test_system_prompt_instructs_hyperlink_citations(self):
        # The persona must tell Sage to attach context-provided links as
        # Markdown hyperlinks — and never invent URLs.
        assert "Markdown hyperlink" in SAGE_SYSTEM_PROMPT
        assert "never invent URLs" in SAGE_SYSTEM_PROMPT

    def test_system_prompt_leads_with_direct_answer(self):
        # Phase 2.3: replies open by answering the question head-on, not
        # with a chronological walk; the timeline lives in the Evidence step.
        assert "Direct Answer" in SAGE_SYSTEM_PROMPT
        assert SAGE_SYSTEM_PROMPT.index("Direct Answer") < SAGE_SYSTEM_PROMPT.index("Evidence")
        # Trend questions still get their chronological arc (first observed
        # → forward in time) in the evidence step.
        assert "chronologically" in SAGE_SYSTEM_PROMPT

    def test_system_prompt_partial_evidence_states_scope(self):
        # Groundedness with usefulness: partial evidence yields a partial
        # answer plus its scope (dates/themes covered), not a bare refusal.
        assert "partial answer" in SAGE_SYSTEM_PROMPT
        assert "scope" in SAGE_SYSTEM_PROMPT
        # And insufficiency must still be stated explicitly.
        assert "never fabricate" in SAGE_SYSTEM_PROMPT

    def test_system_prompt_surfaces_conflicting_evidence(self):
        # Runs that disagree must be shown with dates, never smoothed away.
        assert "disagree" in SAGE_SYSTEM_PROMPT
        assert "never smooth it away" in SAGE_SYSTEM_PROMPT

    def test_system_prompt_routes_article_evidence_vs_wiki(self):
        # The pre-filtered ARTICLE EVIDENCE section is for specific claims;
        # WIKI CONTEXT is for the multi-run arc.
        assert "pre-filtered" in SAGE_SYSTEM_PROMPT
        assert "multi-run arc" in SAGE_SYSTEM_PROMPT


# ---------------------------------------------------------------------------
# Gateway-routed chat
# ---------------------------------------------------------------------------

class TestChatWithSage:
    def test_success_returns_response_and_provenance(self):
        messages = [{"role": "user", "content": "What's happening?"}]
        context = "=== WIKI CONTEXT ===\nSome data.\n=== END WIKI CONTEXT ==="

        gateway = _mock_gateway(_gateway_result(payload="Sage says hello."))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            result = chat_with_sage(messages, context)

        assert result["response"] == "Sage says hello."
        assert result["provenance"]["model"] == "qwen3.8-flash"
        assert result["provenance"]["task"] == "sage_chat"

    def test_request_routed_as_sage_chat_without_deterministic_fallback(self):
        messages = [{"role": "user", "content": "What's happening?"}]

        gateway = _mock_gateway(_gateway_result(payload="ok"))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            chat_with_sage(messages, "context")

        request = gateway.execute.call_args.args[0]
        assert request.task is TaskType.SAGE_CHAT
        assert request.allow_deterministic_fallback is False
        assert request.temperature == 0.4
        assert request.max_tokens == 3000

    def test_prompt_contains_persona_context_and_conversation(self):
        messages = [{"role": "user", "content": "What's happening?"}]
        context = "=== WIKI CONTEXT ===\nSome data.\n=== END WIKI CONTEXT ==="

        gateway = _mock_gateway(_gateway_result(payload="ok"))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            chat_with_sage(messages, context)

        prompt = gateway.execute.call_args.args[0].input
        assert "You are Sage" in prompt
        assert "WIKI CONTEXT" in prompt
        assert "What's happening?" in prompt
        assert prompt.rstrip().endswith("Sage:")

    def test_multi_turn_prompt(self):
        messages = [
            {"role": "user", "content": "First question"},
            {"role": "assistant", "content": "First answer"},
            {"role": "user", "content": "Follow-up question"},
        ]

        gateway = _mock_gateway(_gateway_result(payload="Follow-up answer."))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            chat_with_sage(messages, "context")

        prompt = gateway.execute.call_args.args[0].input
        assert "First question" in prompt
        assert "First answer" in prompt
        assert "Follow-up question" in prompt

    def test_dict_wiki_context_form_is_unwrapped(self):
        messages = [{"role": "user", "content": "anything"}]
        wiki_ctx = {"context": "WIKI CONTEXT BODY", "run_count": 1,
                    "date_count": 1, "date_range": "2025-07-01"}

        gateway = _mock_gateway(_gateway_result(payload="ok"))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            chat_with_sage(messages, wiki_ctx)

        prompt = gateway.execute.call_args.args[0].input
        assert "WIKI CONTEXT BODY" in prompt

    def test_gateway_failure_returns_error_message(self):
        messages = [{"role": "user", "content": "anything"}]

        gateway = _mock_gateway(_gateway_result(status="failed", error="all models down"))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            result = chat_with_sage(messages, "context")

        assert "trouble connecting" in result["response"]
        assert result["provenance"]["error"] == "all models down"

    def test_quota_error_returns_quota_notice(self):
        messages = [{"role": "user", "content": "anything"}]

        gateway = _mock_gateway(_gateway_result(status="failed", error="HTTP 429 quota exceeded"))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            result = chat_with_sage(messages, "context")

        assert "429" in result["response"]
        assert "trouble connecting" not in result["response"]

    def test_mixed_failure_reports_each_engine_not_quota_only(self):
        """A Gemini 429 after a Qwen timeout is not 'all engines quota-limited'."""
        messages = [{"role": "user", "content": "anything"}]
        prov = Provenance(
            task="sage_chat",
            method="failed",
            error="503 UNAVAILABLE",
            failure_reasons={
                "qwen3.8-flash": "retryable: timed out after 180.0s",
                "gemini-3.6-flash": "retryable: 429 quota exceeded",
            },
        )
        gateway = _mock_gateway(AITaskResult.failure("503 UNAVAILABLE", prov))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            result = chat_with_sage(messages, "context")

        response = result["response"]
        assert "All engines failed" in response
        assert "timed out" in response
        assert "429" in response
        assert "All engines are quota-limited" not in response

    def test_all_quota_failures_return_quota_notice(self):
        messages = [{"role": "user", "content": "anything"}]
        prov = Provenance(
            task="sage_chat",
            method="failed",
            error="429 quota",
            failure_reasons={
                "qwen3.8-flash": "retryable: 429 quota exceeded",
                "gemini-3.6-flash": "retryable: 429 quota exceeded",
            },
        )
        gateway = _mock_gateway(AITaskResult.failure("429 quota", prov))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            result = chat_with_sage(messages, "context")

        assert "All engines are quota-limited" in result["response"]

    def test_gateway_exception_returns_error_message(self):
        messages = [{"role": "user", "content": "anything"}]

        gateway = MagicMock()
        gateway.execute = AsyncMock(side_effect=RuntimeError("event loop exploded"))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            result = chat_with_sage(messages, "context")

        assert "trouble connecting" in result["response"]
        assert result["provenance"] is None

    def test_empty_success_response_treated_as_failure(self):
        messages = [{"role": "user", "content": "anything"}]

        gateway = _mock_gateway(_gateway_result(payload="   "))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            result = chat_with_sage(messages, "context")

        assert "trouble connecting" in result["response"]

    def test_success_after_fallback_reports_fallback(self):
        messages = [{"role": "user", "content": "anything"}]

        gateway = _mock_gateway(_gateway_result(payload="Recovered via fallback.", fallback_used=True))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            result = chat_with_sage(messages, "context")

        assert result["response"] == "Recovered via fallback."
        assert result["provenance"]["fallback_used"] is True


# ---------------------------------------------------------------------------
# Persona constants
# ---------------------------------------------------------------------------

class TestPersonaConstants:
    def test_system_prompt_exists(self):
        assert len(SAGE_SYSTEM_PROMPT) > 100
        assert "Sage" in SAGE_SYSTEM_PROMPT
        assert "chronologically" in SAGE_SYSTEM_PROMPT

    def test_intro_exists(self):
        assert len(SAGE_INTRO) > 20
        assert "Sage" in SAGE_INTRO

    def test_persona_mentions_month_rollup_blocks(self):
        assert "Month YYYY-MM" in SAGE_SYSTEM_PROMPT
        assert "macro rollup" in SAGE_SYSTEM_PROMPT


# ---------------------------------------------------------------------------
# Tier-3 monthly rollups (Phase 6.2)
# ---------------------------------------------------------------------------

def _t3_summary(date, theme="Theme A"):
    return {
        "run_id": f"r-{date}-{theme}",
        "run_timestamp": f"{date} 10:00:00",
        "run_date": date,
        "theme_name": theme,
        "what_is_happening": "Something happened.",
        "why_it_matters": "It matters.",
        "what_to_watch": "Watch.",
        "article_count": 3,
    }


def _t3_rollup(month, theme="Theme A", milestones=None):
    return {
        "year_month": month,
        "theme_name": theme,
        "macro_summary": f"Macro arc for {month}. " * 10,
        "key_milestones": milestones if milestones is not None else [
            {"date": f"{month}-03", "milestone": f"Milestone in {month}",
             "source_link": "https://example.com/x"},
        ],
        "source_run_count": 20,
        "generation_source": "qwen:qwen3.8-flash",
        "updated_at": "2026-11-28T00:00:00+00:00",
    }


def _t3_supabase(summaries, rollups, first_seen=None):
    """spec=SupabaseManager passes the isinstance guard (real-client path)."""
    from core.supabase_client import SupabaseManager
    sb = MagicMock(spec=SupabaseManager)
    sb.is_available.return_value = True
    sb.get_summaries_across_runs.return_value = summaries
    sb.get_monthly_syntheses.return_value = rollups
    sb.get_articles_for_context.return_value = []
    sb.get_theme_first_seen.return_value = first_seen or {}
    return sb


def _t3_standard_summaries():
    # 6 dates across 3 months; recent-2 = Aug 10/20.
    return [
        _t3_summary("2025-06-10"), _t3_summary("2025-06-20"),
        _t3_summary("2025-07-10"), _t3_summary("2025-07-20"),
        _t3_summary("2025-08-10"), _t3_summary("2025-08-20"),
    ]


class TestTier3Context:
    @pytest.fixture(autouse=True)
    def _offline_hybrid(self):
        """spec=SupabaseManager passes the isinstance guard, so without this
        patch the real hybrid leg would embed the question over the network.
        Empty result -> FTS fallback (mocked []) -> local history={} -> no
        articles, fully offline."""
        with patch("core.retrieval.hybrid_search", return_value=[]):
            yield

    def test_kill_switch_restores_legacy_context(self):
        from config.settings import _SAGE_DEFAULTS
        summaries = _t3_standard_summaries()
        rollups = [_t3_rollup("2025-06"), _t3_rollup("2025-07")]
        sb = _t3_supabase(summaries, rollups)
        plain = MagicMock()
        plain.is_available.return_value = True
        plain.get_summaries_across_runs.return_value = summaries
        plain.get_articles_for_context.return_value = []
        plain.get_theme_first_seen.return_value = {}
        with patch("config.settings.get_sage_settings",
                   return_value={**_SAGE_DEFAULTS, "sage_tier3_enabled": False}):
            disabled = build_wiki_context(sb, "anything", history={})
        legacy = build_wiki_context(plain, "anything", history={})
        assert disabled["context"] == legacy["context"]
        sb.get_monthly_syntheses.assert_not_called()

    def test_plain_magicmock_never_fetches_rollups(self):
        plain = MagicMock()
        plain.is_available.return_value = True
        plain.get_summaries_across_runs.return_value = _t3_standard_summaries()
        plain.get_articles_for_context.return_value = []
        plain.get_theme_first_seen.return_value = {}
        result = build_wiki_context(plain, "anything", history={})
        plain.get_monthly_syntheses.assert_not_called()
        assert result["tier3_block_count"] == 0

    def test_completed_months_render_rollup_blocks(self):
        sb = _t3_supabase(_t3_standard_summaries(),
                          [_t3_rollup("2025-06"), _t3_rollup("2025-07")])
        result = build_wiki_context(sb, "anything", history={})
        ctx = result["context"]
        assert "(macro rollup," in ctx
        assert "Month 2025-06" in ctx and "Month 2025-07" in ctx
        # Replaced months lose their per-date blocks; recent-2 stay full.
        assert "Run 2025-06-10" not in ctx
        assert "Run 2025-07-10" not in ctx
        assert ctx.count("Significance:") == 2
        assert result["tier3_months"] == ["2025-06", "2025-07"]
        assert result["tier3_block_count"] == 2

    def test_current_month_stays_tier2(self):
        from datetime import datetime, timezone
        summaries = [
            _t3_summary("2025-07-10"), _t3_summary("2025-07-20"),
            _t3_summary("2025-08-10"), _t3_summary("2025-08-20"),
        ]
        sb = _t3_supabase(summaries, [_t3_rollup("2025-07"), _t3_rollup("2025-08")])
        dt = MagicMock()
        dt.now.return_value = datetime(2025, 8, 15, tzinfo=timezone.utc)
        with patch("core.sage_agent.datetime", dt):
            result = build_wiki_context(sb, "anything", history={})
        assert "Month 2025-07" in result["context"]
        assert "Month 2025-08" not in result["context"]

    def test_single_month_window_unchanged(self):
        summaries = [_t3_summary(f"2025-07-{d:02d}") for d in (5, 10, 15, 20)]
        sb = _t3_supabase(summaries, [_t3_rollup("2025-07")])
        result = build_wiki_context(sb, "anything", history={})
        assert "(macro rollup," not in result["context"]
        assert ", condensed)" in result["context"]
        assert result["tier3_block_count"] == 0

    def test_full_archive_truncated_window_still_activates(self):
        """6.2 gate regression: a Full Archive Tier-2 fetch truncated by
        `limit` to ONE recent month must not disable Tier-3 — extending
        that reach is the whole point. Eligibility comes from the rollup
        table, not the fetched window's month span."""
        summaries = [_t3_summary("2025-11-10"), _t3_summary("2025-11-20")]
        rollups = [_t3_rollup(m) for m in
                   ("2025-05", "2025-06", "2025-07", "2025-08", "2025-09", "2025-10")]
        sb = _t3_supabase(summaries, rollups)
        result = build_wiki_context(sb, "anything", history={})
        assert result["tier3_months"] == [
            "2025-05", "2025-06", "2025-07", "2025-08", "2025-09", "2025-10",
        ]
        # The recent month keeps its full Tier-2 detail.
        assert result["context"].count("Significance:") == 2

    def test_month_without_rollups_keeps_condensed(self):
        sb = _t3_supabase(_t3_standard_summaries(), [_t3_rollup("2025-06")])
        result = build_wiki_context(sb, "anything", history={})
        assert "Month 2025-06" in result["context"]
        assert "Run 2025-07-10" in result["context"]
        assert ", condensed)" in result["context"]

    def test_recent_dates_exclude_their_month(self):
        summaries = [
            _t3_summary("2025-06-10"), _t3_summary("2025-06-20"),
            _t3_summary("2025-07-10"), _t3_summary("2025-07-20"),
        ]
        sb = _t3_supabase(summaries, [_t3_rollup("2025-06"), _t3_rollup("2025-07")])
        result = build_wiki_context(sb, "anything", history={})
        # Recent-2 = July 10/20 -> July keeps full Tier-2 detail.
        assert "Month 2025-06" in result["context"]
        assert "Month 2025-07" not in result["context"]
        assert "Run 2025-07-10" in result["context"]

    def test_partial_coverage_month_stays_condensed(self):
        summaries = [
            _t3_summary("2025-06-20"), _t3_summary("2025-06-25"),
            _t3_summary("2025-07-05"), _t3_summary("2025-08-10"),
            _t3_summary("2025-08-20"),
        ]
        sb = _t3_supabase(summaries, [_t3_rollup("2025-06"), _t3_rollup("2025-07")])
        result = build_wiki_context(
            sb, "anything", date_from="2025-06-15", date_to="2025-08-31", history={},
        )
        # June is only partially inside the window -> not eligible.
        assert "Month 2025-06" not in result["context"]
        assert "Run 2025-06-20" in result["context"]
        assert "Month 2025-07" in result["context"]

    def test_question_bounds_scope_tier2_fetch(self):
        sb = _t3_supabase(_t3_standard_summaries(), [_t3_rollup("2025-06")])
        build_wiki_context(sb, "What happened in July 2025?", history={})
        kwargs = sb.get_summaries_across_runs.call_args.kwargs
        assert kwargs["date_from"] == "2025-07-01"
        assert kwargs["date_to"] == "2025-07-31"

    def test_theme_filter_applied_client_side(self):
        summaries = _t3_standard_summaries() + [
            _t3_summary(d, theme="Theme B") for d in ("2025-06-10", "2025-08-20")
        ]
        rollups = [_t3_rollup("2025-06", theme=t) for t in ("Theme A", "Theme B")]
        sb = _t3_supabase(summaries, rollups)
        result = build_wiki_context(sb, "anything", theme_filter="Theme A", history={})
        assert "[Theme A] · Month 2025-06" in result["context"]
        assert "[Theme B] · Month" not in result["context"]

    def test_source_filter_disables_tier3(self):
        sb = _t3_supabase(_t3_standard_summaries(), [_t3_rollup("2025-06")])
        result = build_wiki_context(sb, "anything", source_filter="Some Source", history={})
        sb.get_monthly_syntheses.assert_not_called()
        assert result["tier3_block_count"] == 0

    def test_milestone_query_drives_hybrid_only(self):
        sb = _t3_supabase(_t3_standard_summaries(),
                          [_t3_rollup("2025-06"), _t3_rollup("2025-07")])
        question = "How did things evolve?"
        with patch("core.retrieval.hybrid_search", return_value=[]) as hs, \
             patch("config.settings.get_retrieval_settings",
                   return_value={"hybrid_retrieval_enabled": True}):
            build_wiki_context(sb, question, history={})
        hybrid_query = hs.call_args.args[0]
        assert hybrid_query.startswith(question)
        assert "Related milestone evidence:" in hybrid_query
        # FTS fallback keeps the raw question.
        assert sb.get_articles_for_context.call_args.kwargs["query"] == question

    def test_milestone_query_strips_temporal_tokens(self):
        milestones = [{"date": "2025-06-03",
                       "milestone": "Launched in June 2025 on 2025-06-03",
                       "source_link": None}]
        sb = _t3_supabase(_t3_standard_summaries(),
                          [_t3_rollup("2025-06", milestones=milestones),
                           _t3_rollup("2025-07", milestones=milestones)])
        with patch("core.retrieval.hybrid_search", return_value=[]) as hs, \
             patch("config.settings.get_retrieval_settings",
                   return_value={"hybrid_retrieval_enabled": True}):
            build_wiki_context(sb, "evolution?", history={})
        tail = hs.call_args.args[0].split("Related milestone evidence:", 1)[1]
        assert "2025" not in tail

    def test_unsafe_milestone_link_dropped(self):
        milestones = [{"date": "2025-06-03", "milestone": "Bad link",
                       "source_link": "javascript:alert(1)"}]
        sb = _t3_supabase(_t3_standard_summaries(),
                          [_t3_rollup("2025-06", milestones=milestones)])
        result = build_wiki_context(sb, "anything", history={})
        assert "javascript:" not in result["context"]

    def test_stats_and_chronological_merge(self):
        sb = _t3_supabase(_t3_standard_summaries(),
                          [_t3_rollup("2025-06"), _t3_rollup("2025-07")])
        result = build_wiki_context(sb, "anything", history={})
        ctx = result["context"]
        assert result["tier3_block_count"] >= 2
        assert result["tier3_months"] == sorted(result["tier3_months"])
        assert ctx.index("Month 2025-06") < ctx.index("Run 2025-08-10")
        assert "monthly rollups" in ctx  # metadata clause

    def test_none_rollups_degrade_to_legacy(self):
        sb = _t3_supabase(_t3_standard_summaries(), None)
        result = build_wiki_context(sb, "anything", history={})
        assert result["tier3_block_count"] == 0
        assert ", condensed)" in result["context"]

    def test_first_appearance_tag_on_month_block(self):
        sb = _t3_supabase(
            _t3_standard_summaries(),
            [_t3_rollup("2025-06"), _t3_rollup("2025-07")],
            first_seen={"Theme A": {"first_seen_date": "2025-06-03"}},
        )
        result = build_wiki_context(sb, "anything", history={})
        assert "[Theme A] · Month 2025-06 [FIRST APPEARANCE]" in result["context"]
        assert "Month 2025-07 [FIRST APPEARANCE]" not in result["context"]

    def test_rollup_only_context_when_no_summaries(self):
        sb = _t3_supabase(None, [_t3_rollup("2025-06"), _t3_rollup("2025-07")])
        result = build_wiki_context(sb, "anything", history={})
        assert "=== WIKI CONTEXT" in result["context"]
        assert "Month 2025-06" in result["context"]
        assert result["run_count"] == 0
        assert result["tier3_block_count"] == 2

    def test_coverage_guarantee_one_block_per_month(self):
        summaries = [
            _t3_summary("2025-06-10"), _t3_summary("2025-07-10"),
            _t3_summary("2025-09-10"), _t3_summary("2025-09-20"),
        ]
        rollups = [_t3_rollup(m) for m in ("2025-06", "2025-07", "2025-08")]
        sb = _t3_supabase(summaries, rollups)
        result = build_wiki_context(sb, "anything", history={}, max_chars=12_000)
        for m in ("2025-06", "2025-07", "2025-08"):
            assert f"Month {m}" in result["context"]

    def test_tight_budget_caps_blocks_and_keeps_condensed(self):
        # July has no rollup -> legacy older dates remain -> Tier-3 gets
        # only its share (0.6) of the older budget, not the whole of it.
        sb = _t3_supabase(_t3_standard_summaries(), [_t3_rollup("2025-06")])
        result = build_wiki_context(sb, "anything", history={}, max_chars=2_000)
        assert result["tier3_block_count"] <= 1
        # Budget-starved Tier-3 must not silently drop Tier-2 content.
        assert "Run 2025-07-10" in result["context"]


def test_sage_settings_merge_key_filtered():
    from config.settings import get_sage_settings
    with patch("config.settings.load_custom_settings",
               return_value={"sage_tier3_enabled": False, "unrelated_key": 1}):
        settings = get_sage_settings()
    assert settings["sage_tier3_enabled"] is False
    assert settings["sage_tier3_budget_share"] == 0.6
    assert "unrelated_key" not in settings


# ---------------------------------------------------------------------------
# Phase 8: improvement-loop prompt additions (guard mandate + exemplars)
# ---------------------------------------------------------------------------

def test_strict_grounding_mandate_and_temperature_cap():
    from config.settings import _SAGE_DEFAULTS
    gateway = _mock_gateway(_gateway_result(payload="An answer."))
    settings = {**_SAGE_DEFAULTS, "sage_strict_grounding": True}
    with patch("core.sage_agent.get_gateway", return_value=gateway), \
         patch("config.settings.get_sage_settings", return_value=settings), \
         patch("core.sage_exemplars.build_exemplar_block", return_value=""):
        chat_with_sage([{"role": "user", "content": "q"}], "ctx")
    request = gateway.execute.call_args.args[0]
    assert "STRICT GROUNDING MANDATE" in request.input
    assert request.temperature == 0.2


def test_exemplar_block_injected_between_persona_and_context():
    from config.settings import _SAGE_DEFAULTS
    gateway = _mock_gateway(_gateway_result(payload="An answer."))
    with patch("core.sage_agent.get_gateway", return_value=gateway), \
         patch("config.settings.get_sage_settings", return_value=dict(_SAGE_DEFAULTS)), \
         patch("core.sage_exemplars.build_exemplar_block", return_value="--- EXEMPLARS ---\nGOOD EXAMPLE\n--- END EXEMPLARS ---"):
        chat_with_sage([{"role": "user", "content": "q"}], "WIKI_CTX_MARKER")
    prompt = gateway.execute.call_args.args[0].input
    assert "GOOD EXAMPLE" in prompt
    assert prompt.index("GOOD EXAMPLE") < prompt.index("WIKI_CTX_MARKER")
    assert "STRICT GROUNDING MANDATE" not in prompt
    assert gateway.execute.call_args.args[0].temperature == 0.4


def test_exemplars_kill_switch():
    from config.settings import _SAGE_DEFAULTS
    gateway = _mock_gateway(_gateway_result(payload="An answer."))
    settings = {**_SAGE_DEFAULTS, "sage_exemplars_enabled": False}
    with patch("core.sage_agent.get_gateway", return_value=gateway), \
         patch("config.settings.get_sage_settings", return_value=settings), \
         patch("core.sage_exemplars.build_exemplar_block", return_value="SHOULD NOT APPEAR") as blk:
        chat_with_sage([{"role": "user", "content": "q"}], "ctx")
    blk.assert_not_called()
    assert "SHOULD NOT APPEAR" not in gateway.execute.call_args.args[0].input


# ---------------------------------------------------------------------------
# Phase 9.1 — bounded conversation memory
# ---------------------------------------------------------------------------

def _long_thread(exchanges: int = 8, answer_chars: int = 2000):
    """A conversation that exceeds the default 16k history budget."""
    msgs = []
    for i in range(exchanges):
        msgs.append({"role": "user", "content": f"Question number {i} about topic {i}"})
        # No early sentence boundary — _condense_text must cut mid-run.
        msgs.append({"role": "assistant", "content": f"Answer {i} " + "x" * answer_chars})
    msgs.append({"role": "user", "content": "And what about the latest one?"})
    return msgs


class TestFoldConversation:
    def test_under_budget_is_byte_identical_legacy_fold(self):
        msgs = [
            {"role": "user", "content": "First question"},
            {"role": "assistant", "content": "First answer"},
            {"role": "user", "content": "Follow-up"},
        ]
        expected = (
            "User: First question\n\nSage: First answer\n\n"
            "User: Follow-up\n\nSage:"
        )
        assert fold_conversation(msgs) == expected

    def test_empty_messages(self):
        assert fold_conversation([]) == "\n\nSage:"

    def test_over_budget_condenses_older_keeps_recent_verbatim(self):
        msgs = _long_thread()
        out = fold_conversation(msgs)
        assert "=== EARLIER CONVERSATION (condensed memory — NOT evidence) ===" in out
        assert out.endswith("\n\nSage:")
        # Last 6 messages verbatim (3 most recent exchanges + final question).
        for m in msgs[-6:]:
            assert m["content"] in out
        # Older answers condensed, not verbatim.
        assert "x" * 2000 not in out.split("=== END EARLIER CONVERSATION ===")[0]
        assert "Answer 0" in out  # digest keeps the condensed lead
        # Digest precedes the recent verbatim block.
        assert out.index("EARLIER CONVERSATION") < out.index(msgs[-1]["content"])

    def test_digest_bounded_oldest_dropped_first(self):
        msgs = _long_thread()
        settings = {
            "sage_history_budget_enabled": True,
            "sage_history_char_budget": 3000,
            "sage_history_verbatim_msgs": 2,
        }
        out = fold_conversation(msgs, settings)
        digest = out.split("=== END EARLIER CONVERSATION ===")[0]
        # Recent 2 verbatim ~2k chars → digest budget ~1k → oldest dropped.
        assert "Question number 0" not in digest
        assert len(digest) <= 3000
        assert msgs[-1]["content"] in out

    def test_notice_messages_excluded(self):
        msgs = [
            {"role": "user", "content": "q1"},
            {"role": "assistant", "content": "⚠️ *Sage Notice: All engines failed.*", "kind": "notice"},
            {"role": "user", "content": "q2"},
        ]
        out = fold_conversation(msgs)
        assert "Sage Notice" not in out
        assert "q1" in out and "q2" in out

    def test_kill_switch_restores_legacy_verbatim(self):
        msgs = _long_thread()
        settings = {"sage_history_budget_enabled": False}
        out = fold_conversation(msgs, settings)
        assert "EARLIER CONVERSATION" not in out
        assert "x" * 2000 in out  # full older answers kept

    def test_chat_prompt_uses_bounded_fold(self):
        gateway = _mock_gateway(_gateway_result(payload="ok"))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            chat_with_sage(_long_thread(), "ctx")
        prompt = gateway.execute.call_args.args[0].input
        assert "EARLIER CONVERSATION" in prompt
        assert "conversation memory, NOT evidence" in prompt

    def test_persona_declares_prior_replies_not_evidence(self):
        assert "conversation memory, NOT evidence" in SAGE_SYSTEM_PROMPT


class TestFoldScopeAnnotation:
    """Phase 9.3: turns answered under a different scope are tagged."""

    _SCOPE_A = {"theme": "Robotics & Embodied AI", "period": "⚡ Last 7 Days",
                "date_from": "2026-11-25", "date_to": "2026-12-03", "source": None}
    _SCOPE_B = {"theme": None, "period": "📅 Last 30 Days",
                "date_from": "2026-11-02", "date_to": "2026-12-03", "source": None}

    def test_scope_change_tags_earlier_turns_only(self):
        msgs = [
            {"role": "user", "content": "q1", "scope": self._SCOPE_A},
            {"role": "assistant", "content": "a1", "scope": self._SCOPE_A},
            {"role": "user", "content": "q2", "scope": self._SCOPE_B},
        ]
        out = fold_conversation(msgs)
        assert out.count("[scope then: Robotics & Embodied AI · ⚡ Last 7 Days · All Sources]") == 2
        assert "User: q2" in out  # current-scope turn untagged
        assert out.endswith("\n\nSage:")

    def test_same_scope_no_tags(self):
        msgs = [
            {"role": "user", "content": "q1", "scope": self._SCOPE_B},
            {"role": "assistant", "content": "a1", "scope": self._SCOPE_B},
            {"role": "user", "content": "q2", "scope": self._SCOPE_B},
        ]
        assert "[scope then:" not in fold_conversation(msgs)

    def test_unstamped_legacy_fold_unchanged(self):
        msgs = [
            {"role": "user", "content": "q1"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "q2", "scope": self._SCOPE_B},
        ]
        out = fold_conversation(msgs)
        # No latest-scope comparison target for unstamped turns → no tags.
        assert "[scope then:" not in out
        assert "User: q1" in out and "Sage: a1" in out

    def test_scope_tag_survives_condensation(self):
        msgs = []
        for i in range(8):
            scope = self._SCOPE_A if i < 4 else self._SCOPE_B
            msgs.append({"role": "user", "content": f"Question {i}", "scope": scope})
            msgs.append({"role": "assistant", "content": f"Answer {i} " + "x" * 2000, "scope": scope})
        msgs.append({"role": "user", "content": "final q", "scope": self._SCOPE_B})
        out = fold_conversation(msgs)
        digest = out.split("=== END EARLIER CONVERSATION ===")[0]
        assert "[scope then:" in digest  # older scope-A turns tagged in digest


class TestIsNoticeResponse:
    def test_notice_strings_detected(self):
        assert is_notice_response("⚠️ *Sage Notice: All engines failed.* details")
        assert is_notice_response(
            "⚠️ *Sage Notice: All engines are quota-limited right now (HTTP 429).*"
        )
        from core.sage_agent import _ENGINE_UNAVAILABLE_MSG
        assert is_notice_response(_ENGINE_UNAVAILABLE_MSG)

    def test_real_replies_not_notices(self):
        assert not is_notice_response("**Direct Answer** — something happened.")
        assert not is_notice_response("")
        assert not is_notice_response(None)


# ---------------------------------------------------------------------------
# Phase 9.2 — follow-up query condensation
# ---------------------------------------------------------------------------

class TestCondenseQuestion:
    def _prior(self):
        return [
            {"role": "user", "content": "How did OpenAI's reasoning models evolve in September?"},
            {"role": "assistant", "content": "OpenAI shipped o-series updates across September..."},
        ]

    def test_no_history_returns_original_without_call(self):
        gateway = _mock_gateway(_gateway_result(payload="rewrite"))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            out = condense_question([{"role": "user", "content": "What about Gemini?"}])
        assert out == "What about Gemini?"
        gateway.execute.assert_not_called()

    def test_long_self_contained_question_not_rewritten(self):
        msgs = self._prior() + [{
            "role": "user",
            "content": "What were the major robotics funding rounds announced between June and September 2026?",
        }]
        gateway = _mock_gateway(_gateway_result(payload="rewrite"))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            out = condense_question(msgs)
        assert out == msgs[-1]["content"]
        gateway.execute.assert_not_called()

    def test_short_non_followup_not_rewritten(self):
        msgs = self._prior() + [{"role": "user", "content": "thanks!"}]
        gateway = _mock_gateway(_gateway_result(payload="rewrite"))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            out = condense_question(msgs)
        assert out == "thanks!"
        gateway.execute.assert_not_called()

    def test_followup_rewritten_via_sage_condense(self):
        msgs = self._prior() + [{"role": "user", "content": "What about Gemini?"}]
        gateway = _mock_gateway(_gateway_result(
            payload="How did Google's Gemini models evolve in September 2026?"
        ))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            out = condense_question(msgs)
        assert out == "How did Google's Gemini models evolve in September 2026?"
        request = gateway.execute.call_args.args[0]
        assert request.task is TaskType.SAGE_CONDENSE
        assert request.allow_deterministic_fallback is False
        assert request.temperature == 0.1
        assert "What about Gemini?" in request.input
        assert "reasoning models" in request.input  # prior turn in the prompt

    def test_gateway_failure_returns_original(self):
        msgs = self._prior() + [{"role": "user", "content": "What about Gemini?"}]
        gateway = _mock_gateway(_gateway_result(status="failure", error="boom"))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            assert condense_question(msgs) == "What about Gemini?"

    def test_gateway_exception_returns_original(self):
        msgs = self._prior() + [{"role": "user", "content": "What about Gemini?"}]
        gateway = MagicMock()
        gateway.execute = AsyncMock(side_effect=RuntimeError("down"))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            assert condense_question(msgs) == "What about Gemini?"

    def test_overlong_output_returns_original(self):
        msgs = self._prior() + [{"role": "user", "content": "What about Gemini?"}]
        gateway = _mock_gateway(_gateway_result(payload="y" * 400))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            assert condense_question(msgs) == "What about Gemini?"

    def test_kill_switch_returns_original_without_call(self):
        msgs = self._prior() + [{"role": "user", "content": "What about Gemini?"}]
        gateway = _mock_gateway(_gateway_result(payload="rewrite"))
        settings = {"sage_condense_enabled": False}
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            assert condense_question(msgs, settings) == "What about Gemini?"
        gateway.execute.assert_not_called()

    def test_notice_only_history_is_not_an_exchange(self):
        msgs = [
            {"role": "user", "content": "q1"},
            {"role": "assistant", "content": "⚠️ *Sage Notice: failed*", "kind": "notice"},
            {"role": "user", "content": "What about Gemini?"},
        ]
        gateway = _mock_gateway(_gateway_result(payload="rewrite"))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            assert condense_question(msgs) == "What about Gemini?"
        gateway.execute.assert_not_called()


# ---------------------------------------------------------------------------
# Phase 9.6 — follow-up suggestions & citation parsing
# ---------------------------------------------------------------------------

class TestSuggestFollowups:
    def test_success_returns_two(self):
        gateway = _mock_gateway(_gateway_result(
            payload='{"followups": ["Did Nvidia\'s platform see adoption?", "What changed in October?"]}'
        ))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            out = suggest_followups("q", "a", [{"title": "T1"}])
        assert out == ["Did Nvidia's platform see adoption?", "What changed in October?"]
        request = gateway.execute.call_args.args[0]
        assert request.task is TaskType.SAGE_FOLLOWUPS
        assert request.allow_deterministic_fallback is False
        assert "T1" in request.input

    def test_failure_returns_empty(self):
        gateway = _mock_gateway(_gateway_result(status="failure", error="boom"))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            assert suggest_followups("q", "a") == []

    def test_exception_returns_empty(self):
        gateway = MagicMock()
        gateway.execute = AsyncMock(side_effect=RuntimeError("down"))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            assert suggest_followups("q", "a") == []

    def test_malformed_json_returns_empty(self):
        gateway = _mock_gateway(_gateway_result(payload="not json at all"))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            assert suggest_followups("q", "a") == []

    def test_overlong_and_duplicate_items_filtered(self):
        gateway = _mock_gateway(_gateway_result(payload=json.dumps({
            "followups": ["y" * 150, "good one?", "good one?", "q", "second?"]
        })))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            out = suggest_followups("q", "a")
        assert out == ["good one?", "second?"]

    def test_kill_switch_no_call(self):
        gateway = _mock_gateway(_gateway_result(payload='{"followups": ["x?"]}'))
        with patch("core.sage_agent.get_gateway", return_value=gateway):
            assert suggest_followups("q", "a", settings={"sage_followups_enabled": False}) == []
        gateway.execute.assert_not_called()


class TestParseReplyCitations:
    def test_run_and_month_citations(self):
        content = (
            "Early signs [AI Security & Trust · Run 2026-09-10](https://x/1) "
            "and later [Agentic Systems & DevTools · Run 2026-09-12]. "
            "The arc [AI Security & Trust · Month 2026-10] continued."
        )
        cites = parse_reply_citations(content)
        assert cites["runs"] == [
            ("AI Security & Trust", "2026-09-10"),
            ("Agentic Systems & DevTools", "2026-09-12"),
        ]
        assert cites["months"] == [("AI Security & Trust", "2026-10")]

    def test_dedup_preserves_order(self):
        content = "[T · Run 2026-09-10] [T · Run 2026-09-10] [T · Run 2026-09-11]"
        assert parse_reply_citations(content)["runs"] == [
            ("T", "2026-09-10"), ("T", "2026-09-11"),
        ]

    def test_cap_at_12(self):
        content = " ".join(f"[T · Run 2026-09-{d:02d}]" for d in range(1, 21))
        assert len(parse_reply_citations(content)["runs"]) == 12

    def test_empty_and_non_citations(self):
        assert parse_reply_citations("") == {"runs": [], "months": []}
        assert parse_reply_citations("[T · Run not-a-date]")["runs"] == []


class TestPassageRendering:
    """Phase 10.3 — verbatim passage excerpts in Tier-1 evidence briefs."""

    def _row(self, **kw):
        row = {"theme_name": "Th", "title": "Title", "summary": "teaser summary",
               "source_name": "Src", "_date": "2026-11-20", "link": "https://x"}
        row.update(kw)
        return row

    def test_passage_replaces_teaser_snippet(self):
        from core.sage_agent import _render_article_section
        passage = "The model scored 91.2% on the benchmark. " * 10
        section, rendered = _render_article_section(
            [self._row(passage_text=passage, chunk_id="c1",
                       start_char=5, end_char=95, chunk_index=2)], 5000)
        assert "Passage (verbatim excerpt):" in section
        assert "teaser summary" not in section
        assert rendered[0]["passage_text"].startswith("The model scored")
        assert rendered[0]["chunk_id"] == "c1"
        assert rendered[0]["start_char"] == 5
        assert rendered[0]["end_char"] == 95
        assert rendered[0]["chunk_index"] == 2
        assert rendered[0]["link"] == "https://x"

    def test_passage_excerpt_bounded(self):
        from core.sage_agent import _render_article_section, ARTICLE_PASSAGE_SNIPPET_CHARS
        passage = "Sentence number one here. " * 200
        _, rendered = _render_article_section([self._row(passage_text=passage)], 8000)
        assert len(rendered[0]["passage_text"]) <= ARTICLE_PASSAGE_SNIPPET_CHARS + 1
        assert rendered[0]["passage_text"].endswith("…")

    def test_no_passage_byte_identical_legacy(self):
        from core.sage_agent import _render_article_section
        section, rendered = _render_article_section([self._row()], 5000)
        assert " — teaser summary" in section
        assert "Passage" not in section
        assert "passage_text" not in rendered[0]
        assert rendered[0]["snippet"] == "teaser summary"

    def test_empty_passage_falls_back_to_summary(self):
        from core.sage_agent import _render_article_section
        section, rendered = _render_article_section([self._row(passage_text="")], 5000)
        assert " — teaser summary" in section
        assert "passage_text" not in rendered[0]

    def test_mixed_passage_and_teaser_rows(self):
        from core.sage_agent import _render_article_section
        rows = [self._row(title="WithPassage", passage_text="verbatim words"),
                self._row(title="TeaserOnly")]
        section, rendered = _render_article_section(rows, 5000)
        assert "Passage (verbatim excerpt): verbatim words" in section
        assert " — teaser summary" in section
        assert rendered[0]["passage_text"] == "verbatim words"
        assert "passage_text" not in rendered[1]

    def test_passage_blocks_respect_budget(self):
        from core.sage_agent import _render_article_section
        rows = [self._row(title=f"Article {i}", passage_text="Long passage sentence. " * 100)
                for i in range(20)]
        section, rendered = _render_article_section(rows, 3000)
        assert len(section) <= 3000
        assert len(rendered) < 20
        for a in rendered:
            assert a["title"] in section


class TestPassageDuplicateGuard:
    """Phase 10.3 gate — no duplicate passages in context.

    The archive stores the same article as separate rows across runs (same
    link, different article ids), so identical verbatim passages can arrive
    on several rows; retrieval dedupes by article id only. The render-time
    guard keeps the highest-ranked passage brief per link and per excerpt
    text, without touching the legacy teaser path.
    """

    def _row(self, **kw):
        row = {"theme_name": "Th", "title": "Title", "summary": "teaser summary",
               "source_name": "Src", "_date": "2026-11-20", "link": "https://x"}
        row.update(kw)
        return row

    def test_same_link_same_passage_renders_once(self):
        from core.sage_agent import _render_article_section
        rows = [self._row(chunk_id=f"c{i}", passage_text="Identical verbatim sentence.")
                for i in range(4)]
        section, rendered = _render_article_section(rows, 8000)
        assert len(rendered) == 1
        assert section.count("Passage (verbatim excerpt):") == 1
        assert rendered[0]["chunk_id"] == "c0"  # highest-ranked wins

    def test_same_link_different_passages_renders_once(self):
        from core.sage_agent import _render_article_section
        rows = [self._row(chunk_id="c0", passage_text="Best matching passage."),
                self._row(chunk_id="c1", passage_text="A different chunk of the same article.")]
        _, rendered = _render_article_section(rows, 8000)
        assert len(rendered) == 1
        assert rendered[0]["chunk_id"] == "c0"

    def test_different_links_identical_passage_renders_once(self):
        from core.sage_agent import _render_article_section
        rows = [self._row(link="https://a", passage_text="Syndicated identical text."),
                self._row(link="https://b", passage_text="Syndicated identical text.")]
        _, rendered = _render_article_section(rows, 8000)
        assert len(rendered) == 1
        assert rendered[0]["link"] == "https://a"

    def test_duplicate_skips_consume_no_budget(self):
        from core.sage_agent import _render_article_section
        rows = [self._row(chunk_id="c0", passage_text="Same text."),
                self._row(chunk_id="c1", passage_text="Same text.")]
        rows += [self._row(link=f"https://d{i}", title=f"D{i}",
                           passage_text=f"Distinct passage number {i}.") for i in range(5)]
        _, rendered = _render_article_section(rows, 8000)
        assert len(rendered) == 6  # the duplicate cost nothing

    def test_teaser_duplicate_links_keep_legacy_behaviour(self):
        from core.sage_agent import _render_article_section
        rows = [self._row(title="T1"), self._row(title="T2")]  # same link, no passages
        _, rendered = _render_article_section(rows, 8000)
        assert len(rendered) == 2  # pre-10.3 duplicate-link teaser pattern untouched


class TestMilestoneDriftMerge:
    """10.4 drift fix: raw-question ranking merged with the milestone-biased
    ranking so entity articles (raw rank 1, biased >15) survive assembly."""

    def test_merge_ranked_best_rank_wins_tie_favours_biased(self):
        from core.sage_agent import _merge_ranked
        biased = [{"id": "b1"}, {"id": "b2"}]
        raw = [{"id": "e1"}, {"id": "b2"}]
        out = _merge_ranked(biased, raw, 10)
        # b1 biased rank1, e1 raw rank1 (tie → biased first), b2 best rank2
        assert [e["id"] for e in out] == ["b1", "e1", "b2"]

    def test_merge_ranked_keeps_better_ranked_entry(self):
        from core.sage_agent import _merge_ranked
        biased = [{"id": "a", "passage_text": "biased-p"}]
        raw = [{"id": "x"}, {"id": "a", "passage_text": "raw-p"}]
        out = _merge_ranked(biased, raw, 10)
        a = next(e for e in out if e["id"] == "a")
        assert a["passage_text"] == "biased-p"  # rank1 biased beats rank2 raw

    def test_merge_ranked_raw_only_entry_keeps_raw_passage(self):
        from core.sage_agent import _merge_ranked
        biased = [{"id": "b"}]
        raw = [{"id": "e", "passage_text": "raw-p"}]
        out = _merge_ranked(biased, raw, 10)
        e = next(x for x in out if x["id"] == "e")
        assert e["passage_text"] == "raw-p"

    def test_merge_ranked_dedupes_and_caps(self):
        from core.sage_agent import _merge_ranked
        biased = [{"id": f"b{i}"} for i in range(10)]
        raw = [{"id": f"b{i}"} for i in range(5)] + [{"id": f"r{i}"} for i in range(10)]
        out = _merge_ranked(biased, raw, 15)
        assert len(out) == 15
        assert len({e["id"] for e in out}) == 15

    def test_merge_ranked_article_id_key(self):
        from core.sage_agent import _merge_ranked
        biased = [{"article_id": "a"}]
        raw = [{"id": "a"}]
        assert len(_merge_ranked(biased, raw, 10)) == 1

    def test_entity_article_survives_bias_via_raw_merge(self):
        sb = _t3_supabase(_t3_standard_summaries(),
                          [_t3_rollup("2025-06"), _t3_rollup("2025-07")])
        entity = {"id": "ent", "title": "Falcon ASR release", "link": "https://x/falcon",
                  "summary": "WER 20.92", "source_name": "MarkTechPost",
                  "theme_name": "Frontier Models & Benchmarks",
                  "_rrf_score": 5.0, "chunk_text": "Falcon ASR WER"}
        other = {"id": "oth", "title": "Unrelated", "link": "https://x/o",
                 "summary": "s", "source_name": "S", "theme_name": "T",
                 "_rrf_score": 4.0, "chunk_text": "unrelated"}
        calls = []

        def fake_hybrid(query, **kw):
            calls.append(query)
            return [other] if "Related milestone evidence" in query else [entity, other]

        with patch("core.retrieval.hybrid_search", side_effect=fake_hybrid), \
             patch("config.settings.get_retrieval_settings",
                   return_value={"hybrid_retrieval_enabled": True}):
            result = build_wiki_context(sb, "What WER did Falcon ASR report?", history={})
        assert len(calls) == 2  # biased + raw
        assert calls[1] == "What WER did Falcon ASR report?"
        titles = [a.get("title") for a in result["articles"]]
        assert "Falcon ASR release" in titles

    def test_no_second_call_when_bias_inactive(self):
        sb = _t3_supabase(_t3_standard_summaries(), [])  # no rollups → no bias
        with patch("core.retrieval.hybrid_search", return_value=[]) as hs, \
             patch("config.settings.get_retrieval_settings",
                   return_value={"hybrid_retrieval_enabled": True}):
            build_wiki_context(sb, "anything?", history={})
        assert hs.call_count == 1

    def test_no_second_call_when_biased_empty(self):
        sb = _t3_supabase(_t3_standard_summaries(),
                          [_t3_rollup("2025-06"), _t3_rollup("2025-07")])
        with patch("core.retrieval.hybrid_search", return_value=[]) as hs, \
             patch("config.settings.get_retrieval_settings",
                   return_value={"hybrid_retrieval_enabled": True}):
            build_wiki_context(sb, "evolution?", history={})
        assert hs.call_count == 1  # empty biased → FTS fallback, no raw merge
