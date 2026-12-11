"""Phase 10.4 — passage retrieval eval tests (offline).

Covers: metric math (nDCG/MRR/Recall), copy-aware gold families, strict
attached-passage scoring vs scan scoring, unanswerable exclusion + focal
diagnostic, summarize aggregation, runner arms/snapshot/degradation, gate
target logic, and the curated set's structural integrity.
"""
import json
import math
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from core.retrieval_eval_10_4 import (
    K, NDCG_INITIAL_TARGET, PASSAGE_RECALL_INITIAL_TARGET, REGRESSION_EPS,
    SET_ID, _dcg, _mrr, _ndcg, load_questions, run_eval, run_gate,
    score_question, summarize,
)
from core.supabase_client import SupabaseManager


def _q(a_fams=None, c_fams=None, stratum="entity", keywords=None):
    return {
        "id": "x01", "question": "test question", "stratum": stratum,
        "gold_article_families": a_fams or [],
        "gold_chunk_families": c_fams or [],
        "gold_articles": [a for f in (a_fams or []) for a in f],
        "gold_chunks": [c for f in (c_fams or []) for c in f],
        "expected_keywords": keywords or [],
    }


def _r(aid, cid=None):
    row = {"article_id": aid}
    if cid:
        row["chunk_id"] = cid
    return row


# ---------------------------------------------------------------------------
# metric math
# ---------------------------------------------------------------------------

def test_dcg_known_values():
    assert _dcg([1, 0, 1]) == pytest.approx(1 + 1 / math.log2(4))
    assert _dcg([]) == 0.0


def test_ndcg_perfect_and_imperfect():
    assert _ndcg([1, 1, 0], 2) == 1.0  # both gold in top-2, ideal order
    assert _ndcg([0, 1, 0], 1) == pytest.approx(1 / math.log2(3))
    assert _ndcg([0, 0], 1) == 0.0
    assert _ndcg([1], 0) == 0.0  # no gold → ideal 0 → defined 0


def test_mrr():
    assert _mrr([0, 1, 1]) == 0.5
    assert _mrr([1]) == 1.0
    assert _mrr([0, 0]) == 0.0


# ---------------------------------------------------------------------------
# score_question
# ---------------------------------------------------------------------------

def test_article_recall_copy_family_counts_once():
    q = _q(a_fams=[["a1", "a2"]])  # two copies, one family
    row = score_question(q, [_r("a1"), _r("a2"), _r("b")], "hybrid")
    assert row["article_recall"] == 1.0
    assert row["article_mrr"] == 1.0


def test_article_recall_multi_hop_partial():
    q = _q(a_fams=[["a"], ["b"]])
    row = score_question(q, [_r("a"), _r("c")], "hybrid")
    assert row["article_recall"] == 0.5
    assert row["article_ndcg"] == pytest.approx(1 / (1 + 1 / math.log2(3)))


def test_passage_recall_strict_attached():
    q = _q(a_fams=[["a"]], c_fams=[["c1", "c1copy"]])
    # attached passage is the gold one (either copy) → found
    row = score_question(q, [_r("a", "c1copy")], "hybrid")
    assert row["passage_recall"] == 1.0
    # article found but a DIFFERENT passage attached → strict miss
    row = score_question(q, [_r("a", "other")], "hybrid")
    assert row["passage_recall"] == 0.0
    assert row["article_recall"] == 1.0
    # no passage attached at all → miss
    row = score_question(q, [_r("a")], "hybrid")
    assert row["passage_recall"] == 0.0


def test_passage_scan_scores_retrieved_chunks():
    q = _q(a_fams=[["a"]], c_fams=[["c1"]])
    row = score_question(q, [_r("a", "c1"), _r("b", "c2")], "passage-scan")
    assert row["passage_recall"] == 1.0
    assert row["passage_mrr"] == 1.0
    assert row["passage_ndcg"] == 1.0


