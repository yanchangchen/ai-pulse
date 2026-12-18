"""
AI Pulse - Stories Page (Phase 12.1 — news structure)

Story clusters over the article stream: browse stories with their member
articles and cosine-to-centroid explainability, merge stories manually,
undo logged merges, and detach wrong members.  The "Since last run" change
feed (Phase 12.3) will land on this page.
"""

import streamlit as st

from core.design_system import apply_design_system
from core.shared_sidebar import render_sidebar_nav
from core.bg_refresher import check_and_show_bg_status
from core.supabase_client import get_supabase_manager
from config.settings import get_story_settings
from config.themes import THEMES

st.set_page_config(
    page_title="Stories - AI Pulse",
    page_icon="🗞️",
    layout="wide",
)

apply_design_system()


def _fmt_date(value) -> str:
    return str(value or "")[:10]


def render_story_expander(story: dict, manager, all_active: dict, settings: dict) -> None:
    """One story: members + explainability + merge/detach controls."""
    sid = story["id"]
    title = story.get("canonical_title") or "Untitled story"
    n_art = story.get("article_count") or 0
    n_src = story.get("source_count") or 0
    label = (
        f"🗞️ {title[:90]} — {n_art} article{'s' if n_art != 1 else ''} · "
        f"{n_src} source{'s' if n_src != 1 else ''} · "
        f"{_fmt_date(story.get('first_seen'))} → {_fmt_date(story.get('last_seen'))}"
    )
    with st.expander(label):
        status = story.get("status", "active")
        theme = story.get("theme_name") or "—"
        st.caption(
            f"Theme: **{theme}** · status: **{status}** · "
            f"grouped by teaser-embedding cosine ≥ {settings.get('story_match_threshold', 0.78)} "
            f"within ±{settings.get('story_match_window_hours', 72)}h; "
            "nightly HDBSCAN merges close gaps. Similarity below = cosine to the story centroid."
        )
        if status == "merged" and story.get("merged_into"):
            target = all_active.get(story["merged_into"])
            st.info(
                f"Merged into: **{target or story['merged_into']}** "
                "(undo from the Merge history tab)."
            )

        members = manager.get_story_articles(sid)
        if not members:
            st.caption("No member articles (empty story).")
        for m in members:
            sim = m.get("similarity")
            sim_txt = f"{sim:.3f}" if isinstance(sim, (int, float)) else "—"
            link = m.get("link") or ""
            title_md = f"[{m.get('title') or 'Untitled'}]({link})" if link else (m.get("title") or "Untitled")
            col_info, col_btn = st.columns([6, 1])
            with col_info:
                st.markdown(
                    f"`{_fmt_date(m.get('run_date'))}` · **{m.get('source_name') or '?'}** · "
                    f"{title_md} · sim `{sim_txt}`"
                )
            with col_btn:
                if status == "active" and st.button(
                    "✂️ Detach", key=f"detach_{m['article_id']}",
                    help="Drop this article from the story; it re-enters the assignment backlog.",
                ):
                    if manager.detach_article_from_story(m["article_id"]):
                        st.toast("Article detached — it will be re-matched on the next pass.")
                    else:
                        st.warning("Detach failed (see logs).")
                    st.rerun()

        if status == "active":
            st.divider()
            other = {k: v for k, v in all_active.items() if k != sid}
            if other:
                col_sel, col_merge = st.columns([4, 1])
                with col_sel:
                    target_id = st.selectbox(
                        "Merge this story into…",
                        options=list(other.keys()),
                        format_func=lambda k: other[k][:80],
                        key=f"merge_target_{sid}",
                        label_visibility="collapsed",
                    )
                with col_merge:
                    if st.button("🔗 Merge", key=f"merge_btn_{sid}", type="primary"):
                        merge_id = manager.merge_stories(sid, target_id, origin="manual")
                        if merge_id:
                            st.toast("Merged — reversible from the Merge history tab.")
                        else:
                            st.warning("Merge failed (see logs).")
                        st.rerun()
            st.caption(
                "Merges move every member article and are logged; the target keeps its id."
            )


