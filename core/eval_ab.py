"""Phase 11.1 - paired A/B evaluation harness.

Compares config A with config B on the SAME question set, R replicates
("seeds") each, paired per question.  The unit of analysis is the QUESTION:
replicates are averaged within (question, arm) before differencing, so the
bootstrap interval describes generalisation to new questions rather than
run-to-run noise alone.

Reported per run:

  * per-question means (A, B), delta, replicate counts, failures;
  * mean delta and a percentile bootstrap 95% CI (paired resampling of
    questions);
  * win / tie / loss rates;
  * verdict: B improved (CI entirely above 0), B regressed (entirely
    below 0), or no detectable difference.

Deliverable gate (ROADMAP_V2 11.1):

  * A/A: false-positive rate < 10% over N trials;
  * injected 5% degradation detected (significant, direction-correct) in
    >= 80% of 20 trials.

Presets:

  * ``fts``       runtime retrieval, FTS query mode A vs B, scored with the
                  10.4 eval's article/passage recall.  Deterministic, so the
                  default is one seed.
  * ``sage``      Sage answer arms (``tier3`` / ``legacy`` / ``deep``) with
                  optional ``get_sage_settings`` overrides, scored by the
                  chat-time faithfulness judge.  Three seeds by default
                  (repeated sampling; the gateway exposes no seed parameter,
                  so repeats measure sampling noise, not a fixed seed).
  * ``selfcheck`` pure statistical A/A + power check on recorded (or seeded
                  synthetic) per-question scores; no live services.

The delivered gate itself is ``run_selfcheck``: it exercises the SAME
``analyze`` path used by live runs.

Run manually:

    python -m core.eval_ab --preset selfcheck
    python -m core.eval_ab --preset fts --metric article_recall
    python -m core.eval_ab --preset fts --metric passage_recall
    python -m core.eval_ab --preset sage --arm-a tier3 --arm-b tier3 --seeds 1 --limit 4

Snapshots: ``app_settings.eval_ab_latest`` (A/B runs) and
``app_settings.eval_ab_selfcheck_latest`` (self-check).  Nothing here runs
at chat time.
"""
import json
import logging
import math
import random
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

RESULTS_KEY = "eval_ab_latest"
SELFCHECK_KEY = "eval_ab_selfcheck_latest"

BOOTSTRAP_ITERATIONS = 2000
BOOTSTRAP_SEED = 1729
ALPHA = 0.05
TIE_EPS = 1e-12

DEFAULT_SAGE_SEEDS = (0, 1, 2)
DEFAULT_FTS_SEEDS = (0,)
FALSE_POSITIVE_MAX = 0.10
DETECTION_MIN = 0.80
INJECTED_DEGRADATION = 0.05
DEFAULT_NOISE = 0.02
SELFCHECK_TRIALS = 20
# A/A needs more Monte Carlo trials than the 20-trial power check: with a
# true 5% false-positive rate, Binomial(20, 0.05) lands at >= 2 positives
# 26% of the time, so a 20-trial A/A "rate" cannot test the <10% bound.
# 200 trials estimate the same rate with a standard error of ~1.5%.
SELFCHECK_AA_TRIALS = 200


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------

def _mean(values: Sequence[float]) -> Optional[float]:
    vals = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    return sum(vals) / len(vals) if vals else None


def _quantile(sorted_values: Sequence[float], q: float) -> Optional[float]:
    n = len(sorted_values)
    if n == 0:
        return None
    if n == 1:
        return float(sorted_values[0])
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, n - 1)
    frac = pos - lo
    return float(sorted_values[lo]) * (1.0 - frac) + float(sorted_values[hi]) * frac