def test_no_gold_chunks_means_no_passage_metrics():
    q = _q(a_fams=[["a"]])
    row = score_question(q, [_r("a", "c1")], "hybrid")
    assert "passage_recall" not in row
    assert row["article_recall"] == 1.0


def test_unanswerable_excluded_with_focal_diagnostic():
    q = _q(keywords=["grok 5"])
    q["stratum"] = "unanswerable"
    results = [{"article_id": "a", "title": "Grok 5 rumours", "summary": ""},
               {"article_id": "b", "title": "other", "chunk_text": "nothing"}]
    row = score_question(q, results, "hybrid")
    assert row["unanswerable"] is True
    assert row["top10_focal_hits"] == 1
    assert "article_recall" not in row


def test_empty_results_score_zero():
    q = _q(a_fams=[["a"]], c_fams=[["c"]])
    row = score_question(q, [], "hybrid")
    assert row["article_recall"] == 0.0
    assert row["passage_recall"] == 0.0
    assert row["article_mrr"] == 0.0


def test_copies_do_not_inflate_ndcg():
    q = _q(a_fams=[["a1", "a2", "a3"]])
    row = score_question(q, [_r("a1"), _r("a2"), _r("a3")], "hybrid")
    assert row["article_recall"] == 1.0
    assert row["article_ndcg"] == 1.0  # one family, first hit rank 1 — not 3 rels
    assert row["article_mrr"] == 1.0


def test_equivalent_chunks_do_not_inflate_passage_ndcg():
    q = _q(a_fams=[["a"]], c_fams=[["c1", "c2"]])
    row = score_question(q, [_r("a", "c1"), _r("a", "c2")], "passage-scan")
    assert row["passage_recall"] == 1.0
    assert row["passage_ndcg"] == 1.0


def test_scan_rpc_failure_excluded_not_zero():
    sb = _sb()
    sb.match_article_chunks.return_value = None  # RPC missing/timeout
    qs = [_q(a_fams=[["a"]], c_fams=[["c"]])]
    with patch("core.retrieval_eval_10_4.load_questions", return_value=qs), \
         patch("core.supabase_client.get_supabase_manager", return_value=sb), \
         patch("core.embedding.embed_texts", return_value=([[0.0] * 768], "m")), \
         patch("core.retrieval_eval_10_4.time.sleep"):
        res = run_eval("passage-scan", quiet=True)
    s = res["arms"]["passage-scan"]
    row = s["per_question"][0]
    assert row["error"] == "rpc"
    assert s["n_scored"] == 0  # excluded, never averaged as zero
    assert sb.match_article_chunks.call_count == 2  # one retry


def test_only_first_k_results_scored():
    q = _q(a_fams=[["a"]])
    results = [_r(f"n{i}") for i in range(K)] + [_r("a")]
    row = score_question(q, results, "hybrid")
    assert row["article_recall"] == 0.0  # gold at rank 11 doesn't count


# ---------------------------------------------------------------------------
# summarize
# ---------------------------------------------------------------------------

def test_summarize_excludes_unanswerable_and_errors():
    rows = [
        {"id": "1", "stratum": "entity", "article_recall": 1.0, "article_ndcg": 1.0,
         "article_mrr": 1.0, "passage_recall": 1.0, "passage_ndcg": 1.0,
         "passage_mrr": 1.0, "latency_ms": 100.0},
        {"id": "2", "stratum": "entity", "article_recall": 0.0, "article_ndcg": 0.0,
         "article_mrr": 0.0, "passage_recall": 0.0, "passage_ndcg": 0.0,
         "passage_mrr": 0.0, "latency_ms": 200.0},
        {"id": "3", "stratum": "unanswerable", "unanswerable": True,
         "top10_focal_hits": 2, "latency_ms": 50.0},
        {"id": "4", "stratum": "entity", "error": "embed", "latency_ms": 10.0},
    ]
    s = summarize(rows, "hybrid")
    assert s["n_scored"] == 2
    assert s["n_unanswerable"] == 1
    assert s["n_passage_scorable"] == 2
    assert s["article_recall"] == 0.5
    assert s["passage_recall"] == 0.5
    assert s["unanswerable_focal_hit_mean"] == 2.0
    assert s["by_stratum"]["entity"]["n"] == 2
    assert s["latency_mean_ms"] == pytest.approx(90.0)


