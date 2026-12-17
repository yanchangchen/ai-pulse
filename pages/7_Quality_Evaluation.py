"""
AI Pulse - Quality Evaluation Page
On-demand view of 7 quality metrics (Categoriser, Faithfulness, Uniqueness,
Grounding, Structural Compliance, Coverage, and Temporal Coherence) produced by
LLM judge agents and sub-millisecond deterministic checkers in core/evaluator.py,
plus the rolling chat-time Sage faithfulness baseline and the pipeline tuner.
"""

from __future__ import annotations

import time
from datetime import datetime

import streamlit as st
import pandas as pd
import plotly.graph_objects as go
import plotly.express as px

from config.settings import EVALUATION_JUDGE_MODELS, QUALITY_THRESHOLD
from config.themes import THEME_ORDER
from core.supabase_client import get_supabase_manager
from core.shared_sidebar import render_sidebar_nav
from core.bg_refresher import check_and_show_bg_status
from core.eval_controller import EvaluationRunner, load_checkpoint
from core.evaluator import consume_judge_events

from core.design_system import apply_design_system

st.set_page_config(page_title="Quality Evaluation - AI Pulse", page_icon="🔬", layout="wide")

# Apply central design system
apply_design_system()


# ---------------------------------------------------------------------------
# Copy-to-clipboard formatters
# ---------------------------------------------------------------------------

def _format_theme_suggestion_for_file(theme: str, items: list) -> str:
    """Format suggested keywords as a Python dict snippet ready to paste
    into ``config/themes.py`` under the ``THEMES`` definition.

    Example output::

        # THEMES["AI Security & Trust"] additions
        THEMES["AI Security & Trust"]["keywords"].update({
            "prompt injection": 3,
            "agent hijack": 2,
            "model theft": 1,
        })
    """
    lines = [f'# THEMES["{theme}"] additions',
             f'THEMES["{theme}"]["keywords"].update({{']
    for it in items:
        term = (it.get("term") or "").replace('"', '\\"')
        weight = int(it.get("weight") or 2)
        lines.append(f'    "{term}": {weight},')
    lines.append("})")
    return "\n".join(lines)


def _apply_watchlist_terms(items: list) -> tuple:
    """Apply approved watchlist suggestions as theme keywords (closed loop).

    Maps each term to a theme via the category→theme map (classifier
    fallback for unknown categories), skips terms that are already theme
    keywords, and persists via ``add_keywords_to_theme`` (in-memory +
    custom_keywords.json + Supabase custom_keywords).  Returns
    ``(applied_count, applied_terms)``.
    """
    from core.classifier import (
        WATCHLIST_TERM_APPLY_WEIGHT,
        map_watchlist_term_to_theme,
        parse_watchlist_category,
    )
    from config.themes import add_keywords_to_theme, get_all_keywords

    existing = get_all_keywords()
    payload: dict = {}
    applied_terms: list = []
    for it in items:
        term = (it.get("term") or "").strip()
        if not term or term.lower() in existing:
            continue
        category = parse_watchlist_category(it.get("reason") or "")
        theme = map_watchlist_term_to_theme(category, term)
        payload.setdefault(theme, {})[term] = WATCHLIST_TERM_APPLY_WEIGHT
        applied_terms.append(term)
    for theme, kws in payload.items():
        add_keywords_to_theme(theme, kws)
    return len(applied_terms), applied_terms


def _watchlist_target_theme(item: dict) -> str:
    """Resolve the theme an apply would target, for display before approval."""
    from core.classifier import map_watchlist_term_to_theme, parse_watchlist_category

    term = (item.get("term") or "").strip()
    category = parse_watchlist_category(item.get("reason") or "")
    return map_watchlist_term_to_theme(category, term) if term else ""

# ---------------------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------------------
render_sidebar_nav(current="quality")
check_and_show_bg_status()

# ---------------------------------------------------------------------------
# Page header
# ---------------------------------------------------------------------------
st.title("🔬 Quality Evaluation")
st.caption(
    "Reference-free quality scoring of the AI Pulse pipeline evaluating 7 quality metrics. "
    "Three LLM judge agents run concurrently via ThreadPoolExecutor + Semaphore(3): **Categoriser** (fresh theme re-classification), "
    "**Faithfulness** (fact-checking summary claims against theme-filtered source articles), and **Uniqueness** (pairwise overlap across themes and runs). "
    "Four sub-millisecond deterministic judges run alongside: **Grounding** (verifying further reading citations match source articles), "
    "**Structural Compliance** (section presence, sentence bounds, list formatting), **Coverage** (source article recall), and "
    "**Temporal Coherence** (week-over-week summary evolution)."
)

with st.expander("📖 Guide: How Evaluation Checks Work & In-App Remedy Actions", expanded=False):
    st.markdown("""
    ### ⚙️ Evaluation Suite Architecture
    The evaluation suite runs **7 automated checks** combining **3 concurrent LLM judge agents** (executing in parallel via `ThreadPoolExecutor` + `Semaphore(3)`) with **4 sub-millisecond deterministic judges**:

    - **3 Concurrent LLM Judges**: **Categoriser** (fresh theme re-classification sample), **Faithfulness** (fact-checking summary claims against source articles), and **Uniqueness** (pairwise summary overlap across themes and runs).
    - **4 Deterministic Judges**: **Grounding** (citation verification), **Structural Compliance** (section, sentence, and list formatting bounds), **Coverage** (source article recall), and **Temporal Coherence** (week-over-week summary evolution tracking).

    ---

    ### 📊 Layman & Technical Guide to the 7 Judge Checks

    | Metric | Judge Type | What It Checks (Layman Explanation) | How It Checks (Technical Method) | Target Threshold |
    |---|---|---|---|---|
    | **Categoriser Accuracy** | LLM-as-Judge | Are articles being sorted into the right themes? | Re-classifies a stratified sample of articles via LLM and compares predicted themes against active assignments. | ≥ 80% |
    | **Faithfulness Score** | LLM-as-Judge | Are the generated summaries truthful to the original articles without making things up? | Extracts claims from summary bullet points and uses LLM fact-checking against theme-filtered source article text. | ≥ 80% |
    | **Uniqueness Score** | Hybrid Heuristic + LLM | Are different theme summaries distinct, or are they repeating the same stories across themes/runs? | Performs Jaccard/cosine text overlap filtering; invokes LLM pairwise uniqueness judge when overlap is in ambiguous bands. | ≥ 80% |
    | **Grounding Score** | Deterministic | Do the "Further Reading" links point to real articles fetched in the run? | Cross-references cited titles/links in `further_reading` against the exact set of input source articles. When no citations exist (e.g. legacy rows saved before `supabase/migrations/07_further_reading.sql`), the check reports **Skipped** rather than a vacuous 100%. | 100% |
    | **Structural Compliance** | Deterministic | Is the summary complete and properly shaped? | Validates all 5 persisted sections (`what_is_happening`, `engineering_tradeoffs`, `product_impact`, `what_to_watch`, `further_reading`) are non-empty and prose sections hold 3–7 sentences. Sections absent from a legacy schema are skipped, not failed. | 100% |
    | **Coverage Score** | Deterministic | Did the summary capture key information from all fetched articles, or did it ignore most of them? | Measures source article title/entity token recall across the generated theme summary. | ≥ 70% |
    | **Temporal Coherence** | Deterministic | Is the summary actually updating week-over-week, or is it echoing static past summaries? | Compares active summary against past run summaries to verify evolution claims and flag stale text repetition. | ≥ 75% |

    ---

    ### 🛠️ Guidance on In-App Remedy Actions (No Backend Code Edits Needed)

    When any metric falls below target, you do **not** need to edit backend code. Use the interactive controls built directly into this page:

    1. **⚡ 1-Click "Apply All Suggested Keywords"**:
       - When **Categoriser Accuracy** drops for a weak theme, scroll to the **Keyword Suggestions** section below and click **"⚡ Apply all suggested keywords to [Theme]"** to automatically persist missing terms.
    2. **🎛️ Theme Keyword Manager Tab**:
       - Switch to the **Theme Keyword Manager** standing control tab below to add new terms with custom weights (1–3) or delete weak keywords for any theme (persisted to `config/custom_keywords.json`).
    3. **⚙️ Faithfulness & Summariser Tuner Tab**:
       - Switch to the **Faithfulness & Summariser Tuner** standing control tab below to tune LLM parameters:
         - **Lower Temperature** (`0.1 – 0.2`) to suppress hallucinations.
         - **Reduce Max Output Tokens** to discourage ungrounded narrative filler.
         - **Enable Strict Anti-Hallucination Grounding Mode** to enforce source-article citation rules (persisted to `config/custom_settings.json`).
    4. **📌 Watchlist Term Suggestions**:
       - Click **"⚡ Apply watchlist terms"** in the results panel (or the standing pending-suggestions section below) to map each approved term into the matching theme's keywords (weight 2, persisted to custom keywords) — closing the suggestion loop. Suggestions are deduplicated against existing theme keywords before they are stored.
    """)

