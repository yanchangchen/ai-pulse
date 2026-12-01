"""Pure trend computations for the Trend Analytics page (no Streamlit).

Separates *baseline* topics (stable, high-frequency background) from
*emerging* ones (accelerating vs their own trailing baseline), and
normalises theme momentum so source-volume noise doesn't read as trend.
All functions are unit-testable; the page only renders their outputs.
"""

from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

import pandas as pd


def theme_share_matrix(df_themes: pd.DataFrame, themes: List[str]) -> pd.DataFrame:
    """Per-run theme SHARE of articles (%), normalising away source volume.

    Expects columns ``date`` + one column per theme + ``total``. Rows with
    total == 0 yield 0 shares (never divide by zero).
    """
    out = df_themes[["date"]].copy()
    total = df_themes["total"].astype(float).replace(0, float("nan"))
    for theme in themes:
        out[theme] = (df_themes[theme].astype(float) / total * 100.0).fillna(0.0)
    return out


def moving_average(df: pd.DataFrame, themes: List[str], window: int = 3) -> pd.DataFrame:
    """Trailing moving average per theme column (min_periods=1 so early runs
    still render)."""
    out = df[["date"]].copy()
    for theme in themes:
        out[theme] = df[theme].rolling(window=window, min_periods=1).mean()
    return out


def daily_share_matrix(share: pd.DataFrame, themes: List[str]) -> pd.DataFrame:
    """Collapse multiple runs on the same calendar day into one row.

    The archive runs irregularly (1–18 runs/day), so equal-weighting every run
    lets a busy day count up to 18× in a weekly average. Averaging the day's
    runs first gives every *day* equal weight; the weekly layer then averages
    days. Expects the ``theme_share_matrix`` output (``date`` + theme columns).
    """
    out = share[["date"] + list(themes)].copy()
    return out.groupby("date", sort=True)[list(themes)].mean().reset_index()


def weekly_share_matrix(share: pd.DataFrame, themes: List[str]) -> pd.DataFrame:
    """Aggregate per-run theme shares into calendar weeks (Monday-start).

    ``share`` is the ``theme_share_matrix`` output (``date`` + theme columns,
    values in %). Runs on the same day are collapsed first
    (``daily_share_matrix``), then each week's value is the mean of its days'
    shares — so ingestion cadence cannot inflate a week. Returns a DataFrame
    with a ``week`` column (the Monday's YYYY-MM-DD) plus one column per theme,
    chronological ascending.
    """
    daily = daily_share_matrix(share, themes)
    dates = pd.to_datetime(daily["date"])
    monday = dates - pd.to_timedelta(dates.dt.weekday, unit="D")
    daily["week"] = monday.dt.strftime("%Y-%m-%d")
    return daily.groupby("week", sort=True)[list(themes)].mean().reset_index()


def weekly_share_sd(share: pd.DataFrame, themes: List[str]) -> pd.DataFrame:
    """Per-week standard deviation of daily theme shares (same shape/windows
    as ``weekly_share_matrix``), for the confidence band on small multiples.
    Weeks with a single day yield 0 (no dispersion to show)."""
    daily = daily_share_matrix(share, themes)
    dates = pd.to_datetime(daily["date"])
    monday = dates - pd.to_timedelta(dates.dt.weekday, unit="D")
    daily["week"] = monday.dt.strftime("%Y-%m-%d")
    sd = daily.groupby("week", sort=True)[list(themes)].std(ddof=0)
    return sd.fillna(0.0).reset_index()


