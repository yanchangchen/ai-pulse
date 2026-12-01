"""
AI Pulse - Trend Analytics Page
Longitudinal trend intelligence: Sage's plain-prose cross-theme landscape
briefing leads, then monthly macro arcs (Tier 3) for every theme, weekly
theme momentum (100% stacked composition + per-theme trend small multiples),
baseline-vs-emerging keyword signals, and per-theme historical drilldowns.
"""

import streamlit as st
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from datetime import datetime, timedelta

from config.themes import THEMES, THEME_ORDER, THEME_COLORS
from core.history_manager import load_full_history
from core.supabase_client import get_supabase_manager
from core.design_system import apply_design_system, get_plotly_theme_layout, sanitize_summary_html, format_display_timestamp
from core.shared_sidebar import render_sidebar_nav
from core.bg_refresher import check_and_show_bg_status
from core.trend_stats import (
    classify_keywords_by_time,
    specialist_keywords,
    theme_share_matrix,
    weekly_share_matrix,
    weekly_share_sd,
)
from core.trend_synthesis import (
    generate_briefing,
    is_fresh,
    load_cached_briefing,
    save_cached_briefing,
)

# Page configuration
st.set_page_config(
    page_title="Trend Analytics - AI Pulse",
    page_icon="📈",
    layout="wide"
)

apply_design_system()

TREND_DAYS = 90            # time window (runs/day is 1–18, so runs are not a unit)
MIN_RUN_ARTICLES = 20      # micro-runs distort per-run theme shares
RECENT_DAYS = 14           # "now" for emerging detection
BASELINE_DAYS = 56         # trailing 8-week baseline


def _iso_days_before(ts: str, days: int):
    """ISO timestamp ``days`` before ``ts`` (None when unparseable)."""
    try:
        anchor = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return (anchor - timedelta(days=days)).isoformat()


def _rgba(hex_color: str, alpha: float) -> str:
    """#RRGGBB -> rgba() for translucent confidence bands."""
    h = str(hex_color).lstrip("#")
    if len(h) != 6:
        return f"rgba(31,119,180,{alpha})"
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return f"rgba({r},{g},{b},{alpha})"


def _load_theme_matrix(supabase, using_supabase):
    """Per-run theme article counts + totals over the last TREND_DAYS,
    chronological ascending. Two bulk queries on Supabase (not 1+N)."""
    if using_supabase:
        with st.spinner("Loading longitudinal metrics from Supabase..."):
            latest = supabase.get_latest_run() or {}
            date_from = _iso_days_before(
                latest.get("run_timestamp", ""), TREND_DAYS - 1,
            )
            rows = supabase.get_theme_article_counts_by_run(date_from=date_from)
        if not rows:
            return None, None
        df_rows = pd.DataFrame(rows)
        df_rows["_ts"] = pd.to_datetime(df_rows["run_timestamp"], errors="coerce", utc=True)
        df_rows = df_rows.dropna(subset=["_ts"])
        if df_rows.empty:
            return None, None
        cutoff = df_rows["_ts"].max() - pd.Timedelta(days=TREND_DAYS - 1)
        df_rows = df_rows[df_rows["_ts"] >= cutoff]
        if df_rows.empty:
            return None, None

        counts = df_rows.pivot_table(
            index="run_id", columns="theme_name", values="count",
            aggfunc="sum", fill_value=0,
        )
        for theme in THEME_ORDER:
            if theme not in counts.columns:
                counts[theme] = 0
        counts = counts[THEME_ORDER]
        meta = df_rows.groupby("run_id").agg(
            run_timestamp=("run_timestamp", "first"),
            run_date=("run_date", "first"),
        )
        df_themes = counts.join(meta).reset_index()
        df_themes["total"] = df_themes[THEME_ORDER].sum(axis=1)
        df_themes["date"] = df_themes["run_date"].fillna(
            df_themes["run_timestamp"].astype(str).str[:10]
        )
        df_themes = df_themes.sort_values("run_timestamp").reset_index(drop=True)
        df_themes["timestamp"] = df_themes["run_timestamp"]
        df_runs = df_themes[["run_id", "run_timestamp", "run_date", "total"]].rename(
            columns={"run_id": "id", "total": "total_articles"}
        )
        return df_themes, df_runs

    history = load_full_history()
    if not history:
        return None, None
    entries = sorted(history.items())
    parsed = pd.to_datetime([ts for ts, _ in entries], errors="coerce", utc=True)
    if parsed.isna().all():
        return None, None
    cutoff = parsed.max() - pd.Timedelta(days=TREND_DAYS - 1)
    matrix_data = []
    for (ts, entry), parsed_ts in zip(entries, parsed):
        if pd.isna(parsed_ts) or parsed_ts < cutoff:
            continue
        row = {"date": entry.get("date", ts[:10]), "timestamp": ts,
               "total": len(entry.get("full_articles", []))}
        themed = entry.get("themed_articles", {})
        for theme in THEME_ORDER:
            row[theme] = len(themed.get(theme, []))
        matrix_data.append(row)
    if not matrix_data:
        return None, None
    return pd.DataFrame(matrix_data), None