# ---------------------------------------------------------------------------
# Supabase availability check
# ---------------------------------------------------------------------------
supabase = get_supabase_manager()
if not supabase.is_available():
    st.error(
        "🚫 **Supabase is not configured.**  Quality Evaluation requires Supabase "
        "to access historical runs.  Set `SUPABASE_URL` and `SUPABASE_KEY` in "
        "your environment and restart the app."
    )
    st.stop()

# ---------------------------------------------------------------------------
# Evaluation history (lazy)
# ---------------------------------------------------------------------------
HISTORY_LIMIT = 12

@st.cache_data(ttl=60, show_spinner=False)
def _cached_history(_supabase, limit: int) -> pd.DataFrame:
    from core.evaluator import load_evaluation_history
    return load_evaluation_history(supabase=_supabase, limit=limit)


@st.cache_data(ttl=60, show_spinner=False)
def _cached_pending_suggestions(_supabase, limit: int = 50) -> list:
    """Pending keyword_suggestions rows (newest first) — the durable copy of
    what the one-time result panel shows, so suggestions survive restarts."""
    from core.quality_schema import fetch_recent_keyword_suggestions
    rows = fetch_recent_keyword_suggestions(_supabase, limit=limit)
    return [r for r in rows if r.get("status") == "pending"]

with st.spinner("Loading evaluation history…"):
    history_df = _cached_history(supabase, HISTORY_LIMIT)


def _render_evaluation_result(report, events: list) -> None:
    """Render a completed evaluation: success banner, classification gate
    waterfall, recommendations, auto-remediation log, keyword suggestions,
    and the history-cache invalidation.  Works for both a fresh run (report
    object in memory) and a resumed persist (report rebuilt from the
    checkpoint — events may then be empty)."""
    llm_calls = sum(1 for e in events if e["judge"] != "uniqueness" or e.get("latency_ms", 0) > 0)
    parse_fail = sum(1 for e in events if not e.get("parse_ok"))
    latencies = [e["latency_ms"] for e in events if e.get("latency_ms", 0) > 0]
    mean_lat = int(sum(latencies) / len(latencies)) if latencies else 0
    raw_m = getattr(report, "raw_metrics", {}) or {}
    judge_mode = raw_m.get("judge_selection", "all")

    if judge_mode == "deterministic":
        st.success(
            f"✅ Evaluation complete (4 Deterministic Judges Only) — "
            f"grounding {report.grounding_score:.0%}, "
            f"structural compliance {report.structural_compliance_score:.0%}, "
            f"coverage {report.coverage_score:.0%}, "
            f"temporal coherence {report.temporal_coherence_score:.0%}."
        )
    elif judge_mode == "llm":
        st.success(
            f"✅ Evaluation complete (3 LLM Judges Only) — "
            f"classifier {report.classifier_score:.0%}, "
            f"faithfulness {report.faithfulness_score:.0%}, "
            f"uniqueness {report.uniqueness_score:.0%}."
        )
    else:
        st.success(
            f"✅ Evaluation complete (All 7 Judges) — "
            f"classifier {report.classifier_score:.0%}, "
            f"faithfulness {report.faithfulness_score:.0%}, "
            f"uniqueness {report.uniqueness_score:.0%}, "
            f"grounding {report.grounding_score:.0%}, "
            f"coverage {report.coverage_score:.0%}."
        )

    judge_model_used = raw_m.get("judge_model", "auto")
    model_note = (
        f" • judge model: {judge_model_used}"
        if judge_mode != "deterministic" else ""
    )
    st.caption(
        f"Judge events: {len(events)} • LLM calls: ~{llm_calls} • "
        f"parse failures: {parse_fail} • mean latency: {mean_lat} ms"
        f"{model_note}"
    )

    # Render Classification Waterfall Gate Breakdown
    gates = raw_m.get("classifier_gates")
    if not gates:
        from core.classifier import get_latest_gate_stats
        gates = get_latest_gate_stats()

    if isinstance(gates, dict) and gates.get("total", 0) > 0:
        tot = gates["total"]
        p1 = gates.get("gate_1_keyword", 0)
        p2 = gates.get("gate_2_tfidf", 0)
        # NB: the classifier emits "gate_3_llm" — reading the old
        # key silently rendered Pass 3 as 0.
        p3 = gates.get("gate_3_llm", 0)
        p4 = gates.get("gate_4_heuristic", 0)

        st.markdown("##### 🚪 Classifier Gate Breakdown (4-pass routing)")
        gc1, gc2, gc3, gc4 = st.columns(4)
        gc1.metric("Pass 1: Keyword", f"{p1}/{tot}", f"{p1/tot:.0%}" if tot else "0%")
        gc2.metric("Pass 2: TF-IDF", f"{p2}/{tot}", f"{p2/tot:.0%}" if tot else "0%")
        gc3.metric("Pass 3: LLM", f"{p3}/{tot}", f"{p3/tot:.0%}" if tot else "0%")
        gc4.metric("Pass 4: Heuristic", f"{p4}/{tot}", f"{p4/tot:.0%}" if tot else "0%")
    if report.recommendations:
        for rec in report.recommendations:
            if rec.startswith("⚠️"):
                st.warning(rec)
            else:
                st.success(rec)

    # Auto-remediation actions taken during this evaluation (opt-in).
    rem = (getattr(report, "raw_metrics", {}) or {}).get("auto_remediation") or {}
    if rem.get("applied") or rem.get("rolled_back"):
        st.markdown("#### 🤖 Auto-remediation actions")
        for a in rem.get("rolled_back", []):
            st.warning(
                f"↩️ Rolled back **{len(a.get('terms', []))} keyword(s)** for "
                f"**{a.get('theme')}** — score {a.get('current_score', 0):.0%} fell below "
                f"baseline {a.get('baseline_score', 0):.0%}: "
                f"`{', '.join(a.get('terms', []))}`"
            )
        for a in rem.get("applied", []):
            if a.get("action") == "apply_keywords":
                terms = a.get("terms", {})
                st.info(
                    f"⚡ Applied **{len(terms)} keyword(s)** to **{a.get('theme')}** "
                    f"(baseline {a.get('baseline_score', 0):.0%}, will roll back if the "
                    f"score drops next evaluation): "
                    f"`{', '.join(f'{t} (wt {w})' for t, w in terms.items())}`"
                )
            elif a.get("action") == "tune_summariser_faithfulness":
                st.info(
                    f"⚙️ Faithfulness remedy (score {a.get('trigger_score', 0):.0%}): "
                    f"strict grounding → **{a['new']['strict_faithfulness_mode']}**, "
                    f"temperature → **{a['new']['temperature']}**"
                )
            elif a.get("action") == "raise_max_tokens":
                st.info(
                    f"⚙️ Coverage remedy (score {a.get('trigger_score', 0):.0%}): "
                    f"max tokens {a['previous']['max_tokens']} → "
                    f"**{a['new']['max_tokens']}**"
                )

    kw = getattr(report, "keyword_suggestions", None)
    if isinstance(kw, dict) and (
        kw.get("theme_suggestions") or kw.get("watchlist_suggestions")
    ):
        st.markdown("#### 🧠 Suggested theme keywords")
        theme_map = kw.get("theme_suggestions") or {}
        for theme, items in theme_map.items():
            if not items:
                continue
            with st.expander(f"📁 {theme} — {len(items)} new keyword(s)", expanded=True):
                rows_text = "| term | weight | reason |\n|---|---|---|\n"
                kw_payload = {}
                for it in items:
                    term = (it.get("term") or "").replace("|", "\\|")
                    weight = int(it.get("weight") or 2)
                    reason = (it.get("reason") or "").replace("|", "\\|").replace("\n", " ")
                    rows_text += f"| {term} | {weight} | {reason} |\n"
                    if it.get("term"):
                        kw_payload[it["term"]] = weight
                st.markdown(rows_text)

                # Per-term selection: apply or dismiss any subset (default
                # all — preserves the old bulk behaviour).
                _terms = list(dict.fromkeys(it["term"] for it in items if it.get("term")))
                _sel = st.multiselect(
                    "Terms to act on:", _terms, default=_terms,
                    key=f"sel_kw_{theme}",
                )
                _bc1, _bc2 = st.columns(2)
                if _bc1.button(f"⚡ Apply selected ({len(_sel)}) to {theme}", key=f"btn_apply_kw_{theme}", disabled=not _sel):
                    from config.themes import add_keywords_to_theme
                    _payload = {t: kw_payload[t] for t in _sel if t in kw_payload}
                    add_keywords_to_theme(theme, _payload)
                    st.toast(f"Applied {len(_payload)} keywords to {theme}!", icon="⚡")
                    st.success(f"Successfully added {len(_payload)} keywords to **{theme}** and persisted to custom keywords!")
                    st.rerun()
                if _bc2.button(f"✖ Dismiss selected ({len(_sel)})", key=f"btn_dismiss_kw_{theme}", disabled=not _sel):
                    from core.quality_schema import update_keyword_suggestion_status_by_terms
                    update_keyword_suggestion_status_by_terms(supabase, _sel, "dismissed", kind="theme_keyword")
                    st.toast(f"Dismissed {len(_sel)} suggestions for {theme}.", icon="✖️")
                    st.rerun()

                st.code(
                    _format_theme_suggestion_for_file(theme, items),
                    language="text",
                )
        st.markdown("#### 📡 Suggested watchlist terms")
        watch = kw.get("watchlist_suggestions") or []
        if watch:
            with st.expander(f"📋 {len(watch)} new watchlist term(s)", expanded=True):
                rows_text = "| term | target theme | reason |\n|---|---|---|\n"
                for it in watch:
                    term = (it.get("term") or "").replace("|", "\\|")
                    target = _watchlist_target_theme(it).replace("|", "\\|")
                    reason = (it.get("reason") or "").replace("|", "\\|").replace("\n", " ")
                    rows_text += f"| {term} | {target} | {reason} |\n"
                st.markdown(rows_text)
                _wterms = list(dict.fromkeys(it["term"] for it in watch if it.get("term")))
                _wsel = st.multiselect(
                    "Terms to act on:", _wterms, default=_wterms,
                    key="sel_watch_fresh",
                )
                _wc1, _wc2 = st.columns(2)
                if _wc1.button(f"⚡ Apply selected ({len(_wsel)})", key="btn_apply_watch", disabled=not _wsel):
                    from core.quality_schema import update_keyword_suggestion_status_by_terms
                    _sel_set = set(_wsel)
                    applied, applied_terms = _apply_watchlist_terms(
                        [it for it in watch if it.get("term") in _sel_set]
                    )
                    if applied:
                        # Mark the rows this evaluation just inserted (matched
                        # by term — the fresh panel has no row ids).
                        update_keyword_suggestion_status_by_terms(
                            supabase, applied_terms, "applied"
                        )
                        st.toast(f"Applied {applied} watchlist terms to theme keywords!", icon="⚡")
                    else:
                        st.toast("No new watchlist terms to apply (all already keywords).", icon="ℹ️")
                    st.rerun()
                if _wc2.button(f"✖ Dismiss selected ({len(_wsel)})", key="btn_dismiss_watch", disabled=not _wsel):
                    from core.quality_schema import update_keyword_suggestion_status_by_terms
                    update_keyword_suggestion_status_by_terms(
                        supabase, _wsel, "dismissed", kind="watchlist_term"
                    )
                    st.toast(f"Dismissed {len(_wsel)} watchlist suggestions.", icon="✖️")
                    st.rerun()
        else:
            st.info("No new watchlist terms were suggested.")
    elif isinstance(kw, dict):
        st.caption(
            "ℹ️ No keyword or watchlist suggestions were produced (the "
            "LLM judges may have returned empty responses — check the "
            "live progress panel above or the `logs/app.log` file)."
        )

    # Invalidate the history cache so the new row appears immediately, and
    # the pending-suggestions cache (a completed run inserts new rows).
    _cached_history.clear()
    _cached_pending_suggestions.clear()