def bootstrap_ci(
    diffs: Sequence[float],
    iterations: int = BOOTSTRAP_ITERATIONS,
    alpha: float = ALPHA,
    seed: int = BOOTSTRAP_SEED,
) -> Tuple[Optional[float], Optional[float]]:
    """Percentile bootstrap CI for the mean paired difference.

    Resamples QUESTIONS with replacement (the pair is preserved), so the
    interval carries the paired design through.  Deterministic for a given
    ``seed``.
    """
    vals = [float(d) for d in diffs if d is not None and math.isfinite(float(d))]
    n = len(vals)
    if n == 0:
        return None, None
    if n == 1:
        return vals[0], vals[0]
    rng = random.Random(seed)
    means: List[float] = []
    for _ in range(max(1, int(iterations))):
        total = 0.0
        for _ in range(n):
            total += vals[rng.randrange(n)]
        means.append(total / n)
    means.sort()
    return _quantile(means, alpha / 2.0), _quantile(means, 1.0 - alpha / 2.0)


def analyze(
    rows: Sequence[Dict],
    iterations: int = BOOTSTRAP_ITERATIONS,
    alpha: float = ALPHA,
    seed: int = BOOTSTRAP_SEED,
) -> Dict:
    """Summarise paired per-question rows (each with ``a_mean``/``b_mean``).

    Excluded rows (either arm missing) never enter the means, the CI, or
    the win rate - infra failures are not zero scores.
    """
    paired = [
        r for r in rows
        if r.get("a_mean") is not None and r.get("b_mean") is not None
    ]
    diffs = [float(r["b_mean"]) - float(r["a_mean"]) for r in paired]
    mean_a = _mean([r["a_mean"] for r in paired])
    mean_b = _mean([r["b_mean"] for r in paired])
    mean_delta = _mean(diffs)
    ci_low, ci_high = bootstrap_ci(diffs, iterations=iterations, alpha=alpha, seed=seed)

    wins = sum(1 for d in diffs if d > TIE_EPS)
    losses = sum(1 for d in diffs if d < -TIE_EPS)
    ties = len(diffs) - wins - losses
    n = len(diffs)
    # A one-question run has a degenerate interval ([d, d]); never call it
    # significant.  The interval is still reported for inspection.
    interpretable = n >= 2
    improvement = bool(interpretable and ci_low is not None and ci_low > 0)
    regression = bool(interpretable and ci_high is not None and ci_high < 0)
    significant = improvement or regression
    if not interpretable:
        verdict = "insufficient_data"
    elif improvement:
        verdict = "b_improved"
    elif regression:
        verdict = "b_regressed"
    else:
        verdict = "no_detectable_difference"

    return {
        "n_paired": n,
        "n_excluded": len(rows) - n,
        "mean_a": mean_a,
        "mean_b": mean_b,
        "mean_delta": mean_delta,
        "ci_low": ci_low,
        "ci_high": ci_high,
        "alpha": alpha,
        "bootstrap_iterations": iterations,
        "significant": significant,
        "improvement": improvement,
        "regression": regression,
        "wins": wins,
        "losses": losses,
        "ties": ties,
        "win_rate": (wins / n) if n else None,
        "tie_rate": (ties / n) if n else None,
        "loss_rate": (losses / n) if n else None,
        "verdict": verdict,
    }


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def _as_seeds(seeds) -> List[int]:
    if isinstance(seeds, int):
        return list(range(max(1, seeds)))
    resolved = [int(s) for s in seeds]
    return resolved or [0]


