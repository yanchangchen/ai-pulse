"""
AI Pulse - Sage Page
The dedicated conversational research analyst: chat with persistent
conversations, research-scope control, and an opt-in deep-research
pipeline (Scout -> Analyst -> Fact-Checker, Phase 7).

Extracted from the Memory Wiki page (5_History) 2026-11-28 so Sage has a
focused home; Memory Wiki keeps the Timeline / Compare Runs / monthly
rollups.  See docs/SAGE.md for the full reference.
"""

import streamlit as st
import uuid
from datetime import date, datetime, timedelta

from core.shared_sidebar import render_sidebar_nav
from core.supabase_client import get_supabase_manager
from core.design_system import apply_design_system

# Page configuration
st.set_page_config(
    page_title="Sage - AI Pulse",
    page_icon="🔮",
    layout="wide"
)

apply_design_system()


def _render_sage_article_evidence(articles):
    """Pillar D evidence popover: an accordion under a Sage reply listing the
    article briefs that grounded it (Phase 2.2).

    Each entry links to the original article (links were sanitised to
    http(s) URLs in ``core/sage_agent.py``) and shows the exact snippet Sage
    saw, so every claim is inspectable at the source.  Phase 10.3: when the
    brief was grounded in a retrieved passage, the verbatim excerpt is shown
    as a quote (labelled 📄) instead of the teaser summary.  Renders nothing
    when the reply has no article evidence (e.g. pre-2.2 messages).
    """
    if not articles:
        return
    items = []
    for a in articles:
        title = (a.get("title") or "Untitled article").strip()
        # Escape brackets so a title containing them can't break the
        # Markdown link syntax below.
        title = title.replace("[", "\\[").replace("]", "\\]")
        meta = " · ".join(
            part for part in (a.get("source_name"), a.get("_date")) if part
        )
        passage = (a.get("passage_text") or "").strip()
        snippet = (a.get("snippet") or "").strip()
        link = a.get("link")
        head = f"[{title}]({link})" if link else title
        item = f"- **{head}**" + (f" — {meta}" if meta else "")
        if passage:
            item += f"\n  \n  📄 *Verbatim passage:* “{passage}”"
        elif snippet:
            item += f"\n  \n  {snippet}"
        items.append(item)
    with st.expander(f"📰 Article Evidence ({len(articles)})", expanded=False):
        st.markdown("\n\n".join(items))


def _render_reply_rating(msg, idx):
    """Phase 8.3: 👍/👎 + optional correction on an assistant reply.

    Ratings persist to sage_reply_feedback (Supabase + local fallback) and
    ride on the message dict so they survive conversation reloads.  Down
    ratings with corrections feed the exemplar corpus as negative examples.
    """
    from core.supabase_client import get_supabase_manager
    from core.sage_conversations import save_conversation

    manager = get_supabase_manager()
    rating = msg.get("feedback_rating")
    # Phase 9.5: key widgets by message UUID — index keys collide across
    # thread switches (legacy messages without ids fall back to the index).
    mid = msg.get("id") or idx

    if not rating:
        c_up, c_down, _ = st.columns([1, 1, 6])
        clicked = None
        if c_up.button("👍", key=f"sage_rate_up_{mid}", help="Good, grounded answer"):
            clicked = "up"
        if c_down.button("👎", key=f"sage_rate_down_{mid}", help="Something was wrong — you can add a correction"):
            clicked = "down"
        if clicked:
            # The question this reply answers = nearest preceding user msg.
            question = ""
            for m in reversed(st.session_state.sage_messages[:idx]):
                if m.get("role") == "user":
                    question = m.get("content", "")
                    break
            row = manager.save_sage_reply_feedback(
                question=question or "(unknown question)",
                rating=clicked,
                conversation_id=st.session_state.get("sage_current_conv_id"),
                answer_excerpt=msg.get("content", "")[:300],
                answer_mode=msg.get("answer_mode", ""),
            )
            if row:
                msg["feedback_rating"] = clicked
                msg["feedback_id"] = row.get("id")
                if st.session_state.get("sage_current_conv_id"):
                    _rate_theme = st.session_state.get("sage_selected_theme")
                    save_conversation(
                        messages=st.session_state.sage_messages,
                        conv_id=st.session_state.sage_current_conv_id,
                        title=st.session_state.get("sage_conv_title") or None,
                        theme_filter=None if _rate_theme == "All Themes" else _rate_theme,
                        period_label=st.session_state.get("sage_period_preset"),
                        date_from=st.session_state.get("sage_resolved_date_from"),
                        date_to=st.session_state.get("sage_resolved_date_to"),
                        source_filter=st.session_state.get("sage_resolved_source"),
                    )
                st.toast("Thanks — your rating feeds Sage's improvement loop.", icon="🙏")
                st.rerun()
        return

    st.caption("👍 rated helpful" if rating == "up" else "👎 rated — correction welcome below")
    if rating == "down" and msg.get("feedback_id"):
        with st.expander("✏️ Add a correction (teaches Sage what was wrong)", expanded=False):
            text = st.text_area(
                "What was wrong or missing?",
                value=msg.get("feedback_correction", ""),
                key=f"sage_corr_{mid}",
                height=80,
            )
            if st.button("Save correction", key=f"sage_corr_save_{mid}"):
                if manager.update_sage_reply_feedback_correction(msg["feedback_id"], text):
                    msg["feedback_correction"] = text
                    st.toast("Correction saved — it becomes a negative exemplar.", icon="✏️")
                    st.rerun()


