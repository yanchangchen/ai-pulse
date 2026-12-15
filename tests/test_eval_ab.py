"""Tests for core/eval_ab.py (Phase 11.1 paired A/B harness).

All offline: arms are plain callables; Supabase is never touched unless a
test explicitly passes a mock manager.
"""
import math
from unittest.mock import MagicMock, patch

import pytest

from core.eval_ab import (
    DETECTION_MIN,
    FALSE_POSITIVE_MAX,
    analyze,
    bootstrap_ci,
    run_ab,
    run_selfcheck,
    snapshot,
)


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------

def test_bootstrap_ci_includes_zero_for_centered_diffs():
    diffs = [-0.1, 0.1, -0.05, 0.05, -0.02, 0.02]
    lo, hi = bootstrap_ci(diffs, iterations=2000, seed=1)
    assert lo < 0 < hi


def test_bootstrap_ci_excludes_zero_for_consistent_improvement():
    lo, hi = bootstrap_ci([0.1] * 20, iterations=2000, seed=1)
    assert math.isclose(lo, 0.1) and math.isclose(hi, 0.1)


def test_bootstrap_ci_handles_empty_and_single():
    assert bootstrap_ci([]) == (None, None)
    assert bootstrap_ci([0.3]) == (0.3, 0.3)


def test_analyze_improvement_verdict_and_rates():
    rows = [
        {"id": "a", "a_mean": 0.5, "b_mean": 0.7},
        {"id": "b", "a_mean": 0.6, "b_mean": 0.8},
        {"id": "c", "a_mean": 0.5, "b_mean": 0.6},
        {"id": "d", "a_mean": 0.4, "b_mean": 0.5},
    ]
    out = analyze(rows, iterations=500)
    assert out["n_paired"] == 4
    assert out["improvement"] is True and out["regression"] is False
    assert out["verdict"] == "b_improved"
    assert out["wins"] == 4 and out["win_rate"] == 1.0
    assert out["mean_delta"] > 0


def test_analyze_regression_verdict():
    rows = [{"id": str(i), "a_mean": 0.8, "b_mean": 0.6} for i in range(10)]
    out = analyze(rows, iterations=500)
    assert out["regression"] is True
    assert out["verdict"] == "b_regressed"


def test_analyze_no_detectable_difference_and_ties():
    rows = [{"id": str(i), "a_mean": 0.7, "b_mean": 0.7} for i in range(6)]
    rows += [{"id": "x", "a_mean": 0.6, "b_mean": 0.7},
             {"id": "y", "a_mean": 0.6, "b_mean": 0.5}]
    out = analyze(rows, iterations=1000)
    assert out["verdict"] == "no_detectable_difference"
    assert out["ties"] == 6


def test_analyze_excludes_missing_rows_never_zeroes():
    rows = [
        {"id": "a", "a_mean": 0.5, "b_mean": 0.7},
        {"id": "b", "a_mean": None, "b_mean": 0.7},
        {"id": "c", "a_mean": 0.5, "b_mean": None},
    ]
    out = analyze(rows, iterations=200)
    assert out["n_paired"] == 1
    assert out["n_excluded"] == 2
    assert out["mean_a"] == 0.5 and out["mean_b"] == 0.7


# ---------------------------------------------------------------------------
# Runner pairing / replicates / order swaps
# ---------------------------------------------------------------------------

def _arm(name, fn):
    return {"name": name, "run": lambda q, seed: fn(q, seed), "extract": lambda v: v}


def test_run_ab_averages_replicates_per_question():
    calls = []

    def a(q, seed):
        calls.append(("a", q["id"], seed))
        return 0.5

    def b(q, seed):
        calls.append(("b", q["id"], seed))
        return 0.8

    out = run_ab(_arm("A", a), _arm("B", b),
                 [{"id": "q1", "question": "Q1"}, {"id": "q2", "question": "Q2"}],
                 seeds=3, iterations=200, quiet=True)
    assert out["ran"] is True
    assert out["n_paired"] == 2
    assert out["mean_a"] == pytest.approx(0.5)
    assert out["mean_b"] == pytest.approx(0.8)
    assert out["per_question"][0]["a_reps"] == 3
    # 2 questions x 2 arms x 3 seeds.
    assert len(calls) == 12
    # Order alternates by seed: seed 0 A-first, seed 1 B-first.
    first = [c for c in calls if c[1] == "q1" and c[2] == 1]
    assert [c[0] for c in first] == ["b", "a"]