def classify_keywords(
    velocity_rows: List[Dict],
    recent_n: int = 3,
    baseline_n: int = 10,
    min_recent: float = 2.0,
    ratio_threshold: float = 1.5,
    min_baseline: float = 2.0,
) -> Dict[str, List[Tuple]]:
    """Split tracked keywords into emerging vs baseline.

    ``velocity_rows``: [{run_timestamp, keyword, count}] (the
    ``get_keyword_velocity`` shape). Runs are ordered newest-first; the
    newest ``recent_n`` runs form the recent window, the next ``baseline_n``
    the trailing baseline. A keyword missing from a run counts 0 there.

    * **emerging**: recent average >= ``min_recent`` AND
      recent/baseline ratio >= ``ratio_threshold`` — sorted by ratio desc.
      Tuple: (keyword, recent_avg, baseline_avg, ratio).
    * **baseline**: baseline average >= ``min_baseline`` and NOT emerging —
      stable background topics, sorted by baseline average desc.
      Tuple: (keyword, recent_avg, baseline_avg).
    * **fading**: baseline average >= ``min_baseline`` and recent average
      < half the baseline — topics losing attention. Tuple shape like
      baseline.

    Returns {"emerging": [...], "baseline": [...], "fading": [...],
    "n_recent_runs": int, "n_baseline_runs": int}.
    """
    empty = {"emerging": [], "baseline": [], "fading": [],
             "n_recent_runs": 0, "n_baseline_runs": 0}
    if not velocity_rows:
        return empty

    runs = sorted({str(r.get("run_timestamp", "")) for r in velocity_rows}, reverse=True)
    recent_runs = runs[:recent_n]
    baseline_runs = runs[recent_n:recent_n + baseline_n]
    if not recent_runs:
        return empty

    recent_set, baseline_set = set(recent_runs), set(baseline_runs)
    recent_counts: Dict[str, float] = {}
    baseline_counts: Dict[str, float] = {}
    for r in velocity_rows:
        kw = str(r.get("keyword", "")).lower()
        if not kw:
            continue
        ts = str(r.get("run_timestamp", ""))
        count = float(r.get("count", 0) or 0)
        if ts in recent_set:
            recent_counts[kw] = recent_counts.get(kw, 0.0) + count
        elif ts in baseline_set:
            baseline_counts[kw] = baseline_counts.get(kw, 0.0) + count

    n_recent, n_baseline = len(recent_runs), len(baseline_runs)
    keywords = set(recent_counts) | set(baseline_counts)
    emerging: List[Tuple] = []
    baseline: List[Tuple] = []
    fading: List[Tuple] = []
    for kw in keywords:
        recent_avg = recent_counts.get(kw, 0.0) / n_recent
        baseline_avg = (baseline_counts.get(kw, 0.0) / n_baseline) if n_baseline else 0.0
        ratio = recent_avg / baseline_avg if baseline_avg > 0 else (
            float("inf") if recent_avg > 0 else 0.0
        )
        if recent_avg >= min_recent and ratio >= ratio_threshold:
            emerging.append((kw, round(recent_avg, 2), round(baseline_avg, 2),
                             round(ratio, 2) if ratio != float("inf") else 99.0))
        elif baseline_avg >= min_baseline:
            if recent_avg < baseline_avg * 0.5:
                fading.append((kw, round(recent_avg, 2), round(baseline_avg, 2)))
            else:
                baseline.append((kw, round(recent_avg, 2), round(baseline_avg, 2)))

    emerging.sort(key=lambda t: -t[3])
    baseline.sort(key=lambda t: -t[2])
    fading.sort(key=lambda t: t[1] / t[2] if t[2] else 0)
    return {
        "emerging": emerging,
        "baseline": baseline,
        "fading": fading,
        "n_recent_runs": n_recent,
        "n_baseline_runs": n_baseline,
    }


