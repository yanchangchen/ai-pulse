"""Phase 5 — hybrid retrieval tests (offline).

Covers: temporal bound parsing, RRF fusion math, hybrid_search leg
degradation / decay / bounds, Sage wiring (selection order, normalisation,
legacy fallback for non-real clients), theme_first_seen accessors, and the
eval runner's hybrid arm.
"""
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from core.retrieval import (
    build_fts_or_query,
    fts_terms,
    hybrid_search,
    parse_temporal_bounds,
    rrf_fuse,
)
from core.supabase_client import SupabaseManager

NOW = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)


def _spec_sb(sparse=None, dense=None):
    sb = MagicMock(spec=SupabaseManager)
    sb.is_available.return_value = True
    sb.match_articles_fts.return_value = sparse
    sb.match_article_embeddings.return_value = dense
    return sb


def _no_embeddings():
    return patch("core.embedding.embed_texts", return_value=([], None))


def _embeddings_ok():
    return patch("core.embedding.embed_texts", return_value=([[0.0] * 768], "test-model"))


# ---------------------------------------------------------------------------
# Temporal parsing (5.3)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("query,expected", [
    ("what happened last week", ("2026-11-21", "2026-11-28")),
    ("developments in the past 3 days", ("2026-11-25", "2026-11-28")),
    ("last 2 weeks of agent news", ("2026-11-14", "2026-11-28")),
    ("what launched in August 2026", ("2026-08-01", "2026-08-31")),
    ("between June and September 2026", ("2026-06-01", "2026-09-30")),
    ("between November and February", ("2026-11-01", "2027-02-28")),
    ("since July", ("2026-07-01", "2026-11-28")),
    ("major releases in 2026", ("2026-01-01", "2026-12-31")),
    ("last month", ("2026-10-01", "2026-10-31")),
    ("this month", ("2026-11-01", "2026-11-28")),
    ("today", ("2026-11-28", "2026-11-28")),
    ("yesterday", ("2026-11-27", "2026-11-27")),
    ("what is retrieval augmented generation", (None, None)),
    ("", (None, None)),
])
def test_parse_temporal_bounds(query, expected):
    assert parse_temporal_bounds(query, now=NOW) == expected


# ---------------------------------------------------------------------------
# RRF fusion (5.2)
# ---------------------------------------------------------------------------

def test_rrf_both_legs_accumulate():
    sparse = [{"id": "x", "title": "X"}]
    dense = [{"article_id": "x", "chunk_text": "X chunk", "similarity": 0.9}]
    fused = rrf_fuse(sparse, dense, k=60)
    assert len(fused) == 1
    assert fused[0]["_rrf_score"] == pytest.approx(2.0 / 61)
    assert fused[0]["chunk_text"] == "X chunk"
    assert fused[0]["_fts_rank"] == 1 and fused[0]["_dense_rank"] == 1


def test_rrf_dual_leg_outranks_single_leg():
    sparse = [{"id": "both", "title": "B"}, {"id": "only-sparse", "title": "S"}]
    dense = [{"article_id": "both", "chunk_text": "B"}, {"article_id": "only-dense", "chunk_text": "D"}]
    fused = rrf_fuse(sparse, dense, k=60)
    assert fused[0]["title"] == "B" or fused[0].get("chunk_text") == "B"
    assert fused[0]["_rrf_score"] > fused[1]["_rrf_score"]


def test_rrf_sparse_only_gets_chunk_haystack():
    fused = rrf_fuse([{"id": "s", "title": "Title", "summary": "Body"}], [], k=60)
    assert fused[0]["chunk_text"] == "Title Body"


def test_rrf_empty_legs():
    assert rrf_fuse([], [], k=60) == []
    assert rrf_fuse(None, None, k=60) == []


# ---------------------------------------------------------------------------
# hybrid_search: legs, degradation, decay, bounds
# ---------------------------------------------------------------------------