def test_run_ab_records_arm_detail():
    arm_a = {
        "name": "A", "run": lambda q, s: {"v": 0.5, "x": 1},
        "extract": lambda r: r["v"], "detail": lambda r: {"x": r["x"]},
    }
    out = run_ab(arm_a, _arm("B", lambda q, s: 0.6),
                 [{"id": "q1", "question": "Q1"}], seeds=1,
                 iterations=100, quiet=True)
    row = out["per_question"][0]
    assert row["a_detail"] == {"x": 1}
    assert row["b_detail"] is None


def test_run_ab_excludes_failed_replicates_not_zeroes():
    def a(q, seed):
        if seed == 2:
            raise RuntimeError("provider down")
        return 0.6

    def b(q, seed):
        return 0.7

    out = run_ab(_arm("A", a), _arm("B", b), [{"id": "q1", "question": "Q1"}],
                 seeds=3, iterations=100, quiet=True)
    row = out["per_question"][0]
    assert row["a_reps"] == 2 and row["a_mean"] == 0.6
    assert len(row["a_errors"]) == 1
    assert out["n_paired"] == 1


def test_run_ab_excludes_question_when_an_arm_has_no_replicates():
    def a(q, seed):
        return None

    out = run_ab(_arm("A", a), _arm("B", lambda q, s: 0.7),
                 [{"id": "q1", "question": "Q1"}], seeds=1,
                 iterations=100, quiet=True)
    assert out["n_paired"] == 0
    assert out["verdict"] == "insufficient_data"


# ---------------------------------------------------------------------------
# Self-check: A/A false positives + injected degradation power
# ---------------------------------------------------------------------------

def _base(n=64, value=0.7):
    return [value] * n


def test_selfcheck_passes_on_low_noise():
    out = run_selfcheck(trials=20, aa_trials=30, noise=0.01, reps=3, iterations=500,
                        base_scores=_base(), quiet=True)
    assert out["false_positive_ok"] is True
    assert out["detection_ok"] is True
    assert out["gate_passed"] is True
    assert out["false_positive_rate"] < FALSE_POSITIVE_MAX
    assert out["detection_power"] >= DETECTION_MIN


def test_selfcheck_detects_underpowered_setup():
    # Huge metric noise at 5% degradation: the harness must report low
    # power rather than claiming detection.
    out = run_selfcheck(trials=20, aa_trials=30, noise=0.35, reps=1, iterations=500,
                        base_scores=_base(), quiet=True)
    assert out["detection_power"] < DETECTION_MIN
    assert out["detection_ok"] is False
    assert out["gate_passed"] is False


def test_selfcheck_uses_synthetic_baseline_when_unavailable():
    manager = MagicMock()
    manager.is_available.return_value = False
    out = run_selfcheck(trials=6, aa_trials=10, noise=0.01, iterations=200,
                        manager=manager, quiet=True)
    assert out["base_source"] == "synthetic"
    assert out["n_base_questions"] == 64
    manager.upsert_app_setting.assert_not_called()


def test_snapshot_writes_only_when_available():
    manager = MagicMock()
    manager.is_available.return_value = True
    snapshot({"ran": True}, manager=manager)
    manager.upsert_app_setting.assert_called_once()
    manager2 = MagicMock()
    manager2.is_available.return_value = False
    snapshot({"ran": True}, manager=manager2)
    manager2.upsert_app_setting.assert_not_called()


def test_snapshot_never_raises_on_write_failure():
    manager = MagicMock()
    manager.is_available.return_value = True
    manager.upsert_app_setting.side_effect = RuntimeError("db down")
    with patch("core.eval_ab.logger"):
        snapshot({"ran": True}, manager=manager)  # must not raise