def test_summarize_passage_subset_only():
    rows = [
        {"id": "1", "stratum": "entity", "article_recall": 1.0, "article_ndcg": 1.0,
         "article_mrr": 1.0, "passage_recall": 0.0, "passage_ndcg": 0.0,
         "passage_mrr": 0.0, "latency_ms": 1.0},
        {"id": "2", "stratum": "entity", "article_recall": 1.0, "article_ndcg": 1.0,
         "article_mrr": 1.0, "latency_ms": 1.0},  # article-only gold
    ]
    s = summarize(rows, "hybrid")
    assert s["n_passage_scorable"] == 1
    assert s["passage_recall"] == 0.0  # not diluted by the article-only row
    assert s["article_recall"] == 1.0


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

def _sb():
    sb = MagicMock(spec=SupabaseManager)
    sb.is_available.return_value = True
    return sb


def test_run_eval_hybrid_arm_snapshots():
    sb = _sb()
    qs = [_q(a_fams=[["a"]], c_fams=[["c"]])]
    with patch("core.retrieval_eval_10_4.load_questions", return_value=qs), \
         patch("core.supabase_client.get_supabase_manager", return_value=sb), \
         patch("core.retrieval.hybrid_search", return_value=[_r("a", "c")]) as hs:
        res = run_eval("hybrid", quiet=True)
    assert res["ran"] is True
    s = res["arms"]["hybrid"]
    assert s["article_recall"] == 1.0
    assert s["passage_recall"] == 1.0
    hs.assert_called_once()
    assert hs.call_args.kwargs.get("top_k") == K
    sb.upsert_app_setting.assert_called_once()
    assert sb.upsert_app_setting.call_args.args[0] == "retrieval_eval_10_4_latest"
    snap = sb.upsert_app_setting.call_args.args[1]
    # Eval Sets page compatibility fields
    assert snap["mean_recall"] == 1.0
    assert snap["n_scored"] == 1
    assert snap["per_question"][0]["recall"] == 1.0


def test_run_eval_scan_arm_uses_global_rpc():
    sb = _sb()
    sb.match_article_chunks.return_value = [_r("a", "c")]
    qs = [_q(a_fams=[["a"]], c_fams=[["c"]])]
    with patch("core.retrieval_eval_10_4.load_questions", return_value=qs), \
         patch("core.supabase_client.get_supabase_manager", return_value=sb), \
         patch("core.embedding.embed_texts", return_value=([[0.0] * 768], "m")):
        res = run_eval("passage-scan", quiet=True)
    sb.match_article_chunks.assert_called_once()
    assert sb.match_article_chunks.call_args.kwargs.get("match_count") == K
    assert res["arms"]["passage-scan"]["passage_recall"] == 1.0


def test_run_eval_scan_embed_failure_marks_error():
    sb = _sb()
    qs = [_q(a_fams=[["a"]])]
    with patch("core.retrieval_eval_10_4.load_questions", return_value=qs), \
         patch("core.supabase_client.get_supabase_manager", return_value=sb), \
         patch("core.embedding.embed_texts", return_value=([], None)):
        res = run_eval("passage-scan", quiet=True)
    row = res["arms"]["passage-scan"]["per_question"][0]
    assert row["error"] == "embed"
    assert res["arms"]["passage-scan"]["n_scored"] == 0


def test_run_eval_no_questions():
    with patch("core.retrieval_eval_10_4.load_questions", return_value=[]):
        assert run_eval("hybrid", quiet=True) == {"ran": False, "reason": "no_questions"}


def test_run_eval_supabase_unavailable():
    sb = MagicMock(spec=SupabaseManager)
    sb.is_available.return_value = False
    with patch("core.retrieval_eval_10_4.load_questions", return_value=[_q()]), \
         patch("core.supabase_client.get_supabase_manager", return_value=sb):
        assert run_eval("hybrid", quiet=True)["reason"] == "supabase_unavailable"