# ---------------------------------------------------------------------------
# Run Evaluation & Settings Control Card
# ---------------------------------------------------------------------------
st.subheader("▶ Run Evaluation & Settings")
st.caption("Configure evaluation parameters below and trigger on-demand scoring. Results persist automatically to Supabase.")

with st.container():
    col_cfg1, col_cfg2, col_cfg3, col_cfg4 = st.columns([1.2, 1, 1, 1.2])

    with col_cfg1:
        judge_selection_label = st.selectbox(
            "🎯 Judges to Run",
            options=["All 7 Judges", "3 LLM Judges Only", "4 Deterministic Judges Only"],
            index=0,
            help="Select which judges to evaluate. '3 LLM Judges Only' runs categoriser, faithfulness, and uniqueness; '4 Deterministic Judges Only' runs zero-cost sub-millisecond rule checks without LLM calls.",
            key="cfg_judge_selection",
        )

    with col_cfg2:
        lookback_days = st.selectbox(
            "📅 Lookback Window",
            options=[1, 7, 14, 30],
            index=1,
            format_func=lambda d: f"{d} Day{'s' if d > 1 else ''}",
            help="How far back to look for trend_runs to evaluate.",
            key="cfg_lookback_days",
        )

    with col_cfg3:
        threshold = st.slider(
            "🎯 Threshold Score",
            min_value=0.50,
            max_value=0.99,
            value=QUALITY_THRESHOLD,
            step=0.01,
            format="%.2f",
            help="Scores below this threshold line trigger actionable recommendations.",
            key="cfg_threshold",
        )

    with col_cfg4:
        judge_model_label = st.selectbox(
            "🧠 Judge Model",
            options=["Auto (gateway routing)"] + list(EVALUATION_JUDGE_MODELS.values()),
            index=0,
            help=(
                "Pin every LLM judge call (categoriser, faithfulness, uniqueness, and "
                "keyword suggestions) to ONE model so scores stay comparable across "
                "evaluations — no cross-model fallback mid-run. 'Auto' uses the "
                "gateway's default DeepSeek-first routing chain."
            ),
            key="cfg_judge_model",
        )

judge_map = {
    "All 7 Judges": "all",
    "3 LLM Judges Only": "llm",
    "4 Deterministic Judges Only": "deterministic",
}
judge_selection = judge_map[judge_selection_label]

_judge_model_by_label = {label: key for key, label in EVALUATION_JUDGE_MODELS.items()}
judge_model = _judge_model_by_label.get(judge_model_label)

from core.auto_remediation import is_enabled as _auto_rem_enabled, set_enabled as _auto_rem_set

_auto_on = st.toggle(
    "🤖 Auto-apply remediations after each evaluation",
    value=_auto_rem_enabled(),
    help=(
        "Bounded and reversible. When metrics fall below the threshold: enables Strict "
        "Anti-Hallucination mode and lowers summariser temperature (Faithfulness), raises "
        "the token budget in 500-step increments up to 2500 (Coverage), and applies up to "
        "5 weight-capped keyword suggestions per weak theme (Classifier). Keyword applies "
        "are automatically rolled back if the theme's score drops in the next evaluation. "
        "Every action is recorded in the evaluation's raw metrics for audit."
    ),
    key="cfg_auto_remediation",
)
if _auto_on != _auto_rem_enabled():
    _auto_rem_set(_auto_on)
    st.toast("Auto-remediation " + ("enabled" if _auto_on else "disabled"), icon="🤖")

# Phase 8.2: Sage grounding guard — the agent-side counterpart, checked
# after every chat-time judgment (no evaluation run needed).
from core.sage_guard import is_enabled as _sage_guard_enabled, set_enabled as _sage_guard_set

_sage_guard_on = st.toggle(
    "🛡️ Sage grounding guard (auto-tighten when faithfulness dips)",
    value=_sage_guard_enabled(),
    help=(
        "Closes Sage's improvement loop. When the rolling mean of the last 20 judged "
        "replies drops below 80% (min 10 judgments): engages a strict cite-or-drop "
        "mandate and caps Sage's temperature at 0.2 in BOTH answer modes. Auto-reverts "
        "when the rolling mean recovers to 85% (hysteresis prevents oscillation). "
        "Every action is audited in app_settings (sage_grounding_state)."
    ),
    key="cfg_sage_guard",
)
if _sage_guard_on != _sage_guard_enabled():
    _sage_guard_set(_sage_guard_on)
    st.toast("Sage grounding guard " + ("armed" if _sage_guard_on else "disabled"), icon="🛡️")

try:
    from core.sage_guard import _load_state as _guard_state
    _gs = _guard_state()
    if _gs.get("strict"):
        st.warning(
            f"🛡️ Guard ACTIVE: strict grounding engaged at rolling mean "
            f"{_gs.get('trigger_mean', 0):.0%} ({_gs.get('applied_at', '')[:16]}). "
            f"Auto-reverts at ≥85%."
        )
    elif _gs.get("history"):
        _last = _gs["history"][-1]
        st.caption(
            f"🛡️ Guard last action: {_last.get('action')} at rolling "
            f"{_last.get('rolling_mean', 0):.0%} ({_last.get('at', '')[:16]})"
        )
