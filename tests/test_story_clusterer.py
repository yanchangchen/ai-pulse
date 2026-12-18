"""Phase 12.1 — story clustering tests (offline; Supabase stubbed per conftest).

Covers the incremental assignment contract, the pure recluster merge planner
(stable id mapping), the recluster runner's degradation paths, the reversible
merge wrappers, the pair-eval metrics/sheet workflow, and the settings knobs.
"""
import json
from unittest.mock import MagicMock

import pytest

import core.story_clusterer as sc
import core.story_eval as se
from core.supabase_client import SupabaseManager


SETTINGS = {
    "story_clustering_enabled": True,
    "story_match_threshold": 0.78,
    "story_match_window_hours": 72,
    "story_max_span_days": 14,
    "story_max_per_source": 10,
    "story_max_articles": 100,
    "story_assign_limit": 300,
    "story_recluster_enabled": True,
    "story_recluster_interval_hours": 24,
    "story_recluster_window_days": 14,
    "story_recluster_min_cluster_size": 2,
    "story_recluster_min_samples": 2,
}


def _patch_settings(monkeypatch, overrides=None):
    settings = dict(SETTINGS)
    settings.update(overrides or {})
    monkeypatch.setattr("config.settings.get_story_settings", lambda: settings)


def _manager(rows=None):
    m = MagicMock()
    m.is_available.return_value = True
    m.get_unassigned_articles.return_value = rows or []
    m.match_story_for_article.return_value = None
    m.attach_article_to_story.return_value = True
    m.create_story_from_article.return_value = "new-story"
    return m


def _row(aid="a1", run_date="2026-12-01", embedding=None):
    return {
        "article_id": aid,
        "run_date": run_date,
        "title": f"Title {aid}",
        "summary": "sum",
        "theme_name": "T",
        "source_name": "S",
        "embedding": embedding or [1.0, 0.0, 0.0],
    }


# ---------------------------------------------------------------------------
# Incremental assignment
# ---------------------------------------------------------------------------

def test_assign_match_joins_existing_story(monkeypatch):
    _patch_settings(monkeypatch)
    m = _manager([_row()])
    m.match_story_for_article.return_value = {"story_id": "s1", "similarity": 0.9}
    stats = sc.assign_unassigned_articles(manager=m)
    m.attach_article_to_story.assert_called_once_with("s1", "a1")
    m.create_story_from_article.assert_not_called()
    assert stats == {"processed": 1, "assigned": 1, "created": 0}


def test_assign_no_match_founds_new_story(monkeypatch):
    _patch_settings(monkeypatch)
    m = _manager([_row()])
    stats = sc.assign_unassigned_articles(manager=m)
    m.create_story_from_article.assert_called_once_with("a1")
    m.attach_article_to_story.assert_not_called()
    assert stats == {"processed": 1, "assigned": 0, "created": 1}


def test_assign_passes_threshold_and_window(monkeypatch):
    _patch_settings(monkeypatch, {"story_match_threshold": 0.85,
                                  "story_match_window_hours": 48})
    m = _manager([_row()])
    sc.assign_unassigned_articles(manager=m)
    kwargs = m.match_story_for_article.call_args.kwargs
    assert kwargs["min_similarity"] == 0.85
    assert kwargs["window_hours"] == 48


def test_assign_passes_anti_runaway_guards(monkeypatch):
    _patch_settings(monkeypatch, {"story_max_span_days": 10,
                                  "story_max_per_source": 5})
    m = _manager([_row()])
    sc.assign_unassigned_articles(manager=m)
    kwargs = m.match_story_for_article.call_args.kwargs
    assert kwargs["source_name"] == "S"
    assert kwargs["max_span_days"] == 10
    assert kwargs["max_per_source"] == 5


def test_assign_kill_switch(monkeypatch):
    _patch_settings(monkeypatch, {"story_clustering_enabled": False})
    m = _manager([_row()])
    stats = sc.assign_unassigned_articles(manager=m)
    assert stats == {"processed": 0, "assigned": 0, "created": 0}
    m.get_unassigned_articles.assert_not_called()


def test_assign_unavailable_manager(monkeypatch):
    _patch_settings(monkeypatch)
    m = MagicMock()
    m.is_available.return_value = False
    stats = sc.assign_unassigned_articles(manager=m)
    assert stats["processed"] == 0
    m.get_unassigned_articles.assert_not_called()