def test_run_eval_limit():
    sb = _sb()
    qs = [_q(a_fams=[["a"]]), _q(a_fams=[["b"]])]
    with patch("core.retrieval_eval_10_4.load_questions", return_value=qs), \
         patch("core.supabase_client.get_supabase_manager", return_value=sb), \
         patch("core.retrieval.hybrid_search", return_value=[]):
        res = run_eval("hybrid", quiet=True, limit=1)
    assert res["arms"]["hybrid"]["n_questions"] == 1


def test_hybrid_leg_guard_retries_dense_only_degradation():
    sb = _sb()
    qs = [_q(a_fams=[["a"]])]
    dense_only = [{"article_id": "z", "_retrieval": "dense"}]
    healthy = [{"article_id": "a", "_retrieval": "hybrid"}]
    with patch("core.retrieval_eval_10_4.load_questions", return_value=qs), \
         patch("core.supabase_client.get_supabase_manager", return_value=sb), \
         patch("core.retrieval_eval_10_4.time.sleep"), \
         patch("core.retrieval.hybrid_search", side_effect=[dense_only, healthy]) as hs:
        res = run_eval("hybrid", quiet=True)
    row = res["arms"]["hybrid"]["per_question"][0]
    assert hs.call_count == 2
    assert row["leg_degraded"] is False
    assert row["article_recall"] == 1.0  # retry results scored


def test_hybrid_leg_guard_flags_persistent_degradation():
    sb = _sb()
    qs = [_q(a_fams=[["a"]])]
    dense_only = [{"article_id": "z", "_retrieval": "dense"}]
    with patch("core.retrieval_eval_10_4.load_questions", return_value=qs), \
         patch("core.supabase_client.get_supabase_manager", return_value=sb), \
         patch("core.retrieval_eval_10_4.time.sleep"), \
         patch("core.retrieval.hybrid_search", return_value=dense_only):
        res = run_eval("hybrid", quiet=True)
    s = res["arms"]["hybrid"]
    assert s["per_question"][0]["leg_degraded"] is True
    assert s["n_leg_degraded"] == 1


def test_hybrid_leg_guard_skips_unanswerable():
    sb = _sb()
    qs = [_q(keywords=["grok 5"])]  # no gold → unanswerable
    dense_only = [{"article_id": "z", "_retrieval": "dense"}]
    with patch("core.retrieval_eval_10_4.load_questions", return_value=qs), \
         patch("core.supabase_client.get_supabase_manager", return_value=sb), \
         patch("core.retrieval.hybrid_search", return_value=dense_only) as hs:
        res = run_eval("hybrid", quiet=True)
    row = res["arms"]["hybrid"]["per_question"][0]
    assert hs.call_count == 1  # no retry for expected-empty retrieval
    assert "leg_degraded" not in row
    assert row["unanswerable"] is True


def test_run_eval_arm_exception_recorded_not_raised():
    sb = _sb()
    qs = [_q(a_fams=[["a"]])]
    with patch("core.retrieval_eval_10_4.load_questions", return_value=qs), \
         patch("core.supabase_client.get_supabase_manager", return_value=sb), \
         patch("core.retrieval.hybrid_search", side_effect=RuntimeError("boom")):
        res = run_eval("hybrid", quiet=True)
    row = res["arms"]["hybrid"]["per_question"][0]
    assert "boom" in row["error"]


# ---------------------------------------------------------------------------
# gate
# ---------------------------------------------------------------------------

def _gate_res(scan_recall, scan_ndcg, art_recall=0.9):
    arm = {"n_scored": 10, "article_recall": art_recall, "passage_recall": scan_recall,
           "passage_ndcg": scan_ndcg, "article_recall_passage_scorable": art_recall}
    return {"ran": True, "arms": {"hybrid": dict(arm), "passage-scan": dict(arm)}}