def test_hybrid_both_legs_provenance():
    sb = _spec_sb(sparse=[{"id": "a", "title": "A"}],
                  dense=[{"article_id": "b", "chunk_text": "B", "similarity": 0.8}])
    with _embeddings_ok():
        out = hybrid_search("agent frameworks", supabase=sb,
                            settings={"retrieval_time_decay_floor": 1.0})
    assert len(out) == 2
    assert all(e["_retrieval"] == "hybrid" for e in out)


def test_hybrid_degrades_to_sparse_when_embeddings_fail():
    sb = _spec_sb(sparse=[{"id": "a", "title": "A"}], dense=[])
    with _no_embeddings():
        out = hybrid_search("agent frameworks", supabase=sb)
    assert len(out) == 1 and out[0]["_retrieval"] == "sparse"
    sb.match_article_embeddings.assert_not_called()


def test_hybrid_degrades_to_dense_when_fts_missing():
    sb = _spec_sb(sparse=None, dense=[{"article_id": "b", "chunk_text": "B", "similarity": 0.8}])
    with _embeddings_ok():
        out = hybrid_search("agent frameworks", supabase=sb)
    assert len(out) == 1 and out[0]["_retrieval"] == "dense"


def test_hybrid_both_empty_returns_empty():
    sb = _spec_sb(sparse=[], dense=[])
    with _embeddings_ok():
        assert hybrid_search("agent frameworks", supabase=sb) == []


def test_hybrid_unavailable_supabase():
    sb = MagicMock(spec=SupabaseManager)
    sb.is_available.return_value = False
    assert hybrid_search("q", supabase=sb) == []
    assert hybrid_search("", supabase=_spec_sb()) == []


def test_time_decay_prefers_fresh_at_equal_rrf():
    old = (NOW - timedelta(days=100)).isoformat()
    sparse = [{"id": "old", "title": "Old", "published_at": old}]
    dense = [{"article_id": "new", "chunk_text": "New", "similarity": 0.9,
              "published_at": NOW.isoformat()}]
    sb = _spec_sb(sparse=sparse, dense=dense)
    with _embeddings_ok(), patch("core.retrieval.datetime") as mock_dt:
        mock_dt.now.return_value = NOW
        mock_dt.fromisoformat = datetime.fromisoformat
        mock_dt.strptime = datetime.strptime
        out = hybrid_search("agent frameworks", supabase=sb)
    # Equal RRF (each rank 1 in its leg); decay lifts the fresh article.
    assert out[0].get("article_id") == "new" or out[0].get("title") == "New"


def test_explicit_bounds_disable_decay():
    old = (NOW - timedelta(days=100)).isoformat()
    sparse = [{"id": "old", "title": "Old", "published_at": old}]
    dense = [{"article_id": "new", "chunk_text": "New", "similarity": 0.9,
              "published_at": NOW.isoformat()}]
    sb = _spec_sb(sparse=sparse, dense=dense)
    with _embeddings_ok():
        out = hybrid_search("agent frameworks", supabase=sb, date_from="2026-01-01")
    # No decay: equal RRF scores keep insertion (sparse-first) order.
    assert out[0]["title"] == "Old"


def test_parsed_bounds_reach_both_rpcs():
    sb = _spec_sb(sparse=[], dense=[])
    with _embeddings_ok():
        hybrid_search("what launched in August 2026", supabase=sb)
    fts_kwargs = sb.match_articles_fts.call_args.kwargs
    ann_kwargs = sb.match_article_embeddings.call_args.kwargs
    assert fts_kwargs["date_from"] == "2026-08-01"
    assert fts_kwargs["date_to"] == "2026-08-31"
    assert ann_kwargs["date_from"] == "2026-08-01"
    assert ann_kwargs["date_to"] == "2026-08-31"


def test_caller_bounds_intersect_parsed():
    sb = _spec_sb(sparse=[], dense=[])
    with _embeddings_ok():
        hybrid_search("what launched in August 2026", supabase=sb,
                      date_from="2026-08-15", date_to="2026-12-31")
    kwargs = sb.match_articles_fts.call_args.kwargs
    assert kwargs["date_from"] == "2026-08-15"  # later lower bound wins
    assert kwargs["date_to"] == "2026-08-31"    # earlier upper bound wins