def test_assign_dry_run_writes_nothing(monkeypatch):
    _patch_settings(monkeypatch)
    m = _manager([_row("a1"), _row("a2")])
    m.match_story_for_article.side_effect = [{"story_id": "s1"}, None]
    stats = sc.assign_unassigned_articles(manager=m, dry_run=True)
    assert stats == {"processed": 2, "assigned": 1, "created": 1}
    m.attach_article_to_story.assert_not_called()
    m.create_story_from_article.assert_not_called()


def test_assign_failed_attach_not_counted(monkeypatch):
    _patch_settings(monkeypatch)
    m = _manager([_row()])
    m.match_story_for_article.return_value = {"story_id": "s1"}
    m.attach_article_to_story.return_value = False
    stats = sc.assign_unassigned_articles(manager=m)
    assert stats["assigned"] == 0


def test_backfill_drains_until_empty(monkeypatch):
    _patch_settings(monkeypatch)
    m = _manager()
    m.get_unassigned_articles.side_effect = [
        [_row("a1"), _row("a2")], [_row("a3")], [],
    ]
    totals = sc.backfill_stories(batch_size=2, manager=m)
    assert totals["processed"] == 3
    assert totals["created"] == 3


def test_backfill_stops_when_no_writes_land(monkeypatch):
    _patch_settings(monkeypatch)
    m = _manager()
    m.get_unassigned_articles.return_value = [_row("a1")]
    m.create_story_from_article.return_value = None  # persistent write failure
    totals = sc.backfill_stories(batch_size=1, manager=m)
    assert totals["processed"] == 1
    assert totals["created"] == 0
    assert m.get_unassigned_articles.call_count == 1  # no spin


def test_backfill_dry_run_single_pass(monkeypatch):
    _patch_settings(monkeypatch)
    m = _manager()
    m.get_unassigned_articles.return_value = [_row("a1"), _row("a2")]
    totals = sc.backfill_stories(batch_size=2, dry_run=True, manager=m)
    assert totals["processed"] == 2
    assert m.get_unassigned_articles.call_count == 1


def test_backfill_total_limit(monkeypatch):
    _patch_settings(monkeypatch)
    m = _manager()
    m.get_unassigned_articles.side_effect = [
        [_row("a1"), _row("a2")], [_row("a3")],
    ]
    totals = sc.backfill_stories(total_limit=2, batch_size=2, manager=m)
    assert totals["processed"] == 2


# ---------------------------------------------------------------------------
# Pure recluster planner — stable id mapping
# ---------------------------------------------------------------------------

def _wrow(aid, sid, run_date="2026-12-01"):
    return {"article_id": aid, "story_id": sid, "run_date": run_date}


def test_plan_merges_smaller_into_dominant():
    rows = [_wrow("a1", "A"), _wrow("a2", "A"), _wrow("a3", "A"),
            _wrow("b1", "B")]
    labels = [0, 0, 0, 0]
    plans = sc.plan_recluster_merges(rows, labels)
    assert plans == [{"source": "B", "target": "A", "origin": "recluster",
                      "source_articles": 1, "target_articles": 3}]


def test_plan_dominance_tie_earliest_date_then_id():
    rows = [_wrow("a1", "A", "2026-12-05"), _wrow("b1", "B", "2026-12-01")]
    plans = sc.plan_recluster_merges(rows, [0, 0])
    assert plans[0]["target"] == "B"  # earlier run_date wins the tie
    rows2 = [_wrow("a1", "A"), _wrow("b1", "B")]
    plans2 = sc.plan_recluster_merges(rows2, [0, 0])
    assert plans2[0]["target"] == "A"  # same date -> lexicographic id


def test_plan_ignores_noise_and_unassigned():
    rows = [_wrow("a1", "A"), _wrow("b1", "B"),
            _wrow("n1", None), _wrow("x1", "C")]
    labels = [0, 0, 0, -1]
    plans = sc.plan_recluster_merges(rows, labels)
    assert len(plans) == 1
    assert {plans[0]["source"], plans[0]["target"]} == {"A", "B"}


def test_plan_single_story_cluster_no_merge():
    rows = [_wrow("a1", "A"), _wrow("a2", "A")]
    assert sc.plan_recluster_merges(rows, [0, 0]) == []


def test_plan_chain_unions_groups():
    # A-B co-cluster in 0, B-C co-cluster in 1 -> one group {A,B,C}.
    rows = [_wrow("a1", "A"), _wrow("a2", "A"),
            _wrow("b1", "B"), _wrow("c1", "C")]
    labels = [0, 0, 0, 1]
    rows[3]["run_date"] = "2026-12-02"
    # cluster 1 must contain B too for the chain: add a B member there.
    rows.append(_wrow("b2", "B"))
    labels.append(1)
    plans = sc.plan_recluster_merges(rows, labels)
    assert len(plans) == 2
    assert all(p["target"] == "A" for p in plans)
    assert {p["source"] for p in plans} == {"B", "C"}