def run_ab(
    arm_a: Dict,
    arm_b: Dict,
    questions: Sequence[Dict],
    seeds=DEFAULT_SAGE_SEEDS,
    iterations: int = BOOTSTRAP_ITERATIONS,
    alpha: float = ALPHA,
    seed: int = BOOTSTRAP_SEED,
    preset: str = "",
    swap_order: bool = True,
    quiet: bool = False,
) -> Dict:
    """Run two arms paired per question; return the analysis + rows.

    Arm contract::

        {"name": str, "run": Callable[[question, seed], Any],
         "extract": Callable[[Any], Optional[float]]}

    ``run`` may return anything ``extract`` understands (a result dict or a
    bare float).  Alternating arm order per replicate is cheap insurance
    against order-dependent effects (cache warmth, provider rate limits);
    the metrics are pointwise, so this is not a pairwise-judge bias fix.
    """
    seed_list = _as_seeds(seeds)
    rows: List[Dict] = []
    for q in questions:
        qid = str(q.get("id") or q.get("question", ""))
        reps: Dict[str, List[float]] = {"a": [], "b": []}
        errors: Dict[str, List[str]] = {"a": [], "b": []}
        details: Dict[str, Optional[Dict]] = {"a": None, "b": None}
        for seed_value in seed_list:
            order = [("a", arm_a), ("b", arm_b)]
            if swap_order and seed_value % 2 == 1:
                order.reverse()
            for tag, arm in order:
                try:
                    result = arm["run"](q, seed_value)
                    value = arm["extract"](result)
                    if value is None or not math.isfinite(float(value)):
                        errors[tag].append("no_metric")
                    else:
                        reps[tag].append(float(value))
                    if arm.get("detail"):
                        details[tag] = arm["detail"](result)
                except Exception as e:  # noqa: BLE001 - excluded, never zeroed
                    errors[tag].append(str(e)[:160])
        a_mean = _mean(reps["a"])
        b_mean = _mean(reps["b"])
        rows.append({
            "id": qid,
            "question": q.get("question", ""),
            "stratum": q.get("stratum", ""),
            "a_mean": a_mean,
            "b_mean": b_mean,
            "delta": (b_mean - a_mean) if (a_mean is not None and b_mean is not None) else None,
            "a_reps": len(reps["a"]),
            "b_reps": len(reps["b"]),
            "a_errors": errors["a"][:3],
            "b_errors": errors["b"][:3],
            "a_detail": details["a"],
            "b_detail": details["b"],
        })

    result = analyze(rows, iterations=iterations, alpha=alpha, seed=seed)
    result.update({
        "ran": True,
        "ran_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "preset": preset,
        "arm_a": arm_a.get("name", "A"),
        "arm_b": arm_b.get("name", "B"),
        "seeds": seed_list,
        "n_questions": len(questions),
        "per_question": rows,
    })

    if not quiet:
        _print_ab(result)
    return result


def _fmt(v: Optional[float], digits: int = 3) -> str:
    return f"{v:.{digits}f}" if v is not None else "  -  "


def _print_ab(result: Dict) -> None:
    print(f"\nPaired A/B [{result.get('preset') or 'run'}] "
          f"{result['arm_a']} vs {result['arm_b']} "
          f"({result['n_paired']} paired / {result['n_questions']} questions, "
          f"{len(result['seeds'])} seed(s))")
    print(f"{'id':<7} {'A':>7} {'B':>7} {'delta':>7}  question")
    for r in result["per_question"]:
        d = f"{r['delta']:+.3f}" if r.get("delta") is not None else "   -  "
        print(f"{str(r['id'])[:7]:<7} {_fmt(r.get('a_mean')):>7} "
              f"{_fmt(r.get('b_mean')):>7} {d:>7}  {r.get('question', '')[:52]}")
    print(f"\nMean: A {_fmt(result['mean_a'])} -> B {_fmt(result['mean_b'])} "
          f"(delta {_fmt(result['mean_delta'])}, "
          f"95% CI [{_fmt(result['ci_low'])}, {_fmt(result['ci_high'])}])")
    print(f"Win/tie/loss: {result['wins']}/{result['ties']}/{result['losses']} "
          f"| verdict: {result['verdict']}")


def snapshot(result: Dict, key: str = RESULTS_KEY, manager=None) -> None:
    """Persist a run to app_settings; never fatal."""
    try:
        if manager is None:
            from core.supabase_client import get_supabase_manager
            manager = get_supabase_manager()
        if manager and manager.is_available():
            manager.upsert_app_setting(key, result)
    except Exception as e:  # noqa: BLE001 - a snapshot loss must not lose the run
        logger.debug("Failed to snapshot eval_ab result: %s", e)