def test_source_filter_applied_post_fusion():
    sb = _spec_sb(sparse=[{"id": "a", "title": "A", "source_name": "Keep"}],
                  dense=[{"article_id": "b", "chunk_text": "B", "similarity": 0.9,
                          "source_name": "Drop"}])
    with _embeddings_ok():
        out = hybrid_search("q", supabase=sb, source_filter="Keep")
    assert len(out) == 1 and out[0]["source_name"] == "Keep"


def test_top_k_caps_results():
    sb = _spec_sb(sparse=[{"id": f"s{i}", "title": f"S{i}"} for i in range(10)], dense=[])
    with _no_embeddings():
        out = hybrid_search("q", supabase=sb, top_k=3)
    assert len(out) == 3


# ---------------------------------------------------------------------------
# Phase 11.1 — FTS query construction modes
# ---------------------------------------------------------------------------

def test_fts_terms_dedupes_and_drops_filler():
    terms = fts_terms("What did Google announce about Gemini's reasoning, Google?")
    assert terms.count("google") == 1
    assert "gemini" in terms and "reasoning" in terms
    assert "announce" not in terms and "latest" not in terms


def test_fts_terms_capped():
    terms = fts_terms(" ".join(f"term{i}" for i in range(80)))
    assert len(terms) == 32


def test_build_fts_or_query_quotes_terms():
    assert build_fts_or_query("Gemini reasoning") == '"gemini" or "reasoning"'
    assert build_fts_or_query("what is it") != ""


def test_build_fts_or_query_empty_when_no_content_tokens():
    assert build_fts_or_query("") == ""
    assert build_fts_or_query("? ! .") == ""


def test_fts_mode_or_sends_or_query():
    sb = _spec_sb(sparse=[{"id": "a", "title": "A"}], dense=[])
    with _no_embeddings():
        hybrid_search("Gemini reasoning", supabase=sb,
                      settings={"retrieval_fts_query_mode": "or"})
    assert sb.match_articles_fts.call_args.args[0] == '"gemini" or "reasoning"'


def test_fts_mode_and_is_legacy_default():
    sb = _spec_sb(sparse=[{"id": "a", "title": "A"}], dense=[])
    with _no_embeddings():
        hybrid_search("Gemini reasoning", supabase=sb,
                      settings={"retrieval_fts_query_mode": "and"})
    assert sb.match_articles_fts.call_args.args[0] == "Gemini reasoning"


def test_cascade_skips_or_when_and_has_enough_rows():
    sb = _spec_sb(sparse=[{"id": f"s{i}"} for i in range(5)], dense=[])
    with _no_embeddings():
        hybrid_search("Gemini reasoning", supabase=sb, settings={
            "retrieval_fts_query_mode": "cascade",
            "retrieval_fts_cascade_min": 5,
            "retrieval_time_decay_floor": 1.0,
        })
    assert sb.match_articles_fts.call_count == 1


def test_cascade_appends_unseen_or_results_when_and_is_short():
    calls = []

    def _fts(query, **kwargs):
        calls.append(query)
        if query == "Gemini reasoning":
            return [{"id": "a", "title": "A"}, {"id": "b", "title": "B"}]
        return [{"id": "b", "title": "B"}, {"id": "c", "title": "C"},
                {"id": "d", "title": "D"}]

    sb = MagicMock(spec=SupabaseManager)
    sb.is_available.return_value = True
    sb.match_articles_fts.side_effect = _fts
    sb.match_article_embeddings.return_value = []
    with _no_embeddings():
        out = hybrid_search("Gemini reasoning", supabase=sb, settings={
            "retrieval_fts_query_mode": "cascade",
            "retrieval_fts_cascade_min": 5,
            "retrieval_time_decay_floor": 1.0,
        })
    assert calls == ["Gemini reasoning", '"gemini" or "reasoning"']
    assert [e["id"] for e in out] == ["a", "b", "c", "d"]