def _render_momentum(df_all, df_trend):
    st.subheader("📊 Theme Momentum (weekly)")
    excluded = len(df_all) - len(df_trend)
    median_articles = int(df_trend["total"].median()) if len(df_trend) else 0
    excluded_note = (
        f"; {excluded} micro-runs under {MIN_RUN_ARTICLES} articles excluded"
        if excluded else ""
    )
    st.caption(
        f"Last **{TREND_DAYS} days**: {len(df_all)} runs, {len(df_trend)} used "
        f"(median {median_articles} articles/run{excluded_note}). Shares are "
        "averaged per day first, then per calendar week (Mon–Sun), so ingestion "
        "cadence can't masquerade as a trend."
    )
    share = theme_share_matrix(df_trend, THEME_ORDER)
    weekly = weekly_share_matrix(share, THEME_ORDER)
    if weekly.empty:
        st.info("Not enough runs in the window to chart momentum yet.")
        return

    # Composition: 100% stacked area — who owns the week's coverage.
    melted = weekly.melt(id_vars=["week"], value_vars=THEME_ORDER,
                         var_name="Theme", value_name="Share")
    fig = px.area(melted, x="week", y="Share", color="Theme",
                  color_discrete_map=THEME_COLORS,
                  category_orders={"Theme": THEME_ORDER})
    layout = get_plotly_theme_layout()
    layout.update({
        "xaxis_title": "Week (Monday start)",
        "yaxis_title": "Share of run articles (%)",
        "legend": dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        "margin": dict(l=0, r=0, t=30, b=0),
        "height": 380,
    })
    fig.update_layout(**layout)
    st.plotly_chart(fig, width="stretch")
    st.caption("The stack sums to 100% each week — the landscape's composition.")

    # Trajectories: one small multiple per theme, 4-week rolling mean ± 1 sd.
    sd = weekly_share_sd(share, THEME_ORDER)
    fig2 = make_subplots(rows=4, cols=2, subplot_titles=THEME_ORDER,
                         vertical_spacing=0.10, horizontal_spacing=0.07)
    for idx, theme in enumerate(THEME_ORDER):
        row, col = idx // 2 + 1, idx % 2 + 1
        raw = weekly[theme].astype(float)
        roll = raw.rolling(4, min_periods=1).mean()
        band = sd[theme].astype(float).rolling(4, min_periods=1).mean().fillna(0.0)
        upper, lower = roll + band, (roll - band).clip(lower=0.0)
        color = THEME_COLORS.get(theme, "#1f77b4")
        fig2.add_trace(go.Scatter(
            x=weekly["week"], y=upper, mode="lines",
            line=dict(width=0), hoverinfo="skip", showlegend=False,
        ), row, col)
        fig2.add_trace(go.Scatter(
            x=weekly["week"], y=lower, mode="lines",
            line=dict(width=0), fill="tonexty", fillcolor=_rgba(color, 0.18),
            hoverinfo="skip", showlegend=False,
        ), row, col)
        fig2.add_trace(go.Scatter(
            x=weekly["week"], y=raw, mode="markers",
            marker=dict(size=4, color=color, opacity=0.5),
            hoverinfo="skip", showlegend=False,
        ), row, col)
        fig2.add_trace(go.Scatter(
            x=weekly["week"], y=roll, mode="lines", name=theme,
            line=dict(color=color, width=2), showlegend=False,
            hovertemplate=f"{theme}<br>%{{x}} · 4-wk trend %{{y:.1f}}%<extra></extra>",
        ), row, col)
    layout2 = get_plotly_theme_layout()
    layout2.update({"height": 760, "margin": dict(l=10, r=10, t=40, b=10)})
    fig2.update_layout(**layout2)
    fig2.update_xaxes(showticklabels=True, nticks=4)
    st.plotly_chart(fig2, width="stretch")
    st.caption("Dots are weekly means; the line is a 4-week rolling mean; the band is ±1 sd.")

    with st.expander("Raw values (daily shares and article counts)", expanded=False):
        tab_share, tab_counts = st.tabs(["Share %", "Article counts"])
        with tab_share:
            st.dataframe(share.set_index("date").round(1), width="stretch")
        with tab_counts:
            st.dataframe(
                df_trend.set_index("date")[THEME_ORDER + ["total"]],
                width="stretch",
            )