def test_plan_parallel_length_required():
    with pytest.raises(ValueError):
        sc.plan_recluster_merges([_wrow("a1", "A")], [0, 0])


def test_plan_span_guard_skips_long_combined_span():
    rows = [_wrow("a1", "A"), _wrow("b1", "B")]
    meta = {
        "A": {"first_seen": "2026-11-01", "last_seen": "2026-11-10"},
        "B": {"first_seen": "2026-12-01", "last_seen": "2026-12-10"},
    }
    # Combined span Nov 1 -> Dec 10 = 39 days > 14: no merge.
    assert sc.plan_recluster_merges(rows, [0, 0], story_meta=meta,
                                    max_span_days=14) == []
    # Within the cap (Nov 1 -> Nov 10 = 9 days): merge proceeds.
    meta["B"]["first_seen"] = "2026-11-05"
    meta["B"]["last_seen"] = "2026-11-10"
    plans = sc.plan_recluster_merges(rows, [0, 0], story_meta=meta,
                                     max_span_days=14)
    assert len(plans) == 1
    # No metadata / guard disabled: unchanged behaviour.
    assert len(sc.plan_recluster_merges(rows, [0, 0])) == 1


# ---------------------------------------------------------------------------
# Repair (runaway dissolution)
# ---------------------------------------------------------------------------

def _repair_manager():
    m = _manager()
    m.get_story_violators.side_effect = [
        [{"story_id": "V1", "article_count": 500},
         {"story_id": "V2", "article_count": 130}],
        [{"story_id": "V1", "article_count": 500}],  # after unmerge, V2 healed
    ]
    m.get_story_merges.return_value = [
        {"id": "mg1", "source_story_id": "V2", "target_story_id": "V1"},
        {"id": "mg2", "source_story_id": "X", "target_story_id": "Y"},
    ]
    m.unmerge_story.return_value = True
    m.dissolve_story.return_value = True
    return m


def test_repair_unmerges_before_dissolving(monkeypatch):
    _patch_settings(monkeypatch)
    m = _repair_manager()
    result = sc.repair_runaway_stories(manager=m)
    m.unmerge_story.assert_called_once_with("mg1")  # only the violator merge
    m.dissolve_story.assert_called_once_with("V1")  # V2 healed after unmerge
    assert result["unmerged"] == 1
    assert result["dissolved"] == 1
    assert result["articles_returned"] == 500


def test_repair_dry_run_writes_nothing(monkeypatch):
    _patch_settings(monkeypatch)
    m = _repair_manager()
    result = sc.repair_runaway_stories(manager=m, dry_run=True)
    m.unmerge_story.assert_not_called()
    m.dissolve_story.assert_not_called()
    assert result["violators"] == 2
    assert result["articles_returned"] == 630


def test_repair_refused_dissolve_counted(monkeypatch):
    _patch_settings(monkeypatch)
    m = _repair_manager()
    m.dissolve_story.return_value = False
    result = sc.repair_runaway_stories(manager=m)
    assert result["refused"] == 1
    assert result["dissolved"] == 0


def test_repair_no_violators(monkeypatch):
    _patch_settings(monkeypatch)
    m = _manager()
    m.get_story_violators.return_value = []
    result = sc.repair_runaway_stories(manager=m)
    assert result["violators"] == 0
    m.get_story_merges.assert_not_called()


def test_filter_plans_by_source_cap():
    plans = [{"source": "B", "target": "A"}, {"source": "C", "target": "A"}]
    pairs = (
        [{"story_id": "A", "source_name": "S"}] * 8
        + [{"story_id": "B", "source_name": "S"}] * 5   # combined 13 > 10
        + [{"story_id": "C", "source_name": "T"}] * 2   # combined 2 <= 10
    )
    kept = sc.filter_plans_by_source_cap(plans, pairs, 10)
    assert kept == [{"source": "C", "target": "A"}]
    assert sc.filter_plans_by_source_cap(plans, pairs, 0) == plans  # disabled