def _render_pipeline_detail(pipe):
    """Phase 7: the deep-research stage breakdown under a reply."""
    sq = pipe.get("sub_queries") or []
    claims = pipe.get("unsupported_claims") or []
    if not pipe.get("factcheck_ok"):
        fc = "checker unavailable (draft published)"
    elif claims:
        fc = f"{len(claims)} claim(s) flagged"
    else:
        fc = "clean"
    rev = " · revised" if pipe.get("revised") else ""
    total_ms = sum(s.get("latency_ms", 0) for s in pipe.get("stages", []))
    st.caption(
        f"🔬 Deep research: {len(sq)} sub-queries · fact-check {fc}{rev} · "
        f"{total_ms / 1000:.1f}s pipeline"
    )
    with st.expander("🔬 Pipeline detail", expanded=False):
        st.markdown("**Scout sub-queries:**")
        for q in sq:
            st.markdown(f"- {q}")
        stages = pipe.get("stages", [])
        if stages:
            rows = "| stage | ok | latency | model |\n|---|---|---|---|\n"
            for s in stages:
                rows += (
                    f"| {s.get('stage', '')} | {'✅' if s.get('ok') else '⚠️'} "
                    f"| {s.get('latency_ms', 0) / 1000:.1f}s | {s.get('model') or '—'} |\n"
                )
            st.markdown(rows)
        if claims:
            st.markdown("**Fact-checker flagged:**")
            for c in claims:
                st.markdown(f"- {c.get('claim', '')} — _{c.get('reason', '')}_")
        ids = []
        if pipe.get("correlation_id"):
            ids.append(f"correlation `{pipe['correlation_id']}`")
        if pipe.get("trace_id"):
            ids.append(f"trace `{pipe['trace_id'][:12]}…`")
        if ids:
            st.caption(" · ".join(ids) + " (llm_calls / Langfuse)")


def _render_run_evidence(msg, supabase):
    """Phase 9.6 (Pillar D beyond Tier-1): inspect the run briefs and monthly
    rollups a reply cited as "[Theme · Run date]" / "[Theme · Month YYYY-MM]".

    On-demand: a button toggles a per-message session flag, and only then
    are the cited blocks fetched (one summaries query per distinct date,
    one rollup fetch) — collapsed history never hits the database.
    """
    from core.sage_agent import parse_reply_citations
    from core.design_system import sanitize_summary_html

    cites = parse_reply_citations(msg.get("content", ""))
    if not cites["runs"] and not cites["months"]:
        return
    mid = msg.get("id") or str(abs(hash(msg.get("content", ""))))
    flag = f"sage_show_runs_{mid}"
    n = len(cites["runs"]) + len(cites["months"])
    if not st.session_state.get(flag):
        if st.button(f"📚 Inspect run/rollup citations ({n})", key=f"sage_runs_btn_{mid}"):
            st.session_state[flag] = True
            st.rerun()
        return

    with st.expander("📚 Run & rollup evidence", expanded=True):
        by_date = {}
        for theme, d in cites["runs"]:
            by_date.setdefault(d, []).append(theme)
        for d in sorted(by_date):
            try:
                rows = supabase.get_summaries_across_runs(date_from=d, date_to=d, limit=50) or []
            except Exception:
                rows = []
            if not isinstance(rows, list):
                rows = []
            for theme in by_date[d]:
                row = next((r for r in rows if r.get("theme_name") == theme), None)
                if row:
                    st.markdown(f"**[{theme}] · Run {d}**")
                    st.markdown(
                        f"*What happened:* {sanitize_summary_html(row.get('what_is_happening', '') or '')}\n\n"
                        f"*Significance:* {sanitize_summary_html(row.get('why_it_matters', '') or '')}\n\n"
                        f"*Watchlist:* {sanitize_summary_html(row.get('what_to_watch', '') or '')}"
                    )
                else:
                    st.caption(f"[{theme}] · Run {d} — not found in the archive")
        if cites["months"]:
            try:
                rollups = supabase.get_monthly_syntheses() or []
            except Exception:
                rollups = []
            if not isinstance(rollups, list):
                rollups = []
            for theme, m in cites["months"]:
                row = next(
                    (r for r in rollups
                     if r.get("theme_name") == theme and r.get("year_month") == m),
                    None,
                )
                if row:
                    st.markdown(f"**[{theme}] · Month {m} (macro rollup)**")
                    st.markdown(sanitize_summary_html(row.get("macro_summary", "") or ""))
                    for ms in (row.get("key_milestones") or [])[:3]:
                        if isinstance(ms, dict) and ms.get("milestone"):
                            st.markdown(f"- {ms.get('date', '')} — {sanitize_summary_html(str(ms['milestone']))}")
                else:
                    st.caption(f"[{theme}] · Month {m} — rollup not found")
        if st.button("Hide evidence", key=f"sage_runs_hide_{mid}"):
            st.session_state[flag] = False
            st.rerun()