except Exception:
    pass

st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
# ---------------------------------------------------------------------------
# Run / pause / resume controls.  The worker thread lives in
# core.eval_controller.EvaluationRunner and survives page navigation and
# reruns — this page just reattaches to its status on every rerun.
# ---------------------------------------------------------------------------
runner_status = EvaluationRunner.get_status()
ckpt = load_checkpoint()

run_label = f"🚀 Run Evaluation Now ({judge_selection_label})"
if ckpt is not None and ckpt.get("status") != "completed":
    run_label += " — discards paused run"
run_now = st.button(
    run_label,
    type="primary",
    width="stretch",
    key="run_quality_eval_btn",
)

if run_now:
    if EvaluationRunner.is_running():
        st.toast("An evaluation is already running.", icon="⏳")
    else:
        started = EvaluationRunner.start(
            {
                "run_ids": [],
                "lookback_days": lookback_days,
                "threshold": threshold,
                "judge_selection": judge_selection,
                "judge_model": judge_model,
            },
            supabase=supabase,
        )
        if not started:
            st.error("Could not start the evaluation (see status above).")
        else:
            st.session_state["eval_progress"] = {"events": []}
            st.session_state["eval_result_rendered_for"] = None
    st.rerun()

progress_state = st.session_state.setdefault("eval_progress", {"events": []})


def _render_judge(col, name: str, items: list) -> None:
    done = len(items)
    ok = sum(1 for i in items if i.get("parse_ok"))
    scores = [i["score"] for i in items if i.get("score") is not None]
    mean_s = sum(scores) / len(scores) if scores else 0.0
    lat = [i["latency_ms"] for i in items if i.get("latency_ms")]
    mean_lat = sum(lat) / len(lat) if lat else 0
    with col:
        st.metric(name, f"{done} done", delta=f"ok {ok}/{done}")
        st.progress(min(1.0, done / max(1, 20)))
        st.caption(f"mean score {mean_s:.2f} • mean latency {int(mean_lat)} ms")


if runner_status["is_running"]:
    # --- Live progress panel (reattaches on every rerun) ---
    events = consume_judge_events()
    if events:
        progress_state["events"] = (progress_state["events"] + events)[-200:]
    evs = progress_state["events"]

    eff_status = runner_status["status"]
    if eff_status == "pausing":
        st.info("⏸ Pausing — the item currently being judged will finish and be saved first…")
    elif eff_status == "awaiting_db":
        db_err = runner_status.get("db_error") or (ckpt or {}).get("db_error")
        msg = (
            "🗄️ Database unavailable — the finished report is safe on disk and "
            "the final save retries automatically until the database recovers."
        )
        if db_err:
            msg += f"\n\nLast insert error: `{db_err}`"
        st.warning(msg)
    else:
        st.caption(
            "Auto-refreshing every ~2 s while judges run.  Progress is "
            "checkpointed — you can leave this page and come back."
        )

    st.markdown("#### 🔍 Live Judge Progress")
    col_cat, col_faith, col_uniq = st.columns(3)
    _render_judge(col_cat, "Categoriser", [e for e in evs if e["judge"] == "categoriser"])
    _render_judge(col_faith, "Faithfulness", [e for e in evs if e["judge"] == "faithfulness"])
    _render_judge(col_uniq, "Uniqueness", [e for e in evs if e["judge"] == "uniqueness"])
    recent = evs[-50:]
    if recent:
        df = pd.DataFrame(recent)
        df["ts"] = pd.to_datetime(df["ts"], unit="s").dt.strftime("%H:%M:%S")
        df = df[["ts", "judge", "run_id", "item_id", "latency_ms", "parse_ok", "score"]]
        st.dataframe(df, hide_index=True, width="stretch")

    if st.button("⏸ Pause Evaluation", key="btn_pause_eval"):
        EvaluationRunner.request_pause()
        st.toast("Pause requested — finishing the current item…", icon="⏸️")
    # Rerun-based refresh loop: re-renders every ~2 s so the Pause button
    # stays clickable (a blocking poll loop would freeze all widgets).
    time.sleep(2)
    st.rerun()
elif runner_status["status"] == "completed":
    report = runner_status.get("report")
    if (
        report is not None
        and st.session_state.get("eval_result_rendered_for") != report.generated_at
    ):
        _render_evaluation_result(report, progress_state["events"])
        st.session_state["eval_result_rendered_for"] = report.generated_at
        # The render cleared the history cache; re-fetch NOW so the
        # "Latest Scores" section below shows the new row in this same
        # render instead of one rerun later.
        history_df = _cached_history(supabase, HISTORY_LIMIT)
elif ckpt is not None:
    ckpt_status = ckpt.get("status")
    if ckpt_status == "completed":
        st.success(
            f"✅ The last evaluation was saved to Supabase "
            f"(row {ckpt.get('db_row_id')})."
        )
        if st.button("🗑 Clear note", key="btn_clear_completed"):
            EvaluationRunner.discard()
            st.rerun()
    else:
        # Paused, interrupted (checkpoint "running" with no live thread =
        # process restart mid-run), or left waiting on the database.
        done = sum(
            sum(len(items) for items in runs.values())
            for runs in (ckpt.get("item_results") or {}).values()
        )
        cfg = ckpt.get("config") or {}
        phase = ckpt.get("phase") or "judges"
        phase_label = {
            "judges": "LLM judges", "keywords": "keyword suggestions",
            "persist": "final save",
        }.get(phase, phase)
        if ckpt_status == "running":
            title = "⚡ Interrupted evaluation found (the app restarted mid-run)."
        elif ckpt_status == "awaiting_db":
            title = "🗄️ Paused while waiting for the database to recover."
        else:
            title = "⏸ Paused evaluation found."
        st.warning(
            f"{title}  **{done} item(s)** already judged ({phase_label} phase). "
            f"Resuming continues with the original settings — lookback "
            f"{cfg.get('lookback_days')} day(s), judges "
            f"“{cfg.get('judge_selection')}”, model "
            f"{cfg.get('judge_model') or 'auto'} — and re-judges only what "
            f"isn't already checkpointed."
        )
        err = ckpt.get("error")
        if err:
            st.error(f"The previous attempt failed: {err}")
        rc1, rc2 = st.columns(2)
        if rc1.button("▶ Resume Evaluation", key="btn_resume_eval", type="primary", width="stretch"):
            if EvaluationRunner.resume(supabase=supabase):
                st.session_state["eval_progress"] = {"events": []}
                st.rerun()
        if rc2.button("🗑 Discard Paused Run", key="btn_discard_eval", width="stretch"):
            EvaluationRunner.discard()
            st.rerun()

if runner_status["status"] == "failed" and ckpt is None:
    st.error(f"❌ Evaluation failed: {runner_status.get('error')}")