def test_or_mode_applies_min_coverage_filter():
    def _fts(query, **kwargs):
        return [
            {"id": "generic", "title": "Gemini", "summary": "A generic post"},
            {"id": "on-topic", "title": "Gemini reasoning",
             "summary": "How the reasoning mode works"},
        ]

    sb = MagicMock(spec=SupabaseManager)
    sb.is_available.return_value = True
    sb.match_articles_fts.side_effect = _fts
    sb.match_article_embeddings.return_value = []
    with _no_embeddings():
        out = hybrid_search("Gemini reasoning", supabase=sb, settings={
            "retrieval_fts_query_mode": "or",
            "retrieval_fts_min_coverage": 2,
            "retrieval_time_decay_floor": 1.0,
        })
    assert [e["id"] for e in out] == ["on-topic"]


def test_min_coverage_never_filters_single_term_questions():
    def _fts(query, **kwargs):
        return [{"id": "a", "title": "Gemini", "summary": "Anything"}]

    sb = MagicMock(spec=SupabaseManager)
    sb.is_available.return_value = True
    sb.match_articles_fts.side_effect = _fts
    sb.match_article_embeddings.return_value = []
    with _no_embeddings():
        out = hybrid_search("Gemini", supabase=sb, settings={
            "retrieval_fts_query_mode": "or",
            "retrieval_fts_min_coverage": 5,
            "retrieval_time_decay_floor": 1.0,
        })
    assert [e["id"] for e in out] == ["a"]


def test_cascade_rpc_failure_degrades_to_empty_leg():
    sb = MagicMock(spec=SupabaseManager)
    sb.is_available.return_value = True
    sb.match_articles_fts.side_effect = RuntimeError("fts down")
    sb.match_article_embeddings.return_value = [
        {"article_id": "dense", "chunk_text": "D", "similarity": 0.9}
    ]
    with _embeddings_ok():
        out = hybrid_search("Gemini reasoning", supabase=sb, settings={
            "retrieval_fts_query_mode": "cascade",
        })
    assert len(out) == 1 and out[0]["_retrieval"] == "dense"


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def test_retrieval_settings_defaults():
    from config.settings import get_retrieval_settings
    s = get_retrieval_settings()
    assert s["hybrid_retrieval_enabled"] is True
    assert s["rrf_k"] == 60
    assert s["retrieval_dense_candidates"] == 50
    assert s["retrieval_sparse_candidates"] == 50
    assert s["retrieval_time_decay_floor"] == 0.9
    assert s["retrieval_time_decay_halflife_days"] == 180.0
    assert s["retrieval_fts_query_mode"] == "and"
    assert s["retrieval_fts_cascade_min"] == 5
    assert s["retrieval_fts_min_coverage"] == 0


# ---------------------------------------------------------------------------
# Sage wiring (5.1)
# ---------------------------------------------------------------------------

def test_normalise_article_carries_retrieval_keys():
    from core.sage_agent import _normalise_article
    row = {"title": "T", "summary": "S", "theme_name": "Th", "source_name": "Src",
           "link": "https://x", "run_date": "2026-11-01",
           "_rrf_score": 0.03, "_retrieval": "hybrid", "chunk_text": "T S"}
    out = _normalise_article(row)
    assert out["_date"] == "2026-11-01"
    assert out["_rrf_score"] == 0.03
    assert out["_retrieval"] == "hybrid"
    assert out["chunk_text"] == "T S"


def test_select_articles_preserves_hybrid_order():
    from core.sage_agent import _select_articles
    # Keyword scoring would rank "agent agent" first; hybrid order must win.
    candidates = [
        {"title": "unrelated", "summary": "", "_date": "2026-11-01", "_rrf_score": 0.03},
        {"title": "agent agent", "summary": "", "_date": "2026-11-02", "_rrf_score": 0.02},
    ]
    out = _select_articles(candidates, ["agent"])
    assert out[0]["title"] == "unrelated"


