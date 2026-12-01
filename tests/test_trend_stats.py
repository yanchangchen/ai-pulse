"""Tests for core/trend_stats.py and the theme coverage helper."""

from datetime import datetime, timedelta

import pandas as pd

from core.history_manager import theme_coverage_counts
from core.trend_stats import (
    classify_keywords,
    classify_keywords_by_time,
    moving_average,
    specialist_keywords,
    theme_share_matrix,
    weekly_share_matrix,
    weekly_share_sd,
)


def _df():
    return pd.DataFrame({
        "date": ["2026-11-01", "2026-11-02", "2026-11-03"],
        "total": [100, 0, 50],
        "A": [50, 10, 25],
        "B": [50, 0, 25],
    })


def test_share_matrix_normalises_and_guards_zero_total():
    share = theme_share_matrix(_df(), ["A", "B"])
    assert share.loc[0, "A"] == 50.0
    assert share.loc[1, "A"] == 0.0  # zero total -> 0, no NaN/division error
    assert share.loc[2, "B"] == 50.0


def test_moving_average_trailing():
    share = theme_share_matrix(_df(), ["A", "B"])
    ma = moving_average(share, ["A"], window=3)
    assert ma.loc[0, "A"] == 50.0          # min_periods=1
    assert abs(ma.loc[2, "A"] - (50 + 0 + 50) / 3) < 1e-9


def test_weekly_share_groups_by_monday_and_averages():
    # 2026-11-02 is a Monday; 11-01 belongs to the prior week (Mon 10-26).
    df = pd.DataFrame({
        "date": ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-09"],
        "total": [100, 100, 100, 100],
        "A": [80, 20, 40, 60],
        "B": [20, 80, 60, 40],
    })
    share = theme_share_matrix(df, ["A", "B"])
    weekly = weekly_share_matrix(share, ["A", "B"])
    assert list(weekly["week"]) == ["2026-10-26", "2026-11-02", "2026-11-09"]
    row = weekly[weekly["week"] == "2026-11-02"].iloc[0]
    assert abs(row["A"] - 30.0) < 1e-9  # mean of 20 and 40, equal weight per day
    assert abs(row["B"] - 70.0) < 1e-9
    assert weekly.loc[0, "A"] == 80.0   # single-run week keeps its share


def test_weekly_share_empty_frame():
    df = pd.DataFrame({"date": [], "total": [], "A": [], "B": []})
    share = theme_share_matrix(df, ["A", "B"])
    weekly = weekly_share_matrix(share, ["A", "B"])
    assert weekly.empty and "week" in weekly.columns


def test_weekly_collapses_same_day_runs_before_week_mean():
    # Two runs on 11-02 (A: 80, 20) and one on 11-03 (A: 0). Day-equal
    # aggregation gives (50 + 0) / 2 = 25 — not the run-equal (80+20+0)/3.
    df = pd.DataFrame({
        "date": ["2026-11-02", "2026-11-02", "2026-11-03"],
        "total": [100, 100, 100],
        "A": [80, 20, 0],
        "B": [20, 80, 100],
    })
    share = theme_share_matrix(df, ["A", "B"])
    weekly = weekly_share_matrix(share, ["A", "B"])
    assert abs(weekly.loc[0, "A"] - 25.0) < 1e-9

    sd = weekly_share_sd(share, ["A", "B"])
    assert abs(sd.loc[0, "A"] - 25.0) < 1e-9  # population sd of day means 50, 0


def test_weekly_sd_single_day_week_is_zero():
    df = pd.DataFrame({"date": ["2026-11-02"], "total": [100], "A": [40], "B": [60]})
    share = theme_share_matrix(df, ["A", "B"])
    assert weekly_share_sd(share, ["A", "B"]).loc[0, "A"] == 0.0


def _velocity(kw_counts, n_runs=13):
    """kw_counts: {keyword: [count per run, newest first]}."""
    rows = []
    for kw, counts in kw_counts.items():
        for i, c in enumerate(counts[:n_runs]):
            rows.append({"run_timestamp": f"2026-11-{30 - i:02d}T00:00:00",
                         "keyword": kw, "count": c})
    return rows


def test_emerging_detection():
    # "rocket": 0 for 10 baseline runs, then 6/run for the last 3 -> inf ratio
    # "steady": 5/run throughout -> baseline
    rows = _velocity({"rocket": [6, 6, 6] + [0] * 10,
                      "steady": [5] * 13})
    sig = classify_keywords(rows)
    assert sig["n_recent_runs"] == 3 and sig["n_baseline_runs"] == 10
    emerging_kws = [t[0] for t in sig["emerging"]]
    baseline_kws = [t[0] for t in sig["baseline"]]
    assert "rocket" in emerging_kws
    assert "steady" in baseline_kws
    assert "steady" not in emerging_kws


def test_fading_detection():
    rows = _velocity({"oldnews": [1, 1, 1] + [8] * 10})
    sig = classify_keywords(rows)
    assert [t[0] for t in sig["fading"]] == ["oldnews"]


def test_min_recent_filters_noise():
    # ratio huge but recent average below min_recent -> not emerging
    rows = _velocity({"blip": [1, 0, 0] + [0] * 10})
    sig = classify_keywords(rows)
    assert sig["emerging"] == []