def test_recluster_source_cap_blocks_merge(monkeypatch):
    _patch_settings(monkeypatch)
    m = _recluster_manager()
    monkeypatch.setattr(sc, "_fit_hdbscan", lambda *a, **k: [0, 0, 0])
    m.get_story_source_pairs.return_value = (
        [{"story_id": "A", "source_name": "S"}] * 8
        + [{"story_id": "B", "source_name": "S"}] * 5
    )
    result = sc.recluster_stories(manager=m)
    assert result["planned"] == 0
    m.merge_stories.assert_not_called()


# ---------------------------------------------------------------------------
# Recluster runner
# ---------------------------------------------------------------------------

def test_recluster_disabled(monkeypatch):
    _patch_settings(monkeypatch, {"story_recluster_enabled": False})
    m = _manager()
    assert sc.recluster_stories(manager=m)["skipped"] == "disabled"


def test_recluster_unavailable(monkeypatch):
    _patch_settings(monkeypatch)
    m = MagicMock()
    m.is_available.return_value = False
    assert sc.recluster_stories(manager=m)["skipped"] == "supabase_unavailable"


def test_recluster_too_few_articles(monkeypatch):
    _patch_settings(monkeypatch)
    m = _manager()
    m.get_story_window_articles.return_value = [_row()]
    assert sc.recluster_stories(manager=m)["skipped"] == "too_few_articles"


def test_recluster_sklearn_missing(monkeypatch):
    _patch_settings(monkeypatch)
    m = _manager()
    m.get_story_window_articles.return_value = [_row("a1"), _row("a2")]
    monkeypatch.setattr(sc, "_fit_hdbscan", lambda *a, **k: None)
    assert sc.recluster_stories(manager=m)["skipped"] == "scikit_learn_missing"


def _recluster_manager():
    m = _manager()
    m.get_story_window_articles.return_value = [
        dict(_row("a1"), story_id="A"), dict(_row("a2"), story_id="A"),
        dict(_row("b1"), story_id="B"),
    ]
    m.merge_stories.return_value = "merge-1"
    return m


def test_recluster_dry_run_plans_without_applying(monkeypatch):
    _patch_settings(monkeypatch)
    m = _recluster_manager()
    monkeypatch.setattr(sc, "_fit_hdbscan", lambda *a, **k: [0, 0, 0])
    result = sc.recluster_stories(manager=m, dry_run=True)
    assert result["planned"] == 1
    assert result["applied"] == 0
    m.merge_stories.assert_not_called()


def test_recluster_applies_merges_with_origin(monkeypatch):
    _patch_settings(monkeypatch)
    m = _recluster_manager()
    monkeypatch.setattr(sc, "_fit_hdbscan", lambda *a, **k: [0, 0, 0])
    result = sc.recluster_stories(manager=m)
    m.merge_stories.assert_called_once_with("B", "A", origin="recluster")
    assert result["applied"] == 1
    assert result["merge_ids"] == ["merge-1"]


def test_recluster_if_due_not_due(monkeypatch):
    _patch_settings(monkeypatch)
    from datetime import datetime, timezone
    m = _manager()
    m.get_app_setting.return_value = {
        "last_run_at": datetime.now(timezone.utc).isoformat()
    }
    assert sc.recluster_if_due(manager=m)["skipped"] == "not_due"
    m.get_story_window_articles.assert_not_called()


def test_recluster_if_due_runs_and_stamps(monkeypatch):
    _patch_settings(monkeypatch)
    m = _recluster_manager()
    m.get_app_setting.return_value = None
    monkeypatch.setattr(sc, "_fit_hdbscan", lambda *a, **k: [0, 0, 0])
    result = sc.recluster_if_due(manager=m)
    assert result["applied"] == 1
    m.upsert_app_setting.assert_called_once()
    key, payload = m.upsert_app_setting.call_args.args
    assert key == sc.RECLUSTER_STATE_KEY
    assert payload["last_run_at"]
    assert "plans" not in payload["last_result"]


def test_recluster_if_due_bad_stamp_treated_as_due(monkeypatch):
    _patch_settings(monkeypatch)
    m = _recluster_manager()
    m.get_app_setting.return_value = {"last_run_at": "not-a-date"}
    monkeypatch.setattr(sc, "_fit_hdbscan", lambda *a, **k: [-1, -1, -1])
    result = sc.recluster_if_due(manager=m)
    assert "skipped" not in result


# ---------------------------------------------------------------------------
# Manager wrappers (vector coercion + RPC plumbing)
# ---------------------------------------------------------------------------

def _rpc_manager(data):
    manager = SupabaseManager()
    manager.available = True
    manager.client = MagicMock()
    manager.client.rpc.return_value.execute.return_value.data = data
    return manager