def _prev_snapshot(recall, ndcg, art):
    return {"arms": {"passage-scan": {"passage_recall": recall, "passage_ndcg": ndcg},
                     "hybrid": {"article_recall": art}}}


def test_gate_first_run_records_baseline():
    sb = _sb()
    sb.get_app_setting.return_value = {}
    with patch("core.retrieval_eval_10_4.run_eval",
               return_value=_gate_res(0.657, 0.547)), \
         patch("core.supabase_client.get_supabase_manager", return_value=sb):
        res = run_gate()
    assert res["gate"]["gate_passed"] is True
    assert res["gate"]["mode"] == "baseline_recorded"
    assert res["gate"]["aspirational_targets"]["passage_recall"] == PASSAGE_RECALL_INITIAL_TARGET


def test_gate_guard_passes_within_eps():
    sb = _sb()
    sb.get_app_setting.return_value = _prev_snapshot(0.657, 0.547, 0.662)
    with patch("core.retrieval_eval_10_4.run_eval",
               return_value=_gate_res(0.657 - REGRESSION_EPS, 0.547, 0.662)), \
         patch("core.supabase_client.get_supabase_manager", return_value=sb):
        res = run_gate()
    assert res["gate"]["mode"] == "regression_guard"
    assert res["gate"]["gate_passed"] is True


def test_gate_guard_fails_on_passage_recall_regression():
    sb = _sb()
    sb.get_app_setting.return_value = _prev_snapshot(0.657, 0.547, 0.662)
    with patch("core.retrieval_eval_10_4.run_eval",
               return_value=_gate_res(0.657 - REGRESSION_EPS - 0.01, 0.547, 0.662)), \
         patch("core.supabase_client.get_supabase_manager", return_value=sb):
        res = run_gate()
    assert res["gate"]["gate_passed"] is False
    assert res["gate"]["recall_ok"] is False
    assert res["gate"]["ndcg_ok"] is True


def test_gate_guard_fails_on_hybrid_article_regression():
    sb = _sb()
    sb.get_app_setting.return_value = _prev_snapshot(0.657, 0.547, 0.662)
    with patch("core.retrieval_eval_10_4.run_eval",
               return_value=_gate_res(0.657, 0.547, art_recall=0.60)), \
         patch("core.supabase_client.get_supabase_manager", return_value=sb):
        res = run_gate()
    assert res["gate"]["gate_passed"] is False
    assert res["gate"]["article_ok"] is False


def test_gate_not_ran_propagates():
    sb = _sb()
    sb.get_app_setting.return_value = {}
    with patch("core.retrieval_eval_10_4.run_eval",
               return_value={"ran": False, "reason": "supabase_unavailable"}), \
         patch("core.supabase_client.get_supabase_manager", return_value=sb):
        assert run_gate()["ran"] is False


# ---------------------------------------------------------------------------
# curated set integrity
# ---------------------------------------------------------------------------

def test_curated_set_loads_via_registry():
    qs = load_questions()
    assert len(qs) == 88
    strata = {q["stratum"] for q in qs}
    assert strata == {"entity", "conceptual", "temporal", "multi-hop", "unanswerable"}


def test_curated_set_gold_consistency():
    qs = load_questions()
    for q in qs:
        ga = set(q["gold_articles"])
        gc = set(q["gold_chunks"])
        # families partition the gold lists
        assert {a for f in q["gold_article_families"] for a in f} == ga
        assert {c for f in q["gold_chunk_families"] for c in f} == gc
        if q["stratum"] == "unanswerable":
            assert not ga and not gc, q["id"]
        else:
            assert ga, q["id"]
        # passage-scorable questions carry a span or keywords
        if gc:
            assert q.get("expected_keywords") or q.get("answer_span"), q["id"]


def test_curated_set_discoverable_by_eval_sets():
    from core.eval_sets import load_eval_set
    s = load_eval_set(SET_ID)
    assert s and s["results_key"] == "retrieval_eval_10_4_latest"
    assert s["runner"] == "python -m core.retrieval_eval_10_4"