def test_select_articles_legacy_path_unchanged():
    from core.sage_agent import _select_articles
    candidates = [
        {"title": "unrelated", "summary": "", "_date": "2026-11-01"},
        {"title": "agent agent", "summary": "", "_date": "2026-11-02"},
    ]
    out = _select_articles(candidates, ["agent"])
    assert out[0]["title"] == "agent agent"


def test_fetch_candidates_uses_hybrid_for_real_client():
    import core.sage_agent as sage
    sb = MagicMock(spec=SupabaseManager)
    sb.is_available.return_value = True
    fused = [{"title": "Fused", "summary": "s", "theme_name": "Th",
              "source_name": "Src", "link": "https://x", "published_at": "2026-11-20",
              "_rrf_score": 0.03, "_retrieval": "hybrid", "chunk_text": "Fused s"}]
    with patch("core.retrieval.hybrid_search", return_value=fused) as mock_hybrid:
        out = sage._fetch_article_candidates(sb, None, None, None, None, None, "question?")
    mock_hybrid.assert_called_once()
    assert out[0]["title"] == "Fused" and out[0]["_rrf_score"] == 0.03
    sb.get_articles_for_context.assert_not_called()


def test_fetch_candidates_bare_mock_keeps_legacy_path():
    import core.sage_agent as sage
    sb = MagicMock()  # no spec: stands in for pre-Phase-5 / stub clients
    sb.is_available.return_value = True
    sb.get_articles_for_context.return_value = [
        {"title": "Legacy", "summary": "", "theme_name": "Th", "source_name": "S",
         "link": "https://x", "published_at": "2026-11-20"}
    ]
    out = sage._fetch_article_candidates(sb, None, None, None, None, None, "question?")
    assert out[0]["title"] == "Legacy"
    sb.get_articles_for_context.assert_called_once()


def test_fetch_candidates_hybrid_empty_falls_through():
    import core.sage_agent as sage
    sb = MagicMock(spec=SupabaseManager)
    sb.is_available.return_value = True
    sb.get_articles_for_context.return_value = [
        {"title": "Window", "summary": "", "theme_name": "Th", "source_name": "S",
         "link": "https://x", "published_at": "2026-11-20"}
    ]
    with patch("core.retrieval.hybrid_search", return_value=[]):
        out = sage._fetch_article_candidates(sb, None, None, None, None, None, "question?")
    assert out[0]["title"] == "Window"


# ---------------------------------------------------------------------------
# theme_first_seen accessors (5.4)
# ---------------------------------------------------------------------------

def test_get_theme_first_seen_shapes_dict():
    from core.supabase_client import SupabaseManager
    sb = SupabaseManager.__new__(SupabaseManager)
    sb.available = True
    sb.client = MagicMock()
    sb.client.table.return_value.select.return_value.execute.return_value.data = [
        {"theme_name": "T1", "first_seen_date": "2026-05-01"},
        {"theme_name": "T2", "first_seen_date": "2026-05-02"},
    ]
    out = sb.get_theme_first_seen()
    assert out["T1"]["first_seen_date"] == "2026-05-01"
    assert len(out) == 2


def test_record_theme_first_seen_insert_if_absent():
    from core.supabase_client import SupabaseManager
    sb = SupabaseManager.__new__(SupabaseManager)
    sb.available = True
    sb.client = MagicMock()
    ok = sb.record_theme_first_seen("T1", "2026-05-01", "run-1", "evidence")
    assert ok is True
    upsert = sb.client.table.return_value.upsert
    assert upsert.call_args.kwargs["ignore_duplicates"] is True
    assert upsert.call_args.kwargs["on_conflict"] == "theme_name"


def test_first_seen_unavailable_degrades():
    from core.supabase_client import SupabaseManager
    sb = SupabaseManager.__new__(SupabaseManager)
    sb.available = False
    assert sb.get_theme_first_seen() is None
    assert sb.record_theme_first_seen("T", "2026-05-01") is False