# ---------------------------------------------------------------------------
# Self-check: A/A false positives + injected-degradation power
# ---------------------------------------------------------------------------

def _recorded_baseline(manager=None) -> Tuple[List[float], str]:
    """Per-question baseline scores for the simulation.

    Prefers the last 10.4 retrieval snapshot (real score spread); falls
    back to a seeded synthetic vector so the check runs offline.  The
    source is reported so a reviewer can see which was used.
    """
    try:
        if manager is None:
            from core.supabase_client import get_supabase_manager
            manager = get_supabase_manager()
        snap = manager.get_app_setting("retrieval_eval_10_4_latest") if manager and manager.is_available() else None
        rows = (snap or {}).get("per_question") or []
        vals = []
        for r in rows:
            if r.get("unanswerable") or r.get("error"):
                continue
            v = r.get("recall", r.get("article_recall"))
            if isinstance(v, (int, float)) and math.isfinite(float(v)):
                vals.append(float(v))
        if len(vals) >= 10:
            return vals, "retrieval_eval_10_4"
    except Exception as e:  # noqa: BLE001
        logger.debug("No recorded baseline for self-check: %s", e)
    rng = random.Random(7)
    return [min(1.0, max(0.0, rng.gauss(0.70, 0.15))) for _ in range(64)], "synthetic"


def _simulate_trial(
    base_scores: Sequence[float],
    degradation: float,
    noise: float,
    reps: int,
    rng: random.Random,
    iterations: int,
    seed: int,
) -> Dict:
    """One simulated paired A/B trial.

    Each replicate is ``base*(1-degradation) + N(0, noise)`` for arm B and
    ``base + N(0, noise)`` for arm A; per-arm means average ``reps`` draws.
    ``degradation`` is relative to each question's score (5% of the set
    mean in expectation).
    """
    rows = []
    rep_sd = noise / math.sqrt(max(1, reps))
    for i, base in enumerate(base_scores):
        a = base + (rng.gauss(0.0, rep_sd) if rep_sd else 0.0)
        b = base * (1.0 - degradation) + (rng.gauss(0.0, rep_sd) if rep_sd else 0.0)
        rows.append({"id": f"q{i:03d}", "a_mean": a, "b_mean": b})
    out = analyze(rows, iterations=iterations, seed=seed)
    out["rows"] = rows
    return out