# ---------------------------------------------------------------------------
# Pending keyword suggestions (persisted in Supabase — survives restarts)
# ---------------------------------------------------------------------------
# The one-time result panel above only lives in the session that ran the
# evaluation; this standing section re-surfaces every pending suggestion
# row from the keyword_suggestions table, so nothing is lost across
# restarts or redeploys.
_pending_suggestions = _cached_pending_suggestions(supabase)
if _pending_suggestions:
    from core.quality_schema import update_keyword_suggestion_status

    st.divider()
    st.markdown("#### 💡 Pending keyword suggestions")
    st.caption(
        "Suggested by past evaluations and classifier runs, stored in "
        "Supabase so they survive app restarts. Apply adds them to the "
        "theme's keywords (watchlist terms are mapped to the closest theme, "
        "weight 2); everything is synced to the custom_keywords table."
    )
    _theme_groups: dict = {}
    _watch_rows: list = []
    for _r in _pending_suggestions:
        if _r.get("kind") == "theme_keyword" and _r.get("theme_name"):
            _theme_groups.setdefault(_r["theme_name"], []).append(_r)
        elif _r.get("kind") == "watchlist_term":
            _watch_rows.append(_r)

    for _theme, _rows in _theme_groups.items():
        with st.expander(f"📁 {_theme} — {len(_rows)} pending term(s)"):
            _rows_text = "| term | weight | reason |\n|---|---|---|\n"
            _kw_payload: dict = {}
            _ids = [r.get("id") for r in _rows if r.get("id")]
            for _r in _rows:
                _term = (_r.get("term") or "").replace("|", "\\|")
                _weight = int(_r.get("suggested_weight") or 2)
                _reason = (_r.get("reason") or "").replace("|", "\\|").replace("\n", " ")
                _rows_text += f"| {_term} | {_weight} | {_reason} |\n"
                if _r.get("term"):
                    _kw_payload[_r["term"]] = _weight
            st.markdown(_rows_text)
            # Per-term selection (default all = the old bulk behaviour).
            _pterms = list(dict.fromkeys(r["term"] for r in _rows if r.get("term")))
            _psel = st.multiselect(
                "Terms to act on:", _pterms, default=_pterms,
                key=f"sel_pend_{_theme}",
            )
            _psel_set = set(_psel)
            _sel_ids = [r["id"] for r in _rows if r.get("id") and r.get("term") in _psel_set]
            _bc1, _bc2 = st.columns(2)
            if _bc1.button(f"⚡ Apply selected ({len(_psel)}) to {_theme}", key=f"btn_pend_apply_{_theme}", disabled=not _psel):
                from config.themes import add_keywords_to_theme
                add_keywords_to_theme(_theme, {t: w for t, w in _kw_payload.items() if t in _psel_set})
                update_keyword_suggestion_status(supabase, _sel_ids, "applied")
                _cached_pending_suggestions.clear()
                st.toast(f"Applied {len(_psel)} keywords to {_theme}!", icon="⚡")
                st.rerun()
            if _bc2.button(f"✖ Dismiss selected ({len(_psel)})", key=f"btn_pend_dismiss_{_theme}", disabled=not _psel):
                update_keyword_suggestion_status(supabase, _sel_ids, "dismissed")
                _cached_pending_suggestions.clear()
                st.toast(f"Dismissed {len(_psel)} suggestions for {_theme}.", icon="✖️")
                st.rerun()

    if _watch_rows:
        with st.expander(f"📋 {len(_watch_rows)} pending watchlist term(s)"):
            _rows_text = "| term | target theme | reason |\n|---|---|---|\n"
            _ids = [r.get("id") for r in _watch_rows if r.get("id")]
            for _r in _watch_rows:
                _term = (_r.get("term") or "").replace("|", "\\|")
                _target = _watchlist_target_theme(_r).replace("|", "\\|")
                _reason = (_r.get("reason") or "").replace("|", "\\|").replace("\n", " ")
                _rows_text += f"| {_term} | {_target} | {_reason} |\n"
            st.markdown(_rows_text)
            _wpterms = list(dict.fromkeys(r["term"] for r in _watch_rows if r.get("term")))
            _wpsel = st.multiselect(
                "Terms to act on:", _wpterms, default=_wpterms,
                key="sel_pend_watch",
            )
            _wpsel_set = set(_wpsel)
            _wsel_ids = [r["id"] for r in _watch_rows if r.get("id") and r.get("term") in _wpsel_set]
            _bc1, _bc2 = st.columns(2)
            if _bc1.button(f"⚡ Apply selected ({len(_wpsel)})", key="btn_pend_apply_watch", disabled=not _wpsel):
                _applied, _ = _apply_watchlist_terms(
                    [r for r in _watch_rows if r.get("term") in _wpsel_set]
                )
                update_keyword_suggestion_status(supabase, _wsel_ids, "applied")
                _cached_pending_suggestions.clear()
                if _applied:
                    st.toast(f"Applied {_applied} watchlist terms to theme keywords!", icon="⚡")
                else:
                    st.toast("No new watchlist terms to apply (all already keywords).", icon="ℹ️")
                st.rerun()
            if _bc2.button(f"✖ Dismiss selected ({len(_wpsel)})", key="btn_pend_dismiss_watch", disabled=not _wpsel):
                update_keyword_suggestion_status(supabase, _wsel_ids, "dismissed")
                _cached_pending_suggestions.clear()
                st.toast(f"Dismissed {len(_wpsel)} watchlist suggestions.", icon="✖️")
                st.rerun()


# ---------------------------------------------------------------------------
# Latest scores
# ---------------------------------------------------------------------------
st.divider()
st.subheader("📊 Latest Scores")

if history_df.empty:
    st.info(
        "No quality evaluations yet.  Click **Run evaluation now** above to "
        "produce the first report."
    )
else:
    latest = history_df.iloc[-1]

    raw_m_latest = latest.get("raw_metrics", {}) or {}
    cat_sk = raw_m_latest.get("categoriser", {}).get("skipped", False)
    faith_sk = raw_m_latest.get("faithfulness", {}).get("skipped", False)
    uniq_sk = raw_m_latest.get("uniqueness", {}).get("skipped", False)
    ground_sk = raw_m_latest.get("grounding", {}).get("skipped", False)
    struct_sk = raw_m_latest.get("structural_compliance", {}).get("skipped", False)
    cov_sk = raw_m_latest.get("coverage", {}).get("skipped", False)
    temp_sk = raw_m_latest.get("temporal_coherence", {}).get("skipped", False)

    def _score_tile(col, label: str, score: float, threshold_val: float, skipped: bool = False) -> None:
        with col:
            if skipped:
                st.metric(label, "Skipped", delta="N/A (Skipped)")
                st.progress(0.0)
                st.markdown(
                    "<div style='height:6px;border-radius:3px;background:#555'></div>",
                    unsafe_allow_html=True,
                )
            else:
                pct = max(0.0, min(1.0, float(score)))
                ok = pct >= threshold_val
                color = "#1f9d55" if ok else "#c0392b"
                st.metric(label, f"{pct:.0%}", delta=f"threshold {threshold_val:.0%}")
                st.progress(pct)
                st.markdown(
                    f"<div style='height:6px;border-radius:3px;background:{color}'></div>",
                    unsafe_allow_html=True,
                )

    cat_raw_latest = raw_m_latest.get("categoriser", {}) or {}
    if cat_raw_latest.get("skipped") and (
        cat_raw_latest.get("quota_exceeded") or cat_raw_latest.get("no_gateway_providers")
    ):
        reason = (
            "The Qwen Cloud rate limit was reached and no gateway provider "
            "could serve the judges."
            if cat_raw_latest.get("quota_exceeded")
            else "The Model Gateway has no providers configured (check GEMINI_API_KEY / "
                 "QWEN_API_KEY in secrets.toml or the environment)."
        )
        st.warning(
            f"**LLM Evaluation Judges Skipped**: {reason} "
            "Evaluation results were compiled using the **4 Deterministic Rule Checks** only.",
            icon="⚠️"
        )

    tab_llm_scores, tab_det_scores = st.tabs(["🤖 LLM Judge Metrics (3)", "⚡ Deterministic Rule Checks (4)"])

    with tab_llm_scores:
        c1, c2, c3 = st.columns(3)
        _score_tile(c1, "Classifier Accuracy", latest["classifier_score"], threshold, skipped=cat_sk)
        _score_tile(c2, "Faithfulness Score", latest["faithfulness_score"], threshold, skipped=faith_sk)
        _score_tile(c3, "Uniqueness Score", latest["uniqueness_score"], threshold, skipped=uniq_sk)

    with tab_det_scores:
        c4, c5, c6, c7 = st.columns(4)
        _score_tile(c4, "Grounding Citation Match", latest.get("grounding_score", 1.0), threshold, skipped=ground_sk)
        _score_tile(c5, "Structural Compliance", latest.get("structural_compliance_score", 1.0), threshold, skipped=struct_sk)
        _score_tile(c6, "Coverage (Article Recall)", latest.get("coverage_score", 1.0), threshold, skipped=cov_sk)
        _score_tile(c7, "Temporal Coherence", latest.get("temporal_coherence_score", 1.0), threshold, skipped=temp_sk)

        cov_raw_data = raw_m_latest.get("coverage", {}) if isinstance(raw_m_latest, dict) else {}
        missed_articles = cov_raw_data.get("missed_articles", [])
        if missed_articles:
            with st.expander(f"⚠️ Coverage Missed Articles ({len(missed_articles)} unmentioned)"):
                st.caption("Articles classified into themes whose key concepts/entities were not detected in generated summaries.")
                for m in missed_articles:
                    theme_badge = f"`{m.get('theme')}`" if m.get("theme") else ""
                    st.markdown(f"• **{m.get('title', 'Unknown')}** {theme_badge}")
                    if m.get("source"):
                        st.caption(f"Source: {m['source']}")
                    if m.get("link"):
                        st.markdown(f"&nbsp;&nbsp;[Read source article →]({m['link']})")

    st.caption(
        f"Generated at: {latest['generated_at']}  •  "
        f"Lookback: {latest.get('lookback_days', '?')} day(s)  •  "
        f"Runs evaluated: {len(latest.get('runs_evaluated', []))}"
    )

    # Recommendations for the latest report
    recs = latest.get("recommendations") or []
    if recs:
        st.subheader("📝 Recommendations (latest)")
        for rec in recs:
            if isinstance(rec, str) and rec.startswith("⚠️"):
                st.warning(rec)
            elif isinstance(rec, str):
                st.success(rec)