def _render_baseline_emerging(supabase, using_supabase, latest_run_ts):
    st.divider()
    st.subheader("🚀 Baseline vs Emerging Topics")
    st.caption(
        f"Specialist keywords (weight ≥3) over a **{RECENT_DAYS}-day recent "
        f"window** vs the prior **{BASELINE_DAYS}-day** baseline (anchored on "
        "the newest run; per-day rates, not per-run, so cadence doesn't skew "
        "it): **emerging** = recent ≥1.5× baseline; **baseline** = stable "
        "background topics; **fading** = losing attention (<½ their baseline)."
    )
    if not using_supabase:
        st.info("Keyword velocity requires Supabase cloud persistence.")
        return
    kws = specialist_keywords(THEMES)
    since_ts = _iso_days_before(latest_run_ts, RECENT_DAYS + BASELINE_DAYS)
    with st.spinner("Computing keyword velocity..."):
        velocity = supabase.get_keyword_velocity(
            kws, limit=1000, since_ts=since_ts,
        )
    signals = classify_keywords_by_time(
        velocity or [], recent_days=RECENT_DAYS, baseline_days=BASELINE_DAYS,
    )
    if not signals["n_recent_days"]:
        st.info("Not enough runs accumulated yet for velocity signals.")
        return
    st.caption(
        f"Window: **{signals['n_recent_days']}** recent days "
        f"({signals['n_recent_runs']} runs) vs **{signals['n_baseline_days']}** "
        f"baseline days ({signals['n_baseline_runs']} runs)."
    )

    c_e, c_b, c_f = st.columns(3)
    with c_e:
        st.markdown("**🚀 Emerging** (accelerating)")
        if signals["emerging"]:
            for kw, recent, base, ratio in signals["emerging"][:8]:
                st.markdown(f"- **{kw}** — {recent}/day vs {base} baseline (**{ratio}×**)")
        else:
            st.caption("Nothing accelerating right now.")
    with c_b:
        st.markdown("**🧱 Baseline** (stable background)")
        if signals["baseline"]:
            for kw, recent, base in signals["baseline"][:8]:
                st.markdown(f"- {kw} — {base}/day")
        else:
            st.caption("No stable high-frequency terms yet.")
    with c_f:
        st.markdown("**📉 Fading** (losing attention)")
        if signals["fading"]:
            for kw, recent, base in signals["fading"][:5]:
                st.markdown(f"- {kw} — {recent}/day, was {base}")
        else:
            st.caption("Nothing fading significantly.")