def run_selfcheck(
    trials: int = SELFCHECK_TRIALS,
    aa_trials: int = SELFCHECK_AA_TRIALS,
    noise: float = DEFAULT_NOISE,
    reps: int = 3,
    degradation: float = INJECTED_DEGRADATION,
    iterations: int = 500,
    base_scores: Optional[Sequence[float]] = None,
    manager=None,
    seed: int = BOOTSTRAP_SEED,
    quiet: bool = False,
) -> Dict:
    """A/A false-positive rate and injected-degradation detection power.

    Both sub-checks use the production ``analyze`` path.  ``noise`` is the
    per-replicate standard deviation of a question's score; it is the knob
    that models metric noise (retrieval metrics are near-deterministic;
    judge scores are not).
    """
    if base_scores is None:
        base_scores, source = _recorded_baseline(manager)
    else:
        source = "provided"
    base = [float(v) for v in base_scores]
    # Separate streams so the A/A rate does not change when the power-check
    # trial count changes (and vice versa).
    aa_rng = random.Random(seed)
    power_rng = random.Random(seed + 1)

    aa = [
        _simulate_trial(base, 0.0, noise, reps, aa_rng, iterations, seed)
        for _ in range(max(1, aa_trials))
    ]
    aa_false_positive = sum(1 for r in aa if r["significant"])
    fpr = aa_false_positive / len(aa)

    power_rows = [
        _simulate_trial(base, degradation, noise, reps, power_rng, iterations, seed)
        for _ in range(max(1, trials))
    ]
    detected = sum(1 for r in power_rows if r["regression"])
    power = detected / len(power_rows)

    fpr_ok = fpr < FALSE_POSITIVE_MAX
    power_ok = power >= DETECTION_MIN
    result = {
        "ran": True,
        "ran_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base_source": source,
        "n_base_questions": len(base),
        "base_mean": _mean(base),
        "aa_trials": len(aa),
        "trials": len(power_rows),
        "noise": noise,
        "reps": reps,
        "degradation": degradation,
        "signal": (degradation * (_mean(base) or 0.0)),
        "aa_false_positives": aa_false_positive,
        "false_positive_rate": fpr,
        "false_positive_ok": fpr_ok,
        "degradation_detected": detected,
        "detection_power": power,
        "detection_ok": power_ok,
        "gate_passed": bool(fpr_ok and power_ok),
        "thresholds": {
            "false_positive_max": FALSE_POSITIVE_MAX,
            "detection_min": DETECTION_MIN,
        },
    }
    if not quiet:
        print("\nPhase 11.1 self-check")
        print(f"  baseline: {source}, {len(base)} questions, "
              f"mean {_fmt(_mean(base))}")
        print(f"  A/A false positives: {aa_false_positive}/{len(aa)} "
              f"= {fpr:.1%} (need < {FALSE_POSITIVE_MAX:.0%}: "
              f"{'PASS' if fpr_ok else 'FAIL'})")
        print(f"  {degradation:.0%} degradation detected: {detected}/{len(power_rows)} "
              f"= {power:.0%} (need >= {DETECTION_MIN:.0%}: "
              f"{'PASS' if power_ok else 'FAIL'})")
        print(f"  noise sd {noise}, {reps} reps/question, "
              f"signal {_fmt(result['signal'], 4)}")
        print(f"GATE: {'PASSED' if result['gate_passed'] else 'NOT PASSED'}")
    snapshot(result, key=SELFCHECK_KEY, manager=manager)
    return result


# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------

def _load_retrieval_questions(path: Optional[Path] = None, limit: int = 0) -> List[Dict]:
    from core.retrieval_eval_10_4 import load_questions

    questions = load_questions(path)
    return questions[:limit] if limit else questions


def _preflight_fts(manager) -> Optional[str]:
    """Return an error string when the FTS RPC is unavailable.

    Without this, an RPC outage looks exactly like the legacy AND mode
    (dense-only results) and would contaminate the A/B control arm.
    """
    try:
        probe = manager.match_articles_fts("gemini", result_limit=1)
    except Exception as e:  # noqa: BLE001
        return f"fts_probe_error: {str(e)[:160]}"
    if probe is None:
        return "fts_rpc_unavailable"
    return None