# ---------------------------------------------------------------------------
# Shipping gates (Phase 11.4): gate 9 CI band, per-question deltas, and
# the judge calibration status.  Reads the snapshots written by
# core.sage_eval --eval-gate9, core.sage_calibration, and
# core.sage_answerability.
# ---------------------------------------------------------------------------
st.divider()
st.subheader("🚦 Shipping Gates")


def _gate_setting(key: str) -> dict:
    try:
        _mgr = get_supabase_manager()
        if _mgr and _mgr.is_available():
            return _mgr.get_app_setting(key) or {}
    except Exception:
        pass
    return {}


_gate9 = _gate_setting("sage_eval_gate9_latest")
_cal = _gate_setting("sage_calibration_latest")
_ans = _gate_setting("sage_answerability_latest")

if _gate9 and _gate9.get("ran"):
    _decision = str(_gate9.get("decision") or "?")
    _cols = st.columns(4)
    _cols[0].metric("Gate 9 decision", _decision.replace("_", " ").title())
    if _gate9.get("mean_delta") is not None:
        _cols[1].metric("Paired delta (B − A)", f"{float(_gate9['mean_delta']):+.3f}")
    if _gate9.get("ci_low") is not None and _gate9.get("ci_high") is not None:
        _cols[2].metric(
            "95% CI",
            f"[{float(_gate9['ci_low']):+.3f}, {float(_gate9['ci_high']):+.3f}]",
        )
    _cols[3].metric("Paired questions", _gate9.get("n_paired", "?"))

    if _decision == "ship":
        st.success("Significant improvement — the shipping rule allows this change.")
    elif _decision == "block":
        st.error("Significant regression — the shipping rule blocks this change.")
    elif _decision == "do_not_ship_on_null":
        st.warning(
            "No detectable difference. That is not evidence of improvement — "
            "do not flip a default on a null result."
        )
    else:
        st.info("Insufficient paired data for a shipping verdict.")

    if (_gate9.get("mean_delta") is not None
            and _gate9.get("ci_low") is not None
            and _gate9.get("ci_high") is not None):
        _delta = float(_gate9["mean_delta"])
        _fig = go.Figure()
        _fig.add_trace(go.Scatter(
            x=[_delta], y=["B − A"], mode="markers",
            marker=dict(size=13),
            error_x=dict(
                type="data", symmetric=False,
                array=[float(_gate9["ci_high"]) - _delta],
                arrayminus=[_delta - float(_gate9["ci_low"])],
            ),
        ))
        _fig.add_vline(x=0, line_dash="dash", line_color="gray")
        _fig.update_layout(
            height=170, margin=dict(l=10, r=10, t=20, b=10),
            xaxis_title="paired score delta (95% bootstrap CI)",
            yaxis_title="",
        )
        st.plotly_chart(_fig, width="stretch")

    _ab_rows = ((_gate9.get("ab") or {}).get("per_question") or [])
    if _ab_rows:
        _delta_df = pd.DataFrame([{
            "question": r.get("id"),
            "stratum": r.get("stratum"),
            "A mean": r.get("a_mean"),
            "B mean": r.get("b_mean"),
            "delta": r.get("delta"),
            "A errors": "; ".join(r.get("a_errors") or []),
            "B errors": "; ".join(r.get("b_errors") or []),
        } for r in _ab_rows])
        st.caption(
            "Per-question paired deltas (B − A). Rows with a null mean are "
            "excluded infrastructure failures, never zero scores."
        )
        st.dataframe(_delta_df, width="stretch", hide_index=True)
else:
    st.info(
        "No gate 9 run recorded yet. Run "
        "`python -m core.sage_eval --eval-gate9` after a candidate change."
    )

st.markdown("**Calibration status**")
_cal_cols = st.columns(2)
if _cal:
    _kappa = (_cal.get("overall") or {}).get("kappa")
    _cal_cols[0].metric(
        "Judge calibration κ", f"{float(_kappa):.3f}" if _kappa is not None else "-",
    )
    _cal_cols[0].caption(
        f"gate {'PASS' if _cal.get('gate_passed') else 'FAIL'} · "
        f"basis {_cal.get('gate_basis', '?')} · n={_cal.get('n_scored', '?')} · "
        f"{_cal.get('analyzed_at', '')}"
    )
else:
    _cal_cols[0].caption("No judge calibration snapshot recorded.")
if _ans:
    _prec = _ans.get("citation_precision")
    _ref = _ans.get("refusal_accuracy")
    _cal_cols[1].metric(
        "Citation precision",
        f"{float(_prec):.3f}" if _prec is not None else "-",
    )
    _cal_cols[1].caption(
        f"refusal accuracy "
        f"{f'{float(_ref):.3f}' if _ref is not None else '-'} · "
        f"gate {'PASS' if _ans.get('gate_passed') else 'FAIL'}"
        f"{'' if _ans.get('gate_complete', True) else ' (incomplete)'} · "
        f"{_ans.get('analyzed_at', '')}"
    )
else:
    _cal_cols[1].caption("No answerability snapshot recorded.")

# ---------------------------------------------------------------------------
# Sage faithfulness (Phase 2 gate — chat-time judge, not part of the
# weekly evaluation run; rows accumulate in sage_evaluations as Sage replies)
# ---------------------------------------------------------------------------
st.divider()
st.subheader("🔮 Sage Faithfulness (chat-time judge)")

_sage_evals = []
try:
    from core.supabase_client import get_supabase_manager
    _sage_mgr = get_supabase_manager()
    if _sage_mgr and _sage_mgr.is_available():
        _sage_evals = _sage_mgr.get_sage_evaluations(limit=100) or []
except Exception as _e:
    st.caption(f"⚠️ Could not load Sage judgments: {_e}")

if not _sage_evals:
    st.info(
        "No Sage judgments yet.  Each grounded Sage reply (on the **Sage** page, "
        "fast or 🔬 deep-research mode) is judged in the background against the "
        "exact context it was given — ask Sage a few questions to start the "
        "baseline.  Requires `supabase/migrations/13_sage_evaluations.sql`."
    )
else:
    import pandas as _pd

    _sage_df = _pd.DataFrame(_sage_evals)
    _sage_df["created_at"] = _pd.to_datetime(_sage_df["created_at"], errors="coerce")
    _sage_df = _sage_df.sort_values("created_at")
    # Phase 7 mode tag (fast / deep); pre-migration rows are "untagged".
    if "answer_mode" not in _sage_df.columns:
        _sage_df["answer_mode"] = None
    _sage_df["answer_mode"] = _sage_df["answer_mode"].fillna("untagged").replace("", "untagged")

    _mode_counts = _sage_df["answer_mode"].value_counts().to_dict()
    _mode_options = ["All modes"] + [m for m in ("fast", "deep", "untagged") if m in _mode_counts]
    _mode_sel = st.selectbox(
        "Filter by answer mode", _mode_options,
        key="sage_eval_mode_filter", label_visibility="collapsed",
    )
    _view = _sage_df if _mode_sel == "All modes" else _sage_df[_sage_df["answer_mode"] == _mode_sel]
    if len(_mode_counts) > 1:
        _means = " · ".join(
            f"**{m}**: {g.tail(20)['score'].astype(float).mean():.0%} (last {min(20, len(g))})"
            for m, g in _sage_df.groupby("answer_mode")
        )
        st.caption(f"Rolling means by mode — {_means}")

    _ROLLING = 20
    _recent = _view.tail(_ROLLING)
    _mean = float(_recent["score"].astype(float).mean()) if len(_recent) else 0.0
    _ok = _mean >= 0.8

    _m1, _m2 = st.columns([2, 3])
    with _m1:
        st.metric(
            f"Mean (last {len(_recent)} replies{'' if _mode_sel == 'All modes' else ', ' + _mode_sel})",
            f"{_mean:.0%}",
            delta="target ≥ 80%",
            delta_color="normal" if _ok else "inverse",
        )
        st.progress(max(0.0, min(1.0, _mean)))
    with _m2:
        st.line_chart(_view.set_index("created_at")["score"].astype(float))

    st.caption(
        f"{len(_sage_df)} judgments total  •  "
        f"judge model: {_sage_df['judge_model'].dropna().iloc[-1] if _sage_df['judge_model'].notna().any() else 'auto'}  •  "
        "each reply scored against the wiki/article context it actually received "
        "(fast and 🔬 deep-research replies share this rolling baseline)"
    )
    st.caption(
        "Controlled before/after gates (tier-aware assembly, deep-research pipeline) "
        "run separately on a fixed macro question set — verdicts and per-question "
        "scores live on the **Eval Sets** page."
    )

    # The actionable payload: what Sage said that its context did not back.
    _with_claims = [
        e for e in _sage_evals
        if isinstance(e.get("unsupported_claims"), list) and e["unsupported_claims"]
        and (_mode_sel == "All modes" or (e.get("answer_mode") or "untagged") == _mode_sel)
    ]
    if _with_claims:
        with st.expander(f"⚠️ Recent unsupported claims ({len(_with_claims)} replies)", expanded=False):
            for e in reversed(_with_claims[-10:]):
                _q = (e.get("question") or "")[:120]
                st.markdown(f"**{_q}** — score {float(e.get('score', 0)):.0%}")
                for claim in e["unsupported_claims"][:5]:
                    st.markdown(f"- 🚩 {claim}")
                st.divider()