def _render_monthly_arcs(supabase, using_supabase):
    st.subheader("🗓️ Monthly Macro Arcs — the baseline for every theme")
    st.caption(
        "The longitudinal story: pre-computed monthly syntheses (Tier 3) for "
        "**all 8 themes** — each theme's month-long arc plus dated milestones. "
        "Completed months are final; the current month refreshes biweekly."
    )
    if not using_supabase:
        st.info("Monthly arcs require Supabase cloud persistence.")
        return
    rows = supabase.get_monthly_syntheses() or []
    if not rows:
        st.info("No monthly syntheses yet — they generate once a month completes.")
        return
    months = sorted(
        {r.get("year_month", "") for r in rows if r.get("year_month")},
        reverse=True,
    )
    month = st.selectbox("Month:", months, index=0, key="trend_arc_month")
    by_theme = {
        r.get("theme_name"): r for r in rows if r.get("year_month") == month
    }
    for theme in THEME_ORDER:
        r = by_theme.get(theme)
        st.markdown(f"#### {theme}")
        if not r:
            st.caption(f"No arc for {theme} this month yet.")
            continue
        st.markdown(sanitize_summary_html(r.get("macro_summary", "")), unsafe_allow_html=True)
        milestones = r.get("key_milestones") or []
        milestones = [m for m in milestones if isinstance(m, dict)] if isinstance(milestones, list) else []
        label = f"🔑 Key milestones ({len(milestones)}) · covers {r.get('source_run_count', 0)} runs"
        with st.expander(label, expanded=False):
            for m in milestones:
                date_str = m.get("date") or ""
                line = f"- **{date_str}** — {m.get('milestone', '')}" if date_str else f"- {m.get('milestone', '')}"
                link = m.get("source_link")
                if isinstance(link, str) and link.startswith("http"):
                    line += f" [link →]({link})"
                st.markdown(line)
            if not milestones:
                st.caption("No milestones recorded for this arc.")


def _render_landscape_briefing(supabase, using_supabase, latest_run_ts):
    st.subheader("🔮 Sage Landscape Briefing")
    st.caption(
        "Sage reads the archive across **all themes** — recent daily briefs, "
        "monthly macro rollups, and article evidence — and writes one plain-prose "
        "aggregation: what's happening, what's emerging, what to expect. No inline "
        "citations; refreshed when a new run lands."
    )
    if not using_supabase:
        st.info("The landscape briefing requires Supabase cloud persistence.")
        return

    stale = load_cached_briefing(supabase)
    force = st.button("🔄 Regenerate briefing", key="trend_briefing_regen")
    payload = stale if (is_fresh(stale, latest_run_ts) and not force) else None
    if payload is None:
        with st.spinner("Sage is reading the archive across all themes..."):
            fresh = generate_briefing(supabase, latest_run_ts)
        if fresh.get("response"):
            save_cached_briefing(supabase, fresh)
            payload = fresh
        else:
            st.warning(fresh.get("notice") or "The briefing is unavailable right now.")
            payload = stale  # a stale briefing beats none

    if not payload:
        return
    st.markdown(payload["response"])
    prov = payload.get("provenance") or {}
    as_of = format_display_timestamp(payload.get("generated_at", ""))
    if prov.get("model"):
        fallback_tag = " · fallback" if prov.get("fallback_used") else ""
        st.caption(
            f"🧠 Engine: {prov.get('provider', '?')}/{prov.get('model')}{fallback_tag}"
            f" · written {as_of}"
        )
    else:
        st.caption(f"Written {as_of}")
    g = payload.get("grounding") or {}
    if g.get("date_count"):
        rollup_note = ""
        if g.get("tier3_block_count"):
            _months = g.get("tier3_months") or []
            _mrange = (
                f"{_months[0]}→{_months[-1]}" if len(_months) > 1
                else (_months[0] if _months else "")
            )
            rollup_note = f" · 🗓️ {g['tier3_block_count']} monthly rollups ({_mrange})"
        article_note = (
            f" · {g['article_count']} article evidence" if g.get("article_count") else ""
        )
        st.caption(
            f"📚 Grounded in **{g.get('run_count', 0)}** summaries across "
            f"**{g['date_count']}** dates ({g.get('date_range', '')})"
            f"{article_note}{rollup_note}"
        )