def _parse_run_ts(value) -> Optional[datetime]:
    """Parse a run_timestamp (ISO, ``Z`` tolerated); None when unparseable."""
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def classify_keywords_by_time(
    velocity_rows: List[Dict],
    recent_days: int = 14,
    baseline_days: int = 56,
    min_recent: float = 2.0,
    ratio_threshold: float = 1.5,
    min_baseline: float = 2.0,
) -> Dict[str, List[Tuple]]:
    """Emerging/baseline/fading split over *time* windows, not run counts.

    The archive runs irregularly (1–18 times/day), so "last 3 runs" can mean
    one morning. Windows are anchored on the newest ``run_timestamp``:
    recent = last ``recent_days`` calendar days, baseline = the
    ``baseline_days`` before that. Within each window, each day's keyword rate
    is the mean count across that day's runs (runs on one day are near
    duplicates), then days are averaged — a busy day can't dominate.

    ``velocity_rows`` has the ``get_keyword_velocity`` shape
    (``{run_timestamp, keyword, count}``). Returns the same tuple shapes and
    threshold semantics as ``classify_keywords`` plus window sizes
    (``n_recent_days``, ``n_baseline_days``).
    """
    empty = {"emerging": [], "baseline": [], "fading": [],
             "n_recent_runs": 0, "n_baseline_runs": 0,
             "n_recent_days": 0, "n_baseline_days": 0}
    if not velocity_rows:
        return empty

    parsed: List[Tuple[datetime, str, float]] = []
    for row in velocity_rows:
        ts = _parse_run_ts(row.get("run_timestamp", ""))
        kw = str(row.get("keyword", "")).lower()
        if ts is None or not kw:
            continue
        parsed.append((ts, kw, float(row.get("count", 0) or 0)))
    if not parsed:
        return empty

    anchor = max(ts for ts, _, _ in parsed).date()
    runs_per_day: Dict[object, set] = {}
    for ts, _, _ in parsed:
        runs_per_day.setdefault(ts.date(), set()).add(ts)

    recent_day_set, baseline_day_set = set(), set()
    for day in runs_per_day:
        age = (anchor - day).days
        if 0 <= age < recent_days:
            recent_day_set.add(day)
        elif recent_days <= age < recent_days + baseline_days:
            baseline_day_set.add(day)
    if not recent_day_set:
        return empty

    day_sums: Dict[Tuple[str, object], float] = {}
    for ts, kw, count in parsed:
        day = ts.date()
        if day in recent_day_set or day in baseline_day_set:
            day_sums[(kw, day)] = day_sums.get((kw, day), 0.0) + count

    def _window_avg(kw: str, days: set) -> float:
        if not days:
            return 0.0
        total = 0.0
        for day in days:
            n_runs = len(runs_per_day[day]) or 1
            total += day_sums.get((kw, day), 0.0) / n_runs
        return total / len(days)

    keywords = {kw for _, kw, _ in parsed}
    emerging: List[Tuple] = []
    baseline: List[Tuple] = []
    fading: List[Tuple] = []
    for kw in keywords:
        recent_avg = _window_avg(kw, recent_day_set)
        baseline_avg = _window_avg(kw, baseline_day_set)
        ratio = recent_avg / baseline_avg if baseline_avg > 0 else (
            float("inf") if recent_avg > 0 else 0.0
        )
        if recent_avg >= min_recent and ratio >= ratio_threshold:
            emerging.append((kw, round(recent_avg, 2), round(baseline_avg, 2),
                             round(ratio, 2) if ratio != float("inf") else 99.0))
        elif baseline_avg >= min_baseline:
            if recent_avg < baseline_avg * 0.5:
                fading.append((kw, round(recent_avg, 2), round(baseline_avg, 2)))
            else:
                baseline.append((kw, round(recent_avg, 2), round(baseline_avg, 2)))

    emerging.sort(key=lambda t: -t[3])
    baseline.sort(key=lambda t: -t[2])
    fading.sort(key=lambda t: t[1] / t[2] if t[2] else 0)
    recent_runs = set().union(*(runs_per_day[d] for d in recent_day_set)) if recent_day_set else set()
    baseline_runs = set().union(*(runs_per_day[d] for d in baseline_day_set)) if baseline_day_set else set()
    return {
        "emerging": emerging,
        "baseline": baseline,
        "fading": fading,
        "n_recent_runs": len(recent_runs),
        "n_baseline_runs": len(baseline_runs),
        "n_recent_days": len(recent_day_set),
        "n_baseline_days": len(baseline_day_set),
    }


def specialist_keywords(themes: Dict, min_weight: int = 3, cap: int = 120) -> List[str]:
    """Weight>=``min_weight`` keywords across themes (the specialist signals),
    deduped lowercase, capped for query cost."""
    seen: Dict[str, None] = {}
    for theme_data in (themes or {}).values():
        for kw, weight in (theme_data.get("keywords") or {}).items():
            if int(weight) >= min_weight:
                k = kw.strip().lower()
                if k:
                    seen.setdefault(k, None)
    return list(seen)[:cap]