# ---------------------------------------------------------------------------
# Deep-research pipeline activity (Phase 7) — reads llm_calls, degrades silent
# ---------------------------------------------------------------------------
st.divider()
st.subheader("🔬 Deep-research pipeline activity")
st.caption(
    "Stage-level activity from the durable llm_calls log (Scout / Analyst / "
    "Fact-Checker). Per-reply flag details live in the Sage page's 🔬 Pipeline "
    "detail expander and in Langfuse traces."
)
_pipe_calls = []
try:
    if _sage_mgr and _sage_mgr.is_available():
        _pipe_calls = _sage_mgr.get_recent_llm_calls(
            task_types=["sage_scout", "sage_analyst", "sage_factcheck"], limit=1000,
        ) or []
except Exception:
    _pipe_calls = []

if not _pipe_calls:
    st.info(
        "No deep-research calls recorded yet — flip the 🔬 Deep research toggle "
        "on the Sage page and ask a multi-month question."
    )
else:
    _pc = pd.DataFrame(_pipe_calls)
    # One correlation_id = one pipeline run; a run is "deep" when it has a
    # Scout call, and "revised" when the Analyst ran twice (draft + revision).
    _runs = [g for _, g in _pc.groupby("correlation_id") if (g["task_type"] == "sage_scout").any()]
    _n_runs = len(_runs)
    _n_revised = sum(1 for g in _runs if int((g["task_type"] == "sage_analyst").sum()) >= 2)
    _run_secs = [float(g["latency_ms"].astype(float).sum()) / 1000.0 for g in _runs]
    _fail_rate = float((~_pc["success"].astype(bool)).mean())

    _p1, _p2, _p3, _p4 = st.columns(4)
    _p1.metric("Deep replies (recent log)", _n_runs)
    _p2.metric(
        "Revision rate",
        f"{(_n_revised / _n_runs):.0%}" if _n_runs else "—",
        help="Share of deep replies where the Fact-Checker flagged claims and the Analyst revised",
    )
    _p3.metric(
        "Mean pipeline latency",
        f"{(sum(_run_secs) / len(_run_secs)):.1f}s" if _run_secs else "—",
    )
    _p4.metric("Stage failure rate", f"{_fail_rate:.1%}")
    _stage_counts = _pc["task_type"].value_counts().to_dict()
    st.caption(
        f"Stage calls in window: scout {_stage_counts.get('sage_scout', 0)} · "
        f"analyst {_stage_counts.get('sage_analyst', 0)} · "
        f"factcheck {_stage_counts.get('sage_factcheck', 0)}"
    )

# ---------------------------------------------------------------------------
# Time-series
# ---------------------------------------------------------------------------
if not history_df.empty and len(history_df) >= 1:
    st.divider()
    st.subheader("📈 Score History")

    # Skipped judges are persisted with a 1.0 placeholder + a "skipped"
    # flag in raw_metrics.  Plotting the placeholder would render a
    # quota-exceeded week as a perfect 100% — mask those points to None
    # so the trend line shows an honest gap instead.
    _RAW_KEY_FOR_METRIC = {
        "classifier_score": "categoriser",
        "faithfulness_score": "faithfulness",
        "uniqueness_score": "uniqueness",
        "grounding_score": "grounding",
        "structural_compliance_score": "structural_compliance",
        "coverage_score": "coverage",
        "temporal_coherence_score": "temporal_coherence",
    }

    def _masked_series(df: pd.DataFrame, score_col: str) -> list:
        import json as _json
        raw_key = _RAW_KEY_FOR_METRIC.get(score_col)
        out = []
        for _, row in df.iterrows():
            val = row.get(score_col)
            raw = row.get("raw_metrics") or {}
            if isinstance(raw, str):
                try:
                    raw = _json.loads(raw)
                except Exception:
                    raw = {}
            skipped = (
                isinstance(raw, dict)
                and raw_key is not None
                and bool((raw.get(raw_key) or {}).get("skipped"))
            )
            out.append(None if skipped or pd.isna(val) else float(val))
        return out

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=history_df["generated_at"],
        y=_masked_series(history_df, "classifier_score"),
        mode="lines+markers",
        name="Classifier",
        line=dict(color="#1f77b4", width=3),
    ))
    fig.add_trace(go.Scatter(
        x=history_df["generated_at"],
        y=_masked_series(history_df, "faithfulness_score"),
        mode="lines+markers",
        name="Faithfulness",
        line=dict(color="#2ca02c", width=3),
    ))
    fig.add_trace(go.Scatter(
        x=history_df["generated_at"],
        y=_masked_series(history_df, "uniqueness_score"),
        mode="lines+markers",
        name="Uniqueness",
        line=dict(color="#ff7f0e", width=3),
    ))
    if "grounding_score" in history_df.columns:
        fig.add_trace(go.Scatter(
            x=history_df["generated_at"],
            y=_masked_series(history_df, "grounding_score"),
            mode="lines+markers",
            name="Grounding",
            line=dict(color="#9467bd", width=2),
        ))
    if "structural_compliance_score" in history_df.columns:
        fig.add_trace(go.Scatter(
            x=history_df["generated_at"],
            y=_masked_series(history_df, "structural_compliance_score"),
            mode="lines+markers",
            name="Structural Compliance",
            line=dict(color="#8c564b", width=2),
        ))
    if "coverage_score" in history_df.columns:
        fig.add_trace(go.Scatter(
            x=history_df["generated_at"],
            y=_masked_series(history_df, "coverage_score"),
            mode="lines+markers",
            name="Coverage",
            line=dict(color="#e377c2", width=2),
        ))
    if "temporal_coherence_score" in history_df.columns:
        fig.add_trace(go.Scatter(
            x=history_df["generated_at"],
            y=_masked_series(history_df, "temporal_coherence_score"),
            mode="lines+markers",
            name="Temporal Coherence",
            line=dict(color="#17becf", width=2),
        ))
    fig.add_hline(
        y=threshold,
        line_dash="dash",
        line_color="red",
        annotation_text=f"threshold {threshold:.0%}",
        annotation_position="top left",
    )
    fig.update_yaxes(range=[0, 1], title="Score")
    fig.update_layout(
        height=400,
        margin=dict(l=10, r=10, t=20, b=20),
        hovermode="x unified",
    )
    st.plotly_chart(fig, width="stretch")

# ---------------------------------------------------------------------------
# Per-theme classifier heatmap
# ---------------------------------------------------------------------------
if not history_df.empty:
    st.divider()
    st.subheader("🧩 Per-Theme Classifier Accuracy")

    # per_theme_classifier is a JSONB dict per row; expand into columns.
    heatmap_rows = []
    for _, row in history_df.iterrows():
        per_theme = row.get("per_theme_classifier") or {}
        if isinstance(per_theme, dict):
            entry = {"generated_at": row["generated_at"]}
            for theme in THEME_ORDER:
                entry[theme] = per_theme.get(theme)
            heatmap_rows.append(entry)

    if heatmap_rows:
        heat_df = pd.DataFrame(heatmap_rows).set_index("generated_at")
        # Only show themes with at least one non-null value
        present = [t for t in THEME_ORDER if t in heat_df.columns and heat_df[t].notna().any()]
        heat_df = heat_df[present]

        if not heat_df.empty:
            fig_h = px.imshow(
                heat_df.T.values,
                x=[t.strftime("%Y-%m-%d %H:%M") if hasattr(t, "strftime") else str(t) for t in heat_df.index],
                y=list(heat_df.columns),
                color_continuous_scale="RdYlGn",
                zmin=0.0,
                zmax=1.0,
                aspect="auto",
                labels=dict(x="Evaluation", y="Theme", color="Score"),
            )
            fig_h.update_layout(height=350, margin=dict(l=10, r=10, t=20, b=20))
            st.plotly_chart(fig_h, width="stretch")
        else:
            st.info("No per-theme classifier data in the current history.")
    else:
        st.info("No per-theme classifier data in the current history.")