def run_fts_ab(
    a_mode: str = "and",
    b_mode: str = "cascade",
    metric: str = "article_recall",
    path: Optional[Path] = None,
    limit: int = 0,
    seeds=DEFAULT_FTS_SEEDS,
    iterations: int = BOOTSTRAP_ITERATIONS,
    settings_a: Optional[Dict] = None,
    settings_b: Optional[Dict] = None,
    quiet: bool = False,
) -> Dict:
    """Retrieval preset: FTS query mode A vs B on the 10.4 question set.

    ``settings_a`` / ``settings_b`` are merged over the live retrieval
    settings for that arm only, so any retrieval knob (cascade threshold,
    sparse candidate pool, coverage filter) can be gated without code
    changes.
    """
    from core.retrieval import hybrid_search
    from core.retrieval_eval_10_4 import K, score_question
    from core.supabase_client import get_supabase_manager
    from config.settings import get_retrieval_settings

    questions = _load_retrieval_questions(path, limit)
    if not questions:
        return {"ran": False, "reason": "no_questions"}
    manager = get_supabase_manager()
    if not manager or not manager.is_available():
        return {"ran": False, "reason": "supabase_unavailable"}
    problem = _preflight_fts(manager)
    if problem:
        return {"ran": False, "reason": problem}
    base_settings = get_retrieval_settings()

    def make_arm(name: str, mode: str, extra: Optional[Dict]) -> Dict:
        def _run(q: Dict, _seed: int) -> Dict:
            settings = {**base_settings, "retrieval_fts_query_mode": mode,
                        **(extra or {})}
            results = hybrid_search(
                q.get("question", ""), supabase=manager, top_k=K, settings=settings,
            ) or []
            row = score_question(q, results, "hybrid")
            row["_legs"] = sorted({str(r.get("_retrieval") or "") for r in results})
            row["_sparse_hits"] = sum(
                1 for r in results
                if r.get("_retrieval") in ("hybrid", "sparse")
            )
            return row

        return {
            "name": name,
            "run": _run,
            # Unanswerable questions carry no recall - excluded, not zeroed.
            "extract": lambda row: row.get(metric),
            "detail": lambda row: {
                "legs": row.get("_legs") or [],
                "hybrid": "hybrid" in (row.get("_legs") or []),
                "sparse_hits": row.get("_sparse_hits", 0),
            },
        }

    result = run_ab(
        make_arm(f"fts:{a_mode}", a_mode, settings_a),
        make_arm(f"fts:{b_mode}", b_mode, settings_b),
        questions, seeds=seeds, iterations=iterations, preset="fts",
        quiet=quiet,
    )
    result["metric"] = metric
    result["settings_a"] = {"retrieval_fts_query_mode": a_mode, **(settings_a or {})}
    result["settings_b"] = {"retrieval_fts_query_mode": b_mode, **(settings_b or {})}
    rows = result["per_question"]

    def _hybrid_questions(key: str) -> int:
        return sum(1 for r in rows if (r.get(key) or {}).get("hybrid"))

    def _sparse_mean(key: str) -> Optional[float]:
        return _mean([(r.get(key) or {}).get("sparse_hits", 0) for r in rows])

    result["sparse_leg"] = {
        "a_hybrid_questions": _hybrid_questions("a_detail"),
        "b_hybrid_questions": _hybrid_questions("b_detail"),
        "a_sparse_hits_mean": _sparse_mean("a_detail"),
        "b_sparse_hits_mean": _sparse_mean("b_detail"),
    }
    snapshot(result)
    return result


def run_sage_ab(
    arm_a: str = "tier3",
    arm_b: str = "tier3",
    overrides_a: Optional[Dict] = None,
    overrides_b: Optional[Dict] = None,
    metric: str = "score",
    path: Optional[Path] = None,
    limit: int = 0,
    seeds=DEFAULT_SAGE_SEEDS,
    iterations: int = BOOTSTRAP_ITERATIONS,
    quiet: bool = False,
) -> Dict:
    """Sage preset: answer arms scored by the chat-time faithfulness judge."""
    from core.evaluator import GatewayJudgeLLM, _gateway_has_providers
    from core.sage_eval import load_questions, run_sage_question
    from core.supabase_client import get_supabase_manager

    questions = load_questions(path)
    if limit:
        questions = questions[:limit]
    if not questions:
        return {"ran": False, "reason": "no_questions"}
    manager = get_supabase_manager()
    if not manager or not manager.is_available():
        return {"ran": False, "reason": "supabase_unavailable"}
    if not _gateway_has_providers():
        return {"ran": False, "reason": "no_gateway_providers"}
    judge = GatewayJudgeLLM(label="sage_ab_eval")

    def make_arm(name: str, arm: str, overrides: Optional[Dict]) -> Dict:
        def _run(q: Dict, _seed: int) -> Dict:
            return run_sage_question(
                q, arm=arm, manager=manager, judge=judge,
                settings_overrides=overrides,
            )

        return {
            "name": name,
            "run": _run,
            "extract": lambda row: row.get(metric),
        }

    result = run_ab(
        make_arm(f"{arm_a}", arm_a, overrides_a),
        make_arm(f"{arm_b}", arm_b, overrides_b),
        questions, seeds=seeds, iterations=iterations, preset="sage",
        quiet=quiet,
    )
    result["metric"] = metric
    result["settings_a"] = overrides_a or {}
    result["settings_b"] = overrides_b or {}
    snapshot(result)
    return result