def test_coerce_vector_forms():
    assert SupabaseManager._coerce_vector("[0.1, 0.2]") == [0.1, 0.2]
    assert SupabaseManager._coerce_vector([0.1, 0.2]) == [0.1, 0.2]
    assert SupabaseManager._coerce_vector("garbage") is None
    assert SupabaseManager._coerce_vector(None) is None


def test_get_unassigned_articles_parses_vectors():
    m = _rpc_manager([
        {"article_id": "a1", "run_date": "2026-12-01", "embedding": "[1,0,0]"},
        {"article_id": "a2", "run_date": "2026-12-01", "embedding": None},
    ])
    rows = m.get_unassigned_articles()
    assert len(rows) == 1
    assert rows[0]["embedding"] == [1.0, 0.0, 0.0]


def test_match_story_rpc_params_and_none():
    m = _rpc_manager([])
    assert m.match_story_for_article([1.0], "2026-12-01") is None
    params = m.client.rpc.call_args.args[1]
    assert params["p_run_date"] == "2026-12-01"
    assert params["p_window_hours"] == 72
    assert params["p_min_similarity"] == 0.78


def test_match_story_returns_first_row():
    m = _rpc_manager([{"story_id": "s1", "similarity": 0.9}])
    assert m.match_story_for_article([1.0], "2026-12-01")["story_id"] == "s1"


def test_match_story_passes_guard_params():
    m = _rpc_manager([])
    m.match_story_for_article([1.0], "2026-12-01", source_name="Src",
                              max_span_days=10, max_per_source=5)
    params = m.client.rpc.call_args.args[1]
    assert params["p_source_name"] == "Src"
    assert params["p_max_span_days"] == 10
    assert params["p_max_per_source"] == 5


def test_violators_and_dissolve_plumbing():
    m = _rpc_manager([{"story_id": "V1", "reasons": ["span"]}])
    assert m.get_story_violators(14, 100, 10)[0]["story_id"] == "V1"
    assert m.client.rpc.call_args.args[1]["p_max_span_days"] == 14
    m2 = _rpc_manager(True)
    assert m2.dissolve_story("V1") is True
    assert m2.client.rpc.call_args.args[1]["p_story_id"] == "V1"


def test_merge_stories_passes_origin():
    m = _rpc_manager("merge-9")
    assert m.merge_stories("s", "t", origin="recluster") == "merge-9"
    assert m.client.rpc.call_args.args[1]["p_origin"] == "recluster"


def test_rpc_failure_degrades_to_none():
    m = _rpc_manager(None)
    m.client.rpc.return_value.execute.side_effect = RuntimeError("boom")
    assert m.match_story_for_article([1.0], "2026-12-01") is None
    assert m.create_story_from_article("a1") is None
    assert m.merge_stories("s", "t") is None
    assert m.unmerge_story("mg") is False
    assert m.get_unassigned_articles() == []


# ---------------------------------------------------------------------------
# Pair-eval metrics + sheet workflow
# ---------------------------------------------------------------------------

def _pair(pid, pred, gold, stratum="s"):
    return {"pair_id": pid, "predicted_same": pred, "human_label": gold,
            "stratum": stratum}


def test_metrics_confusion_and_rates():
    items = [
        _pair("1", True, True), _pair("2", True, True),
        _pair("3", True, False),                      # fp
        _pair("4", False, True),                      # fn
        _pair("5", False, False),
        _pair("6", True, None),                       # unlabelled: excluded
    ]
    m = se.compute_pair_metrics(items)
    assert (m["tp"], m["fp"], m["fn"], m["tn"]) == (2, 1, 1, 1)
    assert m["n_labelled"] == 5
    assert abs(m["precision"] - 2 / 3) < 1e-9
    assert abs(m["recall"] - 2 / 3) < 1e-9
    assert m["gate_passed"] is False  # < 100 labelled


def test_metrics_gate_passes_at_100():
    items = [_pair(str(i), True, True) for i in range(100)]
    m = se.compute_pair_metrics(items)
    assert m["precision"] == 1.0 and m["recall"] == 1.0
    assert m["gate_passed"] is True


def test_metrics_gate_blocks_on_wrong_merge():
    items = [_pair(str(i), True, i >= 20) for i in range(100)]  # precision .8
    m = se.compute_pair_metrics(items)
    assert m["gate_passed"] is False


def test_metrics_undefined_rates_are_none():
    m = se.compute_pair_metrics([_pair("1", False, False)])
    assert m["precision"] is None and m["recall"] is None
    assert m["gate_passed"] is False