# ---------------------------------------------------------------------------
# Raw history table
# ---------------------------------------------------------------------------
if not history_df.empty:
    st.divider()
    st.subheader("📜 Raw History")
    display_cols = [
        "generated_at",
        "lookback_days",
        "threshold",
        "classifier_score",
        "faithfulness_score",
        "uniqueness_score",
    ]
    display_cols = [c for c in display_cols if c in history_df.columns]
    st.dataframe(
        history_df[display_cols].sort_values("generated_at", ascending=False),
        width="stretch",
        hide_index=True,
    )

# ---------------------------------------------------------------------------
# In-App Pipeline Tuner & Keyword Manager (No Backend Editing Required)
# ---------------------------------------------------------------------------
st.divider()
st.subheader("🛠️ In-App Pipeline Tuner & Keyword Manager")
st.caption("Modify taxonomy keywords and tuning parameters directly in the application without editing backend files.")

tab_kw, tab_sum, tab_cls = st.tabs(["🎛️ Theme Keyword Manager", "⚙️ Faithfulness & Summariser Tuner", "🧭 Classification Mode"])

with tab_kw:
    from config.themes import THEMES, THEME_ORDER, add_keywords_to_theme, remove_keyword_from_theme
    from core.classifier import should_suggest_deterministic_mode

    # Suggest switching to deterministic mode if Gate 3 is rarely needed
    if should_suggest_deterministic_mode():
        st.success(
            "💡 **Suggestion:** Recent runs show Gate 3 (LLM classification) catches fewer than 5% of articles. "
            "Consider switching to **Deterministic Mode** in the 🧭 Classification Mode tab to skip LLM classification entirely.",
            icon="🧭",
        )

    selected_theme = st.selectbox("Select Theme to Manage", THEME_ORDER, key="sel_theme_mgr")
    current_keywords = THEMES[selected_theme].get("keywords", {})

    st.markdown(f"#### ➕ Add New Keyword to `{selected_theme}`")
    col_add1, col_add2, col_add3 = st.columns([3, 1, 1])
    with col_add1:
        new_term = st.text_input("Keyword / Phrase", key="txt_new_kw", placeholder="e.g. agentic mesh")
    with col_add2:
        new_weight = st.selectbox("Signal Weight", [1, 2, 3], index=1, format_func=lambda w: f"Weight {w} ({'Generic' if w==1 else 'Strong' if w==2 else 'Specialist'})", key="sel_new_weight")
    with col_add3:
        st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
        if st.button("➕ Add Keyword", key="btn_add_kw", type="primary"):
            if new_term.strip():
                add_keywords_to_theme(selected_theme, {new_term.strip(): new_weight})
                st.toast(f"Added '{new_term.strip()}' (weight {new_weight}) to {selected_theme}!", icon="✅")
                st.rerun()

    st.markdown(f"#### 📋 Current Keywords for `{selected_theme}` ({len(current_keywords)} active)")
    kw_items = sorted(current_keywords.items(), key=lambda kv: (-kv[1], kv[0]))
    cols_per_row = 3
    for i in range(0, len(kw_items), cols_per_row):
        c_group = st.columns(cols_per_row)
        for j, (kw_name, kw_wt) in enumerate(kw_items[i:i+cols_per_row]):
            with c_group[j]:
                col_lbl, col_btn = st.columns([4, 1])
                col_lbl.markdown(f"`{kw_name}` *(wt: {kw_wt})*")
                del_key = f"del_confirm_{selected_theme}_{kw_name}"
                if del_key not in st.session_state:
                    st.session_state[del_key] = False

                if not st.session_state[del_key]:
                    if col_btn.button("❌", key=f"del_{selected_theme}_{kw_name}", help=f"Remove '{kw_name}'"):
                        st.session_state[del_key] = True
                        st.rerun()
                else:
                    if col_btn.button("Confirm Delete?", key=f"confirm_del_{selected_theme}_{kw_name}", type="primary"):
                        remove_keyword_from_theme(selected_theme, kw_name)
                        st.session_state[del_key] = False
                        st.toast(f"Removed '{kw_name}' from {selected_theme}!", icon="🗑️")
                        st.rerun()

with tab_sum:
    from config.settings import get_summariser_settings, update_summariser_settings
    cur_s = get_summariser_settings()

    st.markdown("#### ⚙️ Summariser, Faithfulness & Coverage Tuning")
    st.info("💡 **Coverage Tip**: If **Coverage score** is low (<70%), increase the **Max Predict Token Budget** slider to 2,000–2,500 tokens so the summariser does not cut off or omit source articles.")

    t_strict = st.toggle(
        "🛡️ Enable Strict Anti-Hallucination Grounding Mode",
        value=cur_s.get("strict_faithfulness_mode", False),
        help="Appends strict source-grounding rules to the summariser system prompt."
    )
    s_temp = st.slider(
        "Summariser Temperature",
        min_value=0.0, max_value=1.0, value=float(cur_s.get("temperature", 0.3)), step=0.05,
        help="Lower temperature (e.g. 0.1) produces strictly deterministic outputs and reduces fabrication."
    )
    s_tokens = st.slider(
        "Max Predict Token Budget (Fixes Low Coverage)",
        min_value=500, max_value=3000, value=int(cur_s.get("max_tokens", 1500)), step=100,
        help="Response token budget for output summaries. Increase to 2,000–2,500 tokens if Coverage score is low (<70%)."
    )

    if st.button("💾 Save Tuner Settings", key="btn_save_sum_settings", type="primary"):
        update_summariser_settings(s_temp, s_tokens, t_strict)
        st.toast("Saved summariser, faithfulness & coverage settings!", icon="✅")
        st.success("Updated active summariser tuning parameters successfully!")
        st.rerun()

with tab_cls:
    from config.settings import get_classification_settings, update_classification_settings
    from core.classifier import get_latest_gate_stats, should_suggest_deterministic_mode

    cls_settings = get_classification_settings()
    current_mode = cls_settings.get("classification_mode", "hybrid")

    st.markdown("#### 🧭 Classification Mode")
    st.caption("Control whether the 4-pass classification pipeline uses LLM classification (Gate 3).")

    new_mode = st.radio(
        "Classification Mode",
        options=["hybrid", "deterministic"],
        index=0 if current_mode == "hybrid" else 1,
        format_func=lambda m: f"{'🔀 Hybrid' if m == 'hybrid' else '🧭 Deterministic'} — "
                              f"{'4-pass waterfall (keyword → TF-IDF → LLM → heuristic)' if m == 'hybrid' else '3-pass deterministic (keyword → TF-IDF → heuristic, no LLM)'}",
        help="Hybrid: Uses LLM (Gate 3) for articles that miss keyword/TF-IDF. Deterministic: Skips LLM entirely, uses heuristic fallback only.",
    )

    if new_mode != current_mode:
        if st.button(f"Switch to **{new_mode}** mode", key="btn_switch_cls_mode", type="primary"):
            update_classification_settings(classification_mode=new_mode)
            st.toast(f"Classification mode changed to **{new_mode}**!", icon="✅")
            st.rerun()
    else:
        st.info(f"Current mode: **{current_mode}**")

    # Gate stats from the most recent run
    st.divider()
    st.markdown("#### 📊 Latest Classifier Gate Stats")
    gate_stats = get_latest_gate_stats()
    if gate_stats.get("total", 0) > 0:
        total = gate_stats["total"]
        g1 = gate_stats.get("gate_1_keyword", 0)
        g2 = gate_stats.get("gate_2_tfidf", 0)
        g3 = gate_stats.get("gate_3_llm", 0)
        g4 = gate_stats.get("gate_4_heuristic", 0)
        col_g1, col_g2, col_g3, col_g4 = st.columns(4)
        col_g1.metric("Gate 1 (Keywords)", f"{g1} ({g1/total*100:.0f}%)")
        col_g2.metric("Gate 2 (TF-IDF)", f"{g2} ({g2/total*100:.0f}%)")
        col_g3.metric("Gate 3 (LLM)", f"{g3} ({g3/total*100:.0f}%)")
        col_g4.metric("Gate 4 (Heuristic)", f"{g4} ({g4/total*100:.0f}%)")
    else:
        st.caption("No classification run recorded yet. Run a data refresh to see gate stats.")

    # Gate stats history table
    history = cls_settings.get("gate_stats_history", [])
    if history:
        st.divider()
        st.markdown("#### 📈 Classifier Gate Stats History (last 20 runs)")
        import pandas as pd
        hist_df = pd.DataFrame(history)
        display_cols = [c for c in ["timestamp", "mode", "total", "gate_1_keyword", "gate_2_tfidf", "gate_3_llm", "gate_4_heuristic", "gate3_rate"] if c in hist_df.columns]
        if display_cols:
            st.dataframe(hist_df[display_cols].sort_values("timestamp", ascending=False), use_container_width=True, hide_index=True)