def test_missing_runs_count_zero():
    # keyword appears only in the newest run; baseline runs exist but no rows
    rows = [{"run_timestamp": f"2026-11-{30 - i:02d}T00:00:00", "keyword": "anchor", "count": 4}
            for i in range(13)]
    rows.append({"run_timestamp": "2026-11-30T00:00:00", "keyword": "newterm", "count": 9})
    sig = classify_keywords(rows)
    new = next(t for t in sig["emerging"] if t[0] == "newterm")
    assert new[1] == 3.0  # 9 / 3 recent runs
    assert new[2] == 0.0  # absent from baseline = 0, not skipped


def test_empty_velocity():
    sig = classify_keywords([])
    assert sig["emerging"] == [] and sig["n_recent_runs"] == 0


# ---------------------------------------------------------------------------
# classify_keywords_by_time (date windows, day-equal weighting)
# ---------------------------------------------------------------------------

_ANCHOR = datetime(2026, 12, 1)


def _day_ts(days_before: int, hour: int = 0) -> str:
    return (_ANCHOR - timedelta(days=days_before)).replace(hour=hour).isoformat()


def test_time_windows_use_days_not_runs():
    rows = []
    for d in range(70):  # one run/day: 14 recent days, the prior 56 baseline
        recent = d < 14
        rows += [
            {"run_timestamp": _day_ts(d), "keyword": "rocket",
             "count": 6 if recent else 0},
            {"run_timestamp": _day_ts(d), "keyword": "steady", "count": 5},
            {"run_timestamp": _day_ts(d), "keyword": "oldnews",
             "count": 1 if recent else 8},
        ]
    sig = classify_keywords_by_time(rows, recent_days=14, baseline_days=56)
    assert sig["n_recent_days"] == 14 and sig["n_baseline_days"] == 56
    assert sig["n_recent_runs"] == 14
    assert [t[0] for t in sig["emerging"]] == ["rocket"]
    assert sig["emerging"][0][3] == 99.0  # zero baseline -> capped inf ratio
    assert "steady" in [t[0] for t in sig["baseline"]]
    assert [t[0] for t in sig["fading"]] == ["oldnews"]


def test_time_windows_average_runs_within_a_day():
    # Day 0 has two runs (6 each, duplicate coverage); day 1 has one run (0).
    # Day-equal means are 6 and 0 -> recent avg 3.0, not (6+6+0)/3 = 4.0.
    rows = [
        {"run_timestamp": _day_ts(0, 1), "keyword": "spike", "count": 6},
        {"run_timestamp": _day_ts(0, 2), "keyword": "spike", "count": 6},
        {"run_timestamp": _day_ts(1), "keyword": "spike", "count": 0},
    ]
    sig = classify_keywords_by_time(rows, recent_days=2, baseline_days=2)
    assert sig["emerging"][0][1] == 3.0


def test_time_windows_ignore_runs_outside_the_window():
    rows = [
        {"run_timestamp": _day_ts(0), "keyword": "fresh", "count": 4},
        {"run_timestamp": _day_ts(90), "keyword": "fresh", "count": 40},
    ]
    sig = classify_keywords_by_time(rows, recent_days=14, baseline_days=56)
    assert sig["n_baseline_days"] == 0
    assert sig["emerging"][0] == ("fresh", 4.0, 0.0, 99.0)


def test_time_windows_empty():
    sig = classify_keywords_by_time([])
    assert sig["emerging"] == [] and sig["n_recent_days"] == 0


def test_specialist_keywords_weight_filter_and_dedupe():
    themes = {
        "T1": {"keywords": {"Alpha": 3, "beta": 1, "gamma": 2}},
        "T2": {"keywords": {"alpha": 3, "delta": 3}},
    }
    kws = specialist_keywords(themes)
    assert kws == ["alpha", "delta"]  # weight>=3, lowercased, deduped


# ---------------------------------------------------------------------------
# theme_coverage_counts (Overview caption helper)
# ---------------------------------------------------------------------------

def test_coverage_counts_live_summary():
    s = {"included_count": 12, "total_articles": 37, "waiting_hashes": ["h"] * 25}
    assert theme_coverage_counts(s) == {"included": 12, "total": 37, "waiting": 25}


def test_coverage_counts_restored_generation_log_string():
    s = {"generation_log": '{"included_count": 5, "total_articles": 5, "waiting_hashes": []}',
         "article_count": 5}
    cov = theme_coverage_counts(s)
    assert cov == {"included": 5, "total": 5, "waiting": 0}


def test_coverage_counts_zero_state_is_stated():
    # Full coverage must render 0 waiting, not fall back to "tracked".
    s = {"included_count": 8, "total_articles": 8, "waiting_hashes": []}
    cov = theme_coverage_counts(s)
    assert cov["included"] == cov["total"] == 8 and cov["waiting"] == 0


def test_coverage_counts_fallbacks():
    assert theme_coverage_counts({}, fallback_total=4) == {"included": 0, "total": 4, "waiting": 0}
    assert theme_coverage_counts(None, fallback_total=2)["total"] == 2
    s = {"article_count": 6}
    assert theme_coverage_counts(s)["total"] == 6