# ---------------------------------------------------------------------------
# Eval runner hybrid arm
# ---------------------------------------------------------------------------

def test_eval_hybrid_arm_scores_and_latency(tmp_path):
    from core.retrieval_eval import run_retrieval_eval
    qfile = tmp_path / "questions.json"
    qfile.write_text(json.dumps({"questions": [
        {"id": "q1", "question": "what is X?", "expected_keywords": ["x"], "k": 10},
    ]}), encoding="utf-8")
    manager = MagicMock()
    manager.is_available.return_value = True
    with patch("core.supabase_client.get_supabase_manager", return_value=manager), \
         patch("core.retrieval.hybrid_search",
               return_value=[{"chunk_text": "X found", "_rrf_score": 0.03}]) as mock_h:
        summary = run_retrieval_eval(path=qfile, quiet=True, arm="hybrid")
    mock_h.assert_called_once()
    assert summary["arm"] == "hybrid"
    assert summary["mean_recall"] == 1.0
    assert summary["per_question"][0]["latency_ms"] >= 0
    assert summary["latency_p95_ms"] >= 0
    manager.upsert_app_setting.assert_called_once()
    snapshot = manager.upsert_app_setting.call_args.args[1]
    assert snapshot["arm"] == "hybrid"


def test_percentile():
    from core.retrieval_eval import _percentile
    assert _percentile([], 95) == 0.0
    assert _percentile([100.0], 95) == 100.0
    assert _percentile([1, 2, 3, 4, 5], 95) == 5


# ---------------------------------------------------------------------------
# Phase 10.3 — passage evidence (strictly additive attachment)
# ---------------------------------------------------------------------------

def _passage_row(aid, sim, idx=0, text=None):
    text = text if text is not None else f"passage {aid}-{idx}"
    return {
        "chunk_id": f"c-{aid}-{idx}", "article_id": aid, "chunk_index": idx,
        "passage_text": text, "start_char": 10 * idx, "end_char": 10 * idx + len(text),
        "token_count": 100, "similarity": sim,
        "title": f"T-{aid}", "summary": "teaser", "theme_name": "Th",
        "source_name": "Src", "link": "https://x",
        "published_at": NOW.isoformat(), "run_date": "2026-11-20",
    }


def _article_row(aid, sim=0.8):
    return {"article_id": aid, "chunk_text": f"text {aid}", "similarity": sim,
            "title": f"T-{aid}", "summary": "teaser", "run_date": "2026-11-20"}


def _passage_sb(best=None, sparse=None, dense=None):
    sb = _spec_sb(sparse=sparse, dense=dense)
    sb.best_chunks_for_articles.return_value = best
    return sb


def test_passage_attached_when_enabled():
    sb = _passage_sb(best=[_passage_row("b", 0.9)], dense=[_article_row("b")])
    with _embeddings_ok():
        out = hybrid_search("q", supabase=sb, settings={"retrieval_time_decay_floor": 1.0})
    # The article-level leg still does the ranking (guardrail untouched).
    sb.match_article_embeddings.assert_called_once()
    assert len(out) == 1
    assert out[0]["passage_text"] == "passage b-0"
    assert out[0]["chunk_id"] == "c-b-0"
    assert out[0]["start_char"] == 0 and out[0]["chunk_index"] == 0
    assert out[0]["_retrieval"] == "dense"
    assert out[0]["chunk_text"] == "text b"  # eval haystack unchanged