def _eval_rows():
    # 6 articles, 3 stories, 2 sources; small vectors for fast cosine.
    return [
        dict(_row("a1", embedding=[1.0, 0.0]), story_id="A",
             source_name="Src1", run_date="2026-12-01"),
        dict(_row("a2", embedding=[0.98, 0.02]), story_id="A",
             source_name="Src2", run_date="2026-12-01"),
        dict(_row("b1", embedding=[0.75, 0.66]), story_id="B",
             source_name="Src1", run_date="2026-12-02"),
        dict(_row("b2", embedding=[0.72, 0.69]), story_id="B",
             source_name="Src3", run_date="2026-12-02"),
        dict(_row("c1", embedding=[0.0, 1.0]), story_id="C",
             source_name="Src2", run_date="2026-12-03"),
        dict(_row("c2", embedding=[0.02, 0.99]), story_id="C",
             source_name="Src4", run_date="2026-12-03"),
    ]


def test_build_pairs_strata_and_determinism():
    rows = _eval_rows()
    targets = {"same_story": 2, "borderline": 1, "same_source_neg": 1, "random_neg": 1}
    items = se.build_pair_items(rows, seed=7, targets=targets)
    again = se.build_pair_items(rows, seed=7, targets=targets)
    assert items == again  # deterministic
    strata = {it["stratum"] for it in items}
    assert "same_story" in strata
    for it in items:
        if it["stratum"] == "same_story":
            assert it["predicted_same"] is True
        else:
            assert it["predicted_same"] is False
    # no duplicate pairs, no identical-title pairs
    keys = [frozenset((it["article_a"]["article_id"], it["article_b"]["article_id"]))
            for it in items]
    assert len(keys) == len(set(keys))


def test_build_pairs_skips_identical_titles():
    rows = _eval_rows()
    rows[1]["title"] = rows[0]["title"]  # re-ingested copy
    items = se.build_pair_items(rows, seed=7,
                                targets={"same_story": 5, "borderline": 0,
                                         "same_source_neg": 0, "random_neg": 0})
    for it in items:
        assert it["article_a"]["title"] != it["article_b"]["title"]


def test_csv_roundtrip_blind(tmp_path):
    rows = _eval_rows()
    items = se.build_pair_items(rows, seed=7,
                                targets={"same_story": 2, "borderline": 1,
                                         "same_source_neg": 1, "random_neg": 1})
    sheet = {"questions": items}
    csv_path = tmp_path / "scores.csv"
    se.export_csv(sheet, csv_path)
    header = csv_path.read_text(encoding="utf-8-sig").splitlines()[0]
    assert "predicted_same" not in header
    assert "cosine" not in header
    assert "stratum" not in header
    # fill labels: first two yes, rest no
    lines = csv_path.read_text(encoding="utf-8-sig").splitlines()
    import csv as _csv
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        reader = list(_csv.reader(lines))
        writer = _csv.writer(f)
        writer.writerow(reader[0])
        for i, row in enumerate(reader[1:]):
            row[-1] = "yes" if i < 2 else "no"
            writer.writerow(row)
    n = se.import_csv(sheet, csv_path)
    assert n == len(items)
    assert items[0]["human_label"] is True
    assert all(isinstance(it["human_label"], bool) for it in items)


def test_sheet_json_discoverable(tmp_path):
    # The eval-set registry contract: id/name/questions with a question field.
    from core.eval_sets import _validate
    rows = _eval_rows()
    items = se.build_pair_items(rows, seed=7,
                                targets={"same_story": 1, "borderline": 0,
                                         "same_source_neg": 0, "random_neg": 0})
    sheet = {"id": se.SET_ID, "name": "Story pairs (12.1)", "questions": items}
    assert _validate(sheet, tmp_path / "story_pairs_12_1.json") is not None


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def test_story_settings_defaults_and_overlay(monkeypatch):
    import config.settings as cs
    monkeypatch.setattr(cs, "load_custom_settings", lambda: {})
    s = cs.get_story_settings()
    assert s["story_clustering_enabled"] is True
    assert s["story_match_threshold"] == 0.78
    assert s["story_match_window_hours"] == 72
    monkeypatch.setattr(cs, "load_custom_settings",
                        lambda: {"story_match_threshold": 0.9, "unrelated": 1})
    s2 = cs.get_story_settings()
    assert s2["story_match_threshold"] == 0.9
    assert "unrelated" not in s2