def main() -> None:
    check_and_show_bg_status()
    render_sidebar_nav(current="stories")

    st.title("🗞️ Stories")
    st.markdown("### News events grouped across the article stream — corroboration, merges, and repair")
    st.divider()

    manager = get_supabase_manager()
    if not manager.is_available():
        st.info("Stories need Supabase. Connect Supabase to browse story clusters.")
        return

    settings = get_story_settings()
    stats = manager.get_story_backlog_stats()
    if not stats:
        st.warning(
            "Story schema not found — apply `supabase/migrations/25_stories.sql`, "
            "then run `python backfill_stories.py`."
        )
        return

    if not settings.get("story_clustering_enabled", True):
        st.warning(
            "Story clustering is disabled (`story_clustering_enabled=False`). "
            "Existing stories stay readable; assignment and recluster are paused."
        )

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Active stories", stats.get("active_stories", 0))
    m2.metric("Assigned articles", stats.get("assigned_articles", 0))
    m3.metric("Backlog (unassigned)", stats.get("unassigned_articles", 0))
    m4.metric("Corroborated (≥2 sources)", stats.get("corroborated_stories", 0))
    m5.metric("Avg articles/story", stats.get("avg_articles_per_story") or 0)

    tab_browse, tab_tools = st.tabs(["🗞️ Browse stories", "🔧 Merge history & maintenance"])

    # ------------------------------------------------------------------
    with tab_browse:
        col_theme, col_status, col_src, col_search = st.columns([2, 1, 1, 2])
        with col_theme:
            theme_options = ["All themes"] + sorted(THEMES.keys())
            theme_sel = st.selectbox("Theme", theme_options, key="stories_theme")
        with col_status:
            status_sel = st.selectbox("Status", ["active", "merged", "all"], key="stories_status")
        with col_src:
            min_sources = st.selectbox("Min sources", [0, 2, 3, 5], key="stories_min_src")
        with col_search:
            search = st.text_input("Search titles", key="stories_search").strip().lower()

        stories = manager.get_stories(
            status=None if status_sel == "all" else status_sel,
            theme_filter=None if theme_sel == "All themes" else theme_sel,
            min_sources=int(min_sources),
            limit=500,
        )
        if search:
            stories = [s for s in stories if search in (s.get("canonical_title") or "").lower()]

        active_rows = manager.get_stories(status="active", limit=1000)
        all_active = {s["id"]: s.get("canonical_title") or "Untitled" for s in active_rows}

        st.caption(f"{len(stories)} story row(s) — newest activity first (rendering up to 50).")
        if not stories:
            st.info("No stories match the filters. Run the backfill if the backlog is non-zero.")
        for story in stories[:50]:
            render_story_expander(story, manager, all_active, settings)

    # ------------------------------------------------------------------
    with tab_tools:
        st.subheader("🔗 Merge history (reversible)")
        merges = manager.get_story_merges(include_undone=True, limit=50)
        if not merges:
            st.caption("No merges recorded yet.")
        for mg in merges:
            src_title = all_active.get(mg["source_story_id"]) or manager.get_story_by_id(mg["source_story_id"]) or {}
            tgt_title = all_active.get(mg["target_story_id"]) or manager.get_story_by_id(mg["target_story_id"]) or {}
            src_name = src_title.get("canonical_title") if isinstance(src_title, dict) else src_title
            tgt_name = tgt_title.get("canonical_title") if isinstance(tgt_title, dict) else tgt_title
            n_ids = len(mg.get("article_ids") or [])
            state = "↩️ undone" if mg.get("undone") else "active"
            col_info, col_undo = st.columns([5, 1])
            with col_info:
                st.markdown(
                    f"`{_fmt_date(mg.get('created_at'))}` · **{mg.get('origin', 'manual')}** · "
                    f"{(src_name or mg['source_story_id'])[:60]} → {(tgt_name or mg['target_story_id'])[:60]} "
                    f"· {n_ids} article(s) · {state}"
                )
            with col_undo:
                if not mg.get("undone") and st.button("↩️ Undo", key=f"unmerge_{mg['id']}"):
                    if manager.unmerge_story(mg["id"]):
                        st.toast("Merge undone — membership restored.")
                    else:
                        st.warning("Unmerge failed (see logs).")
                    st.rerun()

        st.divider()
        st.subheader("🛠️ Maintenance")
        st.caption(
            "Manual equivalents of the pipeline hooks: assign backlog articles "
            "(chronological, ±72h centroid match) and run the HDBSCAN merge pass."
        )
        col_assign, col_recl, col_dry = st.columns([1, 1, 1])
        with col_dry:
            dry_run = st.checkbox("Dry run (plan only)", key="stories_dry_run")
        with col_assign:
            if st.button("📥 Assign backlog now", width="stretch"):
                from core.story_clusterer import assign_unassigned_articles
                with st.spinner("Assigning backlog articles..."):
                    result = assign_unassigned_articles(
                        limit=int(settings.get("story_assign_limit", 300)),
                        manager=manager,
                        dry_run=dry_run,
                    )
                st.success(
                    f"{result['processed']} processed — {result['assigned']} joined, "
                    f"{result['created']} new{' (dry run)' if dry_run else ''}."
                )
        with col_recl:
            if st.button("🧲 Run recluster now", width="stretch"):
                from core.story_clusterer import recluster_stories
                with st.spinner("HDBSCAN recluster (merge-only)..."):
                    result = recluster_stories(manager=manager, dry_run=dry_run)
                if result.get("skipped"):
                    st.info(f"Recluster skipped: {result['skipped']}")
                else:
                    st.success(
                        f"{result['articles']} articles · {result['clusters']} clusters · "
                        f"{result['planned']} planned / {result['applied']} applied"
                        f"{' (dry run)' if dry_run else ''}."
                    )
                    if dry_run and result.get("plans"):
                        st.json(result["plans"])


if __name__ == "__main__":
    main()