def test_ranking_byte_identical_on_vs_off():
    dense = [_article_row("a", 0.9), _article_row("b", 0.8)]
    sparse = [{"id": "b", "title": "T-b", "summary": "teaser"}]
    sb_on = _passage_sb(best=[_passage_row("a", 0.95), _passage_row("b", 0.9)],
                        sparse=sparse, dense=dense)
    sb_off = _passage_sb(best=[_passage_row("a", 0.95)], sparse=sparse, dense=dense)
    with _embeddings_ok():
        on = hybrid_search("q", supabase=sb_on, settings={"retrieval_time_decay_floor": 1.0})
        off = hybrid_search("q", supabase=sb_off,
                            settings={"passage_retrieval_enabled": False,
                                      "retrieval_time_decay_floor": 1.0})
    sb_off.best_chunks_for_articles.assert_not_called()
    aid = lambda e: e.get("article_id") or e.get("id")
    assert [aid(e) for e in on] == [aid(e) for e in off]
    for a, b in zip(on, off):
        for field in ("_rrf_score", "_retrieval", "chunk_text", "title"):
            assert a[field] == b[field]
        assert "passage_text" not in b
    # b wins RRF (found by both legs); both get their passages attached.
    assert aid(on[0]) == "b" and on[0]["passage_text"] == "passage b-0"
    assert on[1]["passage_text"] == "passage a-0"


def test_passage_rpc_missing_skips_attachment():
    sb = _passage_sb(best=None, dense=[_article_row("b")])
    with _embeddings_ok():
        out = hybrid_search("q", supabase=sb)
    sb.match_article_embeddings.assert_called_once()
    assert len(out) == 1 and "passage_text" not in out[0]


def test_passage_rpc_empty_skips_attachment():
    sb = _passage_sb(best=[], dense=[_article_row("b")])
    with _embeddings_ok():
        out = hybrid_search("q", supabase=sb)
    assert len(out) == 1 and "passage_text" not in out[0]


def test_passage_rpc_exception_never_fatal():
    sb = _passage_sb(dense=[_article_row("b")])
    sb.best_chunks_for_articles.side_effect = RuntimeError("rpc gone")
    with _embeddings_ok():
        out = hybrid_search("q", supabase=sb)
    assert len(out) == 1 and out[0]["_retrieval"] == "dense"
    assert "passage_text" not in out[0]


def test_passage_rpc_non_list_ignored():
    sb = _passage_sb(dense=[_article_row("b")])
    sb.best_chunks_for_articles.return_value = MagicMock()  # stub sentinel
    with _embeddings_ok():
        out = hybrid_search("q", supabase=sb)
    assert len(out) == 1 and "passage_text" not in out[0]


def test_passage_kill_switch_skips_rpc():
    sb = _passage_sb(best=[_passage_row("b", 0.9)], dense=[_article_row("b")])
    with _embeddings_ok():
        out = hybrid_search("q", supabase=sb,
                            settings={"passage_retrieval_enabled": False,
                                      "retrieval_time_decay_floor": 1.0})
    sb.best_chunks_for_articles.assert_not_called()
    sb.match_article_embeddings.assert_called_once()
    assert out[0]["article_id"] == "b" and "passage_text" not in out[0]


def test_attachment_scoped_to_returned_top_k():
    dense = [_article_row("a", 0.9), _article_row("b", 0.8), _article_row("c", 0.7)]
    sb = _passage_sb(best=[_passage_row("a", 0.95)], dense=dense)
    with _embeddings_ok():
        out = hybrid_search("q", supabase=sb, top_k=2,
                            settings={"retrieval_time_decay_floor": 1.0})
    args = sb.best_chunks_for_articles.call_args.args
    assert args[1] == ["a", "b"]  # only the returned entries' ids
    assert len(out) == 2
    assert out[0]["passage_text"] == "passage a-0"
    assert "passage_text" not in out[1]  # no chunk row for b


def test_sparse_only_entry_gets_passage():
    sb = _passage_sb(best=[_passage_row("s", 0.9)],
                     sparse=[{"id": "s", "title": "T-s", "summary": "teaser"}])
    with _embeddings_ok():
        out = hybrid_search("q", supabase=sb, settings={"retrieval_time_decay_floor": 1.0})
    assert out[0]["_retrieval"] == "sparse"
    assert out[0]["passage_text"] == "passage s-0"