def _render_sage(supabase):
    """The Sage chat interface: conversations, scope control, fast/deep modes."""
    from core.sage_agent import (
        SAGE_INTRO, build_wiki_context, chat_with_sage,
        condense_question, is_notice_response, _format_scope,
        suggest_followups,
    )
    from core.sage_pipeline import chat_with_sage_deep
    from core.evaluator import record_sage_faithfulness
    from core.sage_conversations import (
        list_saved_conversations,
        get_conversation,
        save_conversation,
        delete_conversation,
        export_conversation_markdown,
    )
    from config.themes import THEME_ORDER

    # Sage intro banner
    st.markdown(f"""
    <div class="sage-intro">
        <h3>🔮 Sage — AI Research Analyst</h3>
        <p>"{SAGE_INTRO}"</p>
    </div>
    """, unsafe_allow_html=True)

    # Initialise session state keys
    if "sage_messages" not in st.session_state:
        st.session_state.sage_messages = []
    if "sage_current_conv_id" not in st.session_state:
        st.session_state.sage_current_conv_id = None
    if "sage_conv_title" not in st.session_state:
        st.session_state.sage_conv_title = ""
    if "sage_period_preset" not in st.session_state:
        st.session_state.sage_period_preset = "📅 Last 30 Days"
    if "sage_selected_theme" not in st.session_state:
        st.session_state.sage_selected_theme = "All Themes"

    today = date.today()

    # Phase 9.6: apply a pending scope change (starter click) BEFORE any
    # widget is instantiated this run — widget keys are immutable afterwards.
    _pending_period = st.session_state.pop("sage_pending_period", None)
    if _pending_period:
        st.session_state.sage_period_preset = _pending_period
        st.session_state["sage_period_select_input"] = _pending_period

    # Period presets (hoisted so conversation restore can validate against
    # the same option list the scope expander renders).
    period_options = [
        "📅 Last 30 Days",
        "⚡ Last 7 Days",
        f"🍂 Current Month ({today.strftime('%B %Y')})",
        "♾️ Full Archive (All Available Dates)",
        "🗓️ Custom Date Range",
    ]

    # -------------------------------------------------------------------------
    # 1. Conversation Management Bar
    # -------------------------------------------------------------------------
    saved_convs = list_saved_conversations()
    # Phase 9.6: title search keeps the thread selector usable as the
    # archive of conversations grows.
    _conv_search = (st.session_state.get("sage_conv_search") or "").strip().lower()
    if _conv_search:
        saved_convs = [c for c in saved_convs if _conv_search in c.get("title", "").lower()]

    conv_options = {"__active__": f"💬 Current Session ({len(st.session_state.sage_messages)} msgs)"}
    for c in saved_convs:
        title_snippet = c["title"][:38] + ("…" if len(c["title"]) > 38 else "")
        time_snippet = c["updated_at"][:10] if c.get("updated_at") else ""
        conv_options[c["id"]] = f"📁 {title_snippet} ({c['message_count']} msgs · {time_snippet})"

    active_id = st.session_state.sage_current_conv_id or "__active__"
    if active_id not in conv_options:
        active_id = "__active__"

    col_conv_select, col_new, col_save, col_export, col_del, col_rename, col_search = st.columns([3.3, 1.1, 1.2, 1.2, 0.9, 0.8, 0.8])

    with col_conv_select:
        selected_conv_key = st.selectbox(
            "Conversation History",
            options=list(conv_options.keys()),
            format_func=lambda k: conv_options.get(k, k),
            index=list(conv_options.keys()).index(active_id),
            label_visibility="collapsed",
            key="sage_thread_selector",
        )
        if selected_conv_key != active_id and selected_conv_key != "__active__":
            loaded = get_conversation(selected_conv_key)
            if loaded:
                st.session_state.sage_messages = loaded.get("messages", [])
                st.session_state.sage_current_conv_id = loaded.get("id")
                st.session_state.sage_conv_title = loaded.get("title", "")
                # Phase 9.3: restore the exact research scope.  Widget keys
                # are set directly — plain session keys alone lose to the
                # widget's own persisted state on the rerun.
                if loaded.get("theme_filter") and loaded["theme_filter"] in (["All Themes"] + THEME_ORDER):
                    st.session_state.sage_selected_theme = loaded["theme_filter"]
                    st.session_state["sage_theme_select_input"] = loaded["theme_filter"]
                if loaded.get("period_label"):
                    label = loaded["period_label"]
                    # A saved "Current Month (November 2026)" label goes
                    # stale — re-anchor to the current month instead of
                    # silently falling back to Last 30 Days.
                    if label.startswith("🍂 Current Month"):
                        label = f"🍂 Current Month ({today.strftime('%B %Y')})"
                    if label in period_options:
                        st.session_state.sage_period_preset = label
                        st.session_state["sage_period_select_input"] = label
                # Custom ranges restore their exact resolved bounds
                # (date_to is stored exclusive; the UI end date inclusive).
                if loaded.get("date_from"):
                    try:
                        st.session_state["sage_custom_start"] = date.fromisoformat(str(loaded["date_from"])[:10])
                    except ValueError:
                        pass
                if loaded.get("date_to"):
                    try:
                        st.session_state["sage_custom_end"] = date.fromisoformat(str(loaded["date_to"])[:10]) - timedelta(days=1)
                    except ValueError:
                        pass
                if loaded.get("source_filter"):
                    # Applied inside the scope expander once the live source
                    # list is known (a vanished source is simply dropped).
                    st.session_state["sage_pending_source"] = loaded["source_filter"]
                st.rerun()

    with col_new:
        if st.button("➕ New", key="sage_btn_new", help="Start a new blank conversation"):
            st.session_state.sage_messages = []
            st.session_state.sage_current_conv_id = None
            st.session_state.sage_conv_title = ""
            st.rerun()

    with col_save:
        can_save = len(st.session_state.sage_messages) > 0
        save_label = "💾 Update" if st.session_state.sage_current_conv_id else "💾 Save"
        if st.button(save_label, key="sage_btn_save", disabled=not can_save, help="Save conversation to persistent history"):
            # The bar renders before scope resolution — read the resolved
            # scope stashed in session state by the previous run.
            _bar_theme = st.session_state.get("sage_selected_theme")
            saved_id = save_conversation(
                messages=st.session_state.sage_messages,
                conv_id=st.session_state.sage_current_conv_id,
                title=st.session_state.sage_conv_title or None,
                theme_filter=None if _bar_theme == "All Themes" else _bar_theme,
                period_label=st.session_state.sage_period_preset,
                date_from=st.session_state.get("sage_resolved_date_from"),
                date_to=st.session_state.get("sage_resolved_date_to"),
                source_filter=st.session_state.get("sage_resolved_source"),
            )
            st.session_state.sage_current_conv_id = saved_id
            st.toast("✅ Conversation saved!", icon="💾")
            st.rerun()

    with col_export:
        can_export = len(st.session_state.sage_messages) > 0
        if can_export:
            export_title = st.session_state.sage_conv_title or "Sage_Analysis"
            md_text = export_conversation_markdown(
                title=export_title,
                messages=st.session_state.sage_messages,
                theme_filter=st.session_state.sage_selected_theme,
                period_label=st.session_state.sage_period_preset,
                date_from=st.session_state.get("sage_resolved_date_from"),
                date_to=st.session_state.get("sage_resolved_date_to"),
                source_filter=st.session_state.get("sage_resolved_source"),
            )
            st.download_button(
                label="📥 Export",
                data=md_text,
                file_name=f"sage_report_{datetime.now().strftime('%Y%m%d_%H%M')}.md",
                mime="text/markdown",
                help="Download conversation as Markdown report",
                key="sage_btn_export",
            )
        else:
            st.button("📥 Export", disabled=True, key="sage_btn_export_disabled")

    with col_del:
        is_saved = bool(st.session_state.sage_current_conv_id)
        if st.button("🗑️", key="sage_btn_delete", disabled=not is_saved, help="Delete active saved conversation"):
            delete_conversation(st.session_state.sage_current_conv_id)
            st.session_state.sage_messages = []
            st.session_state.sage_current_conv_id = None
            st.session_state.sage_conv_title = ""
            st.toast("Conversation deleted.", icon="🗑️")
            st.rerun()

    with col_rename:
        # Phase 9.6: rename the active thread (auto-titles are often unhelpful
        # for research threads).
        if st.session_state.sage_current_conv_id:
            with st.popover("✏️", help="Rename this conversation"):
                _new_title = st.text_input(
                    "Title",
                    value=st.session_state.sage_conv_title or "",
                    key="sage_rename_input",
                )
                if st.button("Save title", key="sage_rename_save"):
                    _clean = " ".join(_new_title.split())[:80]
                    if _clean:
                        _rn_theme = st.session_state.get("sage_selected_theme")
                        save_conversation(
                            messages=st.session_state.sage_messages,
                            conv_id=st.session_state.sage_current_conv_id,
                            title=_clean,
                            theme_filter=None if _rn_theme == "All Themes" else _rn_theme,
                            period_label=st.session_state.get("sage_period_preset"),
                            date_from=st.session_state.get("sage_resolved_date_from"),
                            date_to=st.session_state.get("sage_resolved_date_to"),
                            source_filter=st.session_state.get("sage_resolved_source"),
                        )
                        st.session_state.sage_conv_title = _clean
                        st.toast("Conversation renamed.", icon="✏️")
                        st.rerun()
        else:
            st.button("✏️", key="sage_rename_disabled", disabled=True, help="Save the conversation first")

    with col_search:
        with st.popover("🔍", help="Filter conversations by title"):
            st.text_input("Search titles", key="sage_conv_search", placeholder="e.g. robotics")
            if st.session_state.get("sage_conv_search"):
                st.caption(f"{len(saved_convs)} match(es)")

    # -------------------------------------------------------------------------
    # 2. Scope & Research Filters (Period, Theme, Source) + Deep-research mode
    # -------------------------------------------------------------------------
    with st.expander("🔭 **Research Scope & Historical Filters**", expanded=False):
        c_period, c_theme, c_src = st.columns(3)

        with c_period:
            # Safety net for a stale Current-Month label reaching the widget
            # (restore normalises it; this covers any other path).
            _preset = st.session_state.sage_period_preset
            if _preset not in period_options and _preset.startswith("🍂 Current Month"):
                _preset = next(o for o in period_options if o.startswith("🍂 Current Month"))
                st.session_state.sage_period_preset = _preset
            current_preset_idx = period_options.index(_preset) if _preset in period_options else 0
            selected_preset = st.selectbox(
                "Time Period",
                period_options,
                index=current_preset_idx,
                key="sage_period_select_input",
            )
            st.session_state.sage_period_preset = selected_preset

        with c_theme:
            all_themes_opt = ["All Themes"] + THEME_ORDER
            theme_choice = st.selectbox(
                "Focus Theme",
                all_themes_opt,
                index=all_themes_opt.index(st.session_state.sage_selected_theme) if st.session_state.sage_selected_theme in all_themes_opt else 0,
                key="sage_theme_select_input",
            )
            st.session_state.sage_selected_theme = theme_choice

        with c_src:
            sources = ["All Sources"]
            if supabase and supabase.is_available():
                unique_sources = supabase.get_unique_sources()
                if unique_sources:
                    sources.extend(unique_sources)
            # Phase 9.3: apply a restored thread's source scope once the live
            # source list is known (dropped silently if the source vanished).
            _pending_src = st.session_state.pop("sage_pending_source", None)
            if _pending_src and _pending_src in sources:
                st.session_state["sage_source_select_input"] = _pending_src
            selected_source = st.selectbox("Source Filter", sources, key="sage_source_select_input")

        # Resolve date boundaries based on preset
        custom_c1, custom_c2 = st.columns(2)
        if selected_preset == "⚡ Last 7 Days":
            resolved_date_from = (today - timedelta(days=7)).strftime("%Y-%m-%d")
            resolved_date_to = (today + timedelta(days=1)).strftime("%Y-%m-%d")
        elif selected_preset == "📅 Last 30 Days":
            resolved_date_from = (today - timedelta(days=30)).strftime("%Y-%m-%d")
            resolved_date_to = (today + timedelta(days=1)).strftime("%Y-%m-%d")
        elif selected_preset.startswith("🍂 Current Month"):
            resolved_date_from = today.replace(day=1).strftime("%Y-%m-%d")
            resolved_date_to = (today + timedelta(days=1)).strftime("%Y-%m-%d")
        elif selected_preset == "♾️ Full Archive (All Available Dates)":
            resolved_date_from = None
            resolved_date_to = None
        else:  # Custom Range
            with custom_c1:
                start_d = st.date_input("From Date", value=today - timedelta(days=60), key="sage_custom_start")
            with custom_c2:
                end_d = st.date_input("To Date", value=today, key="sage_custom_end")
            resolved_date_from = start_d.strftime("%Y-%m-%d")
            resolved_date_to = (end_d + timedelta(days=1)).strftime("%Y-%m-%d")

    # If expander was not rendered/evaluated, fall back to resolved dates
    if "resolved_date_from" not in locals():
        if st.session_state.sage_period_preset == "⚡ Last 7 Days":
            resolved_date_from = (today - timedelta(days=7)).strftime("%Y-%m-%d")
            resolved_date_to = (today + timedelta(days=1)).strftime("%Y-%m-%d")
        elif st.session_state.sage_period_preset == "📅 Last 30 Days":
            resolved_date_from = (today - timedelta(days=30)).strftime("%Y-%m-%d")
            resolved_date_to = (today + timedelta(days=1)).strftime("%Y-%m-%d")
        elif st.session_state.sage_period_preset.startswith("🍂 Current Month"):
            resolved_date_from = today.replace(day=1).strftime("%Y-%m-%d")
            resolved_date_to = (today + timedelta(days=1)).strftime("%Y-%m-%d")
        elif st.session_state.sage_period_preset == "♾️ Full Archive (All Available Dates)":
            resolved_date_from = None
            resolved_date_to = None
        else:
            resolved_date_from = (today - timedelta(days=60)).strftime("%Y-%m-%d")
            resolved_date_to = (today + timedelta(days=1)).strftime("%Y-%m-%d")

    active_theme_filter = None if st.session_state.sage_selected_theme == "All Themes" else st.session_state.sage_selected_theme
    active_source_filter = None if (not 'selected_source' in locals() or selected_source == "All Sources") else selected_source

    # Phase 9.3: the resolved scope — stamped on every turn, persisted with
    # the thread, and readable by the rating widget's save call site.
    st.session_state["sage_resolved_date_from"] = resolved_date_from
    st.session_state["sage_resolved_date_to"] = resolved_date_to
    st.session_state["sage_resolved_source"] = active_source_filter
    active_scope = {
        "theme": active_theme_filter,
        "period": st.session_state.sage_period_preset,
        "date_from": resolved_date_from,
        "date_to": resolved_date_to,
        "source": active_source_filter,
    }

    # Phase 7: opt-in deep-research pipeline (default off — the fast single
    # call stays the default for casual questions).  Persisted per session.
    deep_mode = st.toggle(
        "🔬 Deep research (Scout → Analyst → Fact-Checker)",
        value=False,
        key="sage_deep_mode",
        help="Multi-agent pipeline: the Scout plans sub-queries, retrieval runs "
             "per sub-query, the Analyst drafts, and a Fact-Checker validates "
             "every statement against the context (one bounded revision). "
             "~30-45s per reply vs ~10-20s fast mode. Every stage is traced.",
    )

    # Render Active Scope Badge
    theme_badge = active_theme_filter or "All Themes"
    date_display = f"{resolved_date_from} → {resolved_date_to}" if resolved_date_from else "Full Archive (Chronological)"
    mode_badge = " · 🔬 Deep" if deep_mode else ""
    st.markdown(
        f'<div style="font-size:13px; color:#9aa0a6; padding: 6px 12px; border-radius: 6px; background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.08); margin-bottom: 12px;">'
        f'🔭 <b>Active Scope:</b> <code>{st.session_state.sage_period_preset}</code> ({date_display}) &nbsp;|&nbsp; '
        f'<b>Theme:</b> <code>{theme_badge}</code> &nbsp;|&nbsp; '
        f'<b>Source:</b> <code>{active_source_filter or "All"}</code>{mode_badge}'
        f'</div>',
        unsafe_allow_html=True,
    )

    # If empty conversation, show clickable starter prompts (Phase 9.6)
    if not st.session_state.sage_messages:
        st.markdown(
            '<span style="font-size: 13px; color: #8ab4f8; font-weight: 600;">💡 SUGGESTED QUESTIONS — click to ask:</span>',
            unsafe_allow_html=True,
        )
        _starters = [
            "What were the most important developments across September 2026?",
            "How did reasoning models and latent reasoning evolve recently?",
            "When did we first see autonomous coding agent benchmarks like Terminal-Bench?",
            "What are the major engineering tradeoffs reported in recent model deployments?",
        ]
        _start_cols = st.columns(2)
        for _si, _sq in enumerate(_starters):
            if _start_cols[_si % 2].button(_sq, key=f"sage_starter_{_si}", use_container_width=True):
                st.session_state["sage_pending_question"] = _sq
                # Starters are archive-wide research questions — widen the
                # scope so historical ones ("September 2026") don't intersect
                # the default Last-30-Days window down to nothing.  Widget
                # keys cannot be set after instantiation (the expander already
                # ran) — hand off to the next run's pre-widget hook.
                st.session_state["sage_pending_period"] = "♾️ Full Archive (All Available Dates)"
                st.rerun()

    # Render conversation history
    _retry_clicked = False
    _last_idx = len(st.session_state.sage_messages) - 1
    for _idx, msg in enumerate(st.session_state.sage_messages):
        avatar = "🔮" if msg["role"] == "assistant" else "👤"
        with st.chat_message(msg["role"], avatar=avatar):
            st.markdown(msg["content"])
            if msg["role"] == "assistant" and msg.get("kind") != "notice":
                if msg.get("interpreted_question"):
                    st.caption(f"🔎 Interpreted as: {msg['interpreted_question']}")
                if msg.get("pipeline"):
                    _render_pipeline_detail(msg["pipeline"])
                _render_sage_article_evidence(msg.get("articles"))
                _render_run_evidence(msg, supabase)
                _render_reply_rating(msg, _idx)
                # Phase 9.3: flag replies grounded in a different scope than
                # the current one — their evidence window may no longer apply.
                _msg_scope = msg.get("scope")
                if _msg_scope and _msg_scope != active_scope:
                    st.caption(f"🔭 Answered under a different scope: {_format_scope(_msg_scope)}")
                # Phase 9.6: suggested drill-downs under the LATEST reply only.
                if _idx == _last_idx and msg.get("followups"):
                    _fcols = st.columns(len(msg["followups"]))
                    _mid = msg.get("id") or _idx
                    for _fi, _fq in enumerate(msg["followups"]):
                        if _fcols[_fi].button(f"↳ {_fq}", key=f"sage_followup_{_mid}_{_fi}", use_container_width=True):
                            st.session_state["sage_pending_question"] = _fq
                            st.rerun()
            elif msg.get("kind") == "notice" and _idx == _last_idx:
                # Phase 9.4: retry the failed turn in place — no duplicate
                # user message, the notice is replaced by the new reply.
                if st.button("↻ Retry", key="sage_retry_last", help="Re-run the last question"):
                    _retry_clicked = True

    # Chat input (a clicked starter question feeds the same path)
    user_input = st.chat_input("Ask Sage anything about AI trends...") \
        or st.session_state.pop("sage_pending_question", None)

    _is_retry = False
    if _retry_clicked and not user_input:
        _msgs = st.session_state.sage_messages
        if _msgs and _msgs[-1].get("kind") == "notice":
            _msgs.pop()
        user_input = next(
            (m.get("content") for m in reversed(_msgs) if m.get("role") == "user"), None
        )
        _is_retry = bool(user_input)

    if user_input:
        if not _is_retry:
            # Display user message immediately
            with st.chat_message("user", avatar="👤"):
                st.markdown(user_input)
            st.session_state.sage_messages.append(
                {"role": "user", "content": user_input, "scope": active_scope,
                 "id": str(uuid.uuid4())}
            )
        # Phase 9.5: create/persist the thread BEFORE generation — the user
        # turn survives a refresh, and judge/feedback rows get a real
        # conversation_id from the very first reply.
        if not st.session_state.sage_current_conv_id:
            _first_id = save_conversation(
                messages=st.session_state.sage_messages,
                conv_id=None,
                title=None,
                theme_filter=active_theme_filter,
                period_label=st.session_state.sage_period_preset,
                date_from=resolved_date_from,
                date_to=resolved_date_to,
                source_filter=active_source_filter,
            )
            st.session_state.sage_current_conv_id = _first_id

        # Build context and get Sage's response.  Phase 9.5: deep mode shows
        # live stage progress via st.status; fast mode keeps the spinner.
        with st.chat_message("assistant", avatar="🔮"):
            _status = (
                st.status("Sage is researching (Scout → Analyst → Fact-Checker)...", expanded=True)
                if deep_mode else None
            )
            with (_status if _status is not None else st.spinner("Sage is analyzing the archive...")):
                # Phase 9.2: short anaphoric follow-ups ("what about Gemini?")
                # are rewritten into standalone questions for retrieval only;
                # the conversation and the judge keep the original message.
                retrieval_question = condense_question(st.session_state.sage_messages)
                wiki_ctx = build_wiki_context(
                    supabase=supabase,
                    question=retrieval_question,
                    theme_filter=active_theme_filter,
                    date_from=resolved_date_from,
                    date_to=resolved_date_to,
                    source_filter=active_source_filter,
                )

                if deep_mode:
                    def _progress(label):
                        _status.update(label=label)

                    sage_result = chat_with_sage_deep(
                        messages=st.session_state.sage_messages,
                        wiki_context=wiki_ctx,
                        supabase=supabase,
                        theme_filter=active_theme_filter,
                        date_from=resolved_date_from,
                        date_to=resolved_date_to,
                        source_filter=active_source_filter,
                        question=retrieval_question,
                        progress=_progress,
                    )
                else:
                    sage_result = chat_with_sage(
                        messages=st.session_state.sage_messages,
                        wiki_context=wiki_ctx,
                    )
                sage_response = sage_result["response"]

            if _status is not None:
                _failed = is_notice_response(sage_response)
                _status.update(
                    label="Engine failure — see notice" if _failed else "Research complete",
                    state="error" if _failed else "complete",
                    expanded=False,
                )

            st.markdown(sage_response)

            # Phase 9.2 transparency: show the resolved retrieval question
            # when a follow-up was condensed (the reply still answers the
            # original message in the conversation).
            if retrieval_question != user_input:
                st.caption(f"🔎 Interpreted as: {retrieval_question}")

            # Engine provenance caption (gateway fallback chain + latency)
            prov = sage_result.get("provenance") or {}
            if prov.get("model"):
                fallback_tag = " · fallback" if prov.get("fallback_used") else ""
                st.caption(
                    f"🧠 Engine: {prov.get('provider', '?')}/{prov.get('model')}"
                    f" · {prov.get('latency_ms', 0) / 1000:.1f}s{fallback_tag}"
                )

            # Phase 7 pipeline caption + stage breakdown (deep mode only)
            pipe = sage_result.get("pipeline") or {}
            if pipe.get("mode") == "deep":
                _render_pipeline_detail(pipe)

            stats = wiki_ctx if isinstance(wiki_ctx, dict) else {}
            rollup_note = ""
            if stats.get("tier3_block_count"):
                _months = stats.get("tier3_months") or []
                _mrange = (
                    f"{_months[0]}→{_months[-1]}" if len(_months) > 1
                    else (_months[0] if _months else "")
                )
                rollup_note = (
                    f" · 🗓️ **{stats['tier3_block_count']}** monthly rollups ({_mrange})"
                )
            if stats.get("date_count"):
                article_note = (
                    f" · **{stats['article_count']}** article evidence"
                    if stats.get("article_count")
                    else ""
                )
                st.caption(
                    f"📚 Grounded in **{stats['run_count']}** summaries across "
                    f"**{stats['date_count']}** dates ({stats['date_range']})"
                    f"{article_note}{rollup_note}"
                )
            elif stats.get("tier3_block_count"):
                # Rollup-only context (Tier-2 window empty, Tier-3 reached).
                st.caption(f"📚 Grounded in{rollup_note}")
            elif stats.get("article_count"):
                # No theme summaries matched, but article evidence did.
                st.caption(
                    f"📰 Grounded in **{stats['article_count']}** article evidence "
                    f"(no theme summaries matched the selected filters)"
                )
            elif stats.get("run_count") == 0:
                st.caption("ℹ️ *Notice: No wiki records matched the selected period/theme filters.*")

            # Evidence popover for this reply — deep mode rebuilt the evidence
            # section from sub-queries, so prefer the pipeline's merged list.
            reply_articles = sage_result.get("articles") or stats.get("articles")
            _render_sage_article_evidence(reply_articles)

            # Phase 2 gate: judge this reply's faithfulness against the exact
            # context it was grounded in, fire-and-forget.  Deep mode judges
            # against the pipeline's rebuilt context, not the fast-path one.
            judge_context = sage_result.get("context") or stats.get("context")
            if prov.get("method") == "llm" and isinstance(judge_context, str):
                record_sage_faithfulness(
                    question=user_input,
                    answer=sage_response,
                    context=judge_context,
                    conversation_id=st.session_state.sage_current_conv_id,
                    answer_model=prov.get("model"),
                    answer_mode="deep" if deep_mode else "fast",
                )

        # Phase 9.6: suggested drill-downs after a real reply (one cheap
        # call; degrades to [] on any failure — never blocks the reply).
        _followups = []
        if not is_notice_response(sage_response):
            _followups = suggest_followups(user_input, sage_response, reply_articles)

        assistant_msg = {"role": "assistant", "content": sage_response, "id": str(uuid.uuid4())}
        if _followups:
            assistant_msg["followups"] = _followups
        if reply_articles:
            assistant_msg["articles"] = reply_articles
        assistant_msg["answer_mode"] = "deep" if deep_mode else "fast"
        assistant_msg["scope"] = active_scope
        # Phase 9.2: persist the resolved retrieval question so the
        # "Interpreted as" caption survives the post-reply rerun.
        if retrieval_question != user_input:
            assistant_msg["interpreted_question"] = retrieval_question
        # Phase 9.5: persist deep-pipeline metadata so the stage breakdown
        # survives the rerun too (was generation-run-only before).
        if pipe.get("mode") == "deep":
            assistant_msg["pipeline"] = pipe
        # Phase 9.1/9.4: engine-failure notices are marked so they never
        # re-enter prompts as Sage turns (fold_conversation excludes them).
        if is_notice_response(sage_response):
            assistant_msg["kind"] = "notice"
        st.session_state.sage_messages.append(assistant_msg)

        # Auto-update saved conversation thread if one is active
        if st.session_state.sage_current_conv_id:
            save_conversation(
                messages=st.session_state.sage_messages,
                conv_id=st.session_state.sage_current_conv_id,
                title=st.session_state.sage_conv_title or None,
                theme_filter=active_theme_filter,
                period_label=st.session_state.sage_period_preset,
                date_from=resolved_date_from,
                date_to=resolved_date_to,
                source_filter=active_source_filter,
            )

        st.rerun()


def main() -> None:
    from core.bg_refresher import check_and_show_bg_status

    check_and_show_bg_status()

    st.title("🔮 Sage")
    st.markdown("### Conversational AI Research Analyst")
    st.divider()

    render_sidebar_nav(current="sage")

    supabase = get_supabase_manager()
    if not supabase.is_available():
        st.info(
            "ℹ️ Sage needs the Supabase archive to ground its answers. "
            "Connect Supabase (see the Setup guide) to unlock the research analyst."
        )
        st.page_link("app.py", label="Back to Dashboard", icon="🏠")
        return

    _render_sage(supabase)


if __name__ == "__main__":
    main()