def _render_drilldown(supabase, using_supabase, df_themes, df_runs):
    st.divider()
    st.subheader("🔍 Detailed Theme Historical Drilldown")
    st.caption("Select a theme to view its historical trajectory and summaries over time.")
    selected = st.selectbox("Select a theme to inspect:", options=THEME_ORDER)
    if not selected or not using_supabase:
        if not using_supabase:
            st.info("Supabase is offline. Detailed historical drilldowns require Supabase cloud persistence.")
        return

    with st.spinner(f"Loading historical summaries for {selected}..."):
        history_summaries = supabase.get_theme_history(selected, limit=10)
    if not history_summaries:
        st.info(f"No historical summaries found for {selected}.")
        return

    df_single = df_themes[["date", selected]].copy()
    fig_spark = px.line(df_single, x="date", y=selected,
                        title=f"Article Count Trajectory: {selected}", markers=True)
    fig_spark.update_traces(line_color=THEME_COLORS.get(selected, "#1f77b4"))
    spark_layout = get_plotly_theme_layout()
    spark_layout.update({"height": 220, "margin": dict(l=0, r=0, t=40, b=0)})
    fig_spark.update_layout(**spark_layout)
    st.plotly_chart(fig_spark, width="stretch")

    # Batch run lookup (was an N+1 get_run_by_id per summary).
    run_lookup = {}
    if df_runs is not None:
        run_lookup = {r["id"]: r for r in df_runs.to_dict("records") if r.get("id")}

    st.markdown("### Chronological Summaries (Newest First)")
    from core.summariser import ensure_extractive_summary
    for summary in history_summaries:
        run_record = run_lookup.get(summary.get("run_id"))
        if run_record is None:
            run_record = supabase.get_run_by_id(summary["run_id"]) or {}
        raw_date = run_record.get("run_timestamp", run_record.get("run_date", "Unknown Date"))
        disp_date = format_display_timestamp(raw_date)
        s = ensure_extractive_summary(summary, supabase, summary.get("run_id", ""), selected)
        with st.expander(f"📅 Run Date: {disp_date} ({s.get('article_count', 0)} articles)"):
            st.markdown(f"**The Signal:** {sanitize_summary_html(s.get('what_is_happening', ''))}")
            st.markdown(f"**Significance:** {s.get('why_it_matters', '')}")
            st.markdown(f"**Watchlist:** {s.get('what_to_watch', '')}")


def main() -> None:
    """Main trend analytics page."""
    check_and_show_bg_status()
    render_sidebar_nav(current="trends")

    st.title("📈 Trend Analytics")
    st.markdown("### Baseline, Emerging Trends & Longitudinal Arcs")
    st.divider()

    supabase = get_supabase_manager()
    using_supabase = supabase.is_available()

    df_all, df_runs = _load_theme_matrix(supabase, using_supabase)
    if df_all is None:
        st.info("No historical runs found. Run the intelligence pipeline to accumulate data.")
        return

    latest_run_ts = ""
    if df_runs is not None and not df_runs.empty:
        latest_run_ts = str(
            df_runs.sort_values("run_timestamp").iloc[-1].get("run_timestamp", "")
        )
    elif not df_all.empty:
        latest_run_ts = str(
            df_all.sort_values("timestamp").iloc[-1].get("timestamp", "")
        )

    # Micro-runs (e.g. 2 articles) read as 100% one theme; exclude them from
    # trend math, but never blank the page if a window has only micro-runs.
    df_trend = df_all[df_all["total"] >= MIN_RUN_ARTICLES].copy()
    if df_trend.empty:
        df_trend = df_all.copy()

    # Sage's cross-theme landscape briefing leads the page: it is the
    # human-readable narrative that frames the rest of the analytics.
    _render_landscape_briefing(supabase, using_supabase, latest_run_ts)
    st.divider()
    _render_monthly_arcs(supabase, using_supabase)
    st.divider()
    _render_momentum(df_all, df_trend)
    _render_baseline_emerging(supabase, using_supabase, latest_run_ts)
    _render_drilldown(supabase, using_supabase, df_trend, df_runs)


if __name__ == "__main__":
    main()