def test_no_embeddings_skips_attachment():
    sb = _passage_sb(best=[_passage_row("s", 0.9)],
                     sparse=[{"id": "s", "title": "T-s", "summary": "teaser"}])
    with _no_embeddings():
        out = hybrid_search("q", supabase=sb)
    sb.best_chunks_for_articles.assert_not_called()
    assert len(out) == 1 and "passage_text" not in out[0]


def test_rrf_fuse_is_passage_agnostic():
    # Fusion never carries passage fields — attachment happens after ranking.
    sparse = [{"id": "x", "title": "X", "summary": "teaser"}]
    dense = [_passage_row("x", 0.9)]
    fused = rrf_fuse(sparse, dense, k=60)
    assert len(fused) == 1
    assert fused[0]["_rrf_score"] == pytest.approx(2.0 / 61)
    assert "passage_text" not in fused[0]
    assert "chunk_id" not in fused[0]


def test_rrf_sparse_only_has_no_passage():
    fused = rrf_fuse([{"id": "s", "title": "T", "summary": "S"}], [], k=60)
    assert "passage_text" not in fused[0]


def test_passage_settings_defaults():
    from config.settings import get_retrieval_settings
    s = get_retrieval_settings()
    assert s["passage_retrieval_enabled"] is True
    assert "retrieval_passage_candidates" not in s  # dropped with the global-scan leg


def test_normalise_article_carries_passage_keys():
    from core.sage_agent import _normalise_article
    out = _normalise_article(_passage_row("a", 0.9))
    assert out["passage_text"] == "passage a-0"
    assert out["chunk_id"] == "c-a-0"
    assert out["start_char"] == 0
    assert out["chunk_index"] == 0
    assert out["_date"] == "2026-11-28"  # published_at wins over run_date


def test_match_article_chunks_client_params_and_degradation():
    sb = SupabaseManager.__new__(SupabaseManager)
    sb.available = True
    sb.client = MagicMock()
    rows = [_passage_row("a", 0.9)]
    sb.client.rpc.return_value.execute.return_value.data = rows
    out = sb.match_article_chunks([0.0] * 768, match_count=20,
                                  date_from="2026-08-01", theme_filter="Th")
    assert out == rows
    name, params = sb.client.rpc.call_args.args
    assert name == "match_article_chunks"
    assert params["match_count"] == 20
    assert params["date_from"] == "2026-08-01"
    assert params["theme_filter"] == "Th"
    assert "date_to" not in params  # unset bounds are not sent
    # RPC failure → None (caller degrades to the article-level leg).
    sb.client.rpc.side_effect = RuntimeError("missing function")
    assert sb.match_article_chunks([0.0] * 768) is None
    # Unavailable / empty embedding → None without touching the client.
    sb.available = False
    assert sb.match_article_chunks([0.0] * 768) is None


def test_best_chunks_for_articles_client_params_and_degradation():
    sb = SupabaseManager.__new__(SupabaseManager)
    sb.available = True
    sb.client = MagicMock()
    rows = [_passage_row("a", 0.9)]
    sb.client.rpc.return_value.execute.return_value.data = rows
    out = sb.best_chunks_for_articles([0.0] * 768, ["a", "b"])
    assert out == rows
    name, params = sb.client.rpc.call_args.args
    assert name == "best_chunks_for_articles"
    assert params["article_ids"] == ["a", "b"]
    assert params["query_embedding"] == [0.0] * 768
    # RPC failure → None (caller skips attachment; ranking already final).
    sb.client.rpc.side_effect = RuntimeError("missing function")
    assert sb.best_chunks_for_articles([0.0] * 768, ["a"]) is None
    # Unavailable / empty embedding / empty ids → None without a client call.
    sb.client.rpc.reset_mock()
    sb.client.rpc.side_effect = None
    sb.available = False
    assert sb.best_chunks_for_articles([0.0] * 768, ["a"]) is None
    sb.available = True
    assert sb.best_chunks_for_articles([], ["a"]) is None
    assert sb.best_chunks_for_articles([0.0] * 768, []) is None
    sb.client.rpc.assert_not_called()