if __name__ == "__main__":
    import argparse

    from core.logger import setup_logger
    setup_logger("eval_ab")

    parser = argparse.ArgumentParser(
        description=(
            "Phase 11.1 paired A/B evaluation harness. Evaluation gates are "
            "quality verdicts; classifier gates (the 4-pass waterfall) are "
            "unrelated. See docs/EVALUATION.md."
        )
    )
    parser.add_argument(
        "--preset", choices=["selfcheck", "fts", "sage"], default="selfcheck",
    )
    parser.add_argument("--set", dest="set_path", default=None,
                        help="optional eval-set JSON path")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--seeds", type=int, default=None,
                        help="replicates per arm (default: fts 1, sage 3)")
    parser.add_argument("--iterations", type=int, default=BOOTSTRAP_ITERATIONS)
    parser.add_argument("--metric", default=None,
                        help="fts: article_recall|passage_recall|article_ndcg|passage_ndcg; "
                             "sage: score")
    # fts
    parser.add_argument("--a-mode", default="and",
                        choices=["and", "or", "cascade"])
    parser.add_argument("--b-mode", default="cascade",
                        choices=["and", "or", "cascade"])
    # sage
    parser.add_argument("--arm-a", default="tier3",
                        choices=["tier3", "legacy", "deep"])
    parser.add_argument("--arm-b", default="tier3",
                        choices=["tier3", "legacy", "deep"])
    parser.add_argument("--overrides-a", default=None,
                        help="JSON dict merged into arm A settings (retrieval knobs "
                             "for fts; get_sage_settings for sage)")
    parser.add_argument("--overrides-b", default=None,
                        help="JSON dict merged into arm B settings (retrieval knobs "
                             "for fts; get_sage_settings for sage)")
    # selfcheck
    parser.add_argument("--trials", type=int, default=SELFCHECK_TRIALS,
                        help="power-check trials (default 20)")
    parser.add_argument("--aa-trials", type=int, default=SELFCHECK_AA_TRIALS,
                        help="A/A trials (default 200; 20 cannot test a 10%% bound)")
    parser.add_argument("--noise", type=float, default=DEFAULT_NOISE)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--degradation", type=float, default=INJECTED_DEGRADATION)
    args = parser.parse_args()

    path = Path(args.set_path) if args.set_path else None
    overrides_a = json.loads(args.overrides_a) if args.overrides_a else None
    overrides_b = json.loads(args.overrides_b) if args.overrides_b else None
    if args.preset == "selfcheck":
        run_selfcheck(
            trials=args.trials, aa_trials=args.aa_trials,
            noise=args.noise, reps=args.reps,
            degradation=args.degradation, iterations=min(args.iterations, 1000),
        )
    elif args.preset == "fts":
        run_fts_ab(
            a_mode=args.a_mode, b_mode=args.b_mode,
            metric=args.metric or "article_recall", path=path, limit=args.limit,
            seeds=args.seeds if args.seeds is not None else DEFAULT_FTS_SEEDS,
            iterations=args.iterations,
            settings_a=overrides_a, settings_b=overrides_b,
        )
    else:
        run_sage_ab(
            arm_a=args.arm_a, arm_b=args.arm_b,
            overrides_a=overrides_a, overrides_b=overrides_b,
            metric=args.metric or "score", path=path, limit=args.limit,
            seeds=args.seeds if args.seeds is not None else DEFAULT_SAGE_SEEDS,
            iterations=args.iterations,
        )