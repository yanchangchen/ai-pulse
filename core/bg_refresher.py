import sys
import threading
import logging
from datetime import datetime
from typing import Optional

from core.logger import setup_logger
import streamlit as st
from core.history_manager import get_last_run

logger = setup_logger(__name__)


def _console_print(msg: str) -> None:
    """Print that survives consoles without UTF-8 (e.g. Windows cp1252).

    A UnicodeEncodeError from a progress emoji must never kill the pipeline —
    fall back to replacing unencodable characters instead.
    """
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "ascii"
        print(msg.encode(enc, errors="replace").decode(enc, errors="replace"), flush=True)

# To survive module reloads in Streamlit, persist state in sys
if not hasattr(sys, "_aipulse_bg_refresher_state"):
    sys._aipulse_bg_refresher_state = {
        "status": "idle",
        "error": None,
        "completed_timestamp": None,
        "progress": "Ready",
        "thread": None
    }

class BackgroundRefresher:
    _lock = threading.RLock()

    @classmethod
    def _get_state(cls) -> dict:
        return sys._aipulse_bg_refresher_state

    @classmethod
    def is_running(cls) -> bool:
        with cls._lock:
            state = cls._get_state()
            thread = state["thread"]
            return thread is not None and thread.is_alive()

    @classmethod
    def get_status(cls) -> dict:
        with cls._lock:
            state = cls._get_state()
            return {
                "status": state["status"],
                "error": state["error"],
                "completed_timestamp": state["completed_timestamp"],
                "is_running": cls.is_running(),
                "progress": state["progress"]
            }

    @classmethod
    def update_progress(cls, msg: str) -> None:
        """Update progress string and output to console for instant visibility."""
        with cls._lock:
            state = cls._get_state()
            state["progress"] = msg
        logger.info("[BG Refresher Progress] %s", msg)
        _console_print(f"🔄 [AI Pulse BG Refresher] Current Step: {msg}")

    @classmethod
    def start(cls) -> bool:
        with cls._lock:
            if cls.is_running():
                logger.info("Background refresh is already running.")
                return False
            
            state = cls._get_state()
            state["status"] = "running"
            state["error"] = None
            state["progress"] = "Initializing pipeline thread..."
            
            # Start the background thread
            thread = threading.Thread(
                target=cls._run_pipeline, 
                name="AI-Pulse-BG-Refresher", 
                daemon=True
            )
            state["thread"] = thread
            thread.start()
            logger.info("Started background refresh thread.")
            _console_print("⚡ [AI Pulse BG Refresher] Started background pipeline execution thread.")
            return True

    @classmethod
    def _run_pipeline(cls) -> None:
        try:
            from core.llm_client import LLMClient
            # Probe Qwen Cloud before doing anything: if quota is back, reset the
            # flag now so the per-theme loop does not silently fall back to
            # extractive summarisation.  Probe is the single source of truth —
            # do NOT call reset_quota_status() unconditionally (would mask a
            # still-exhausted quota and burn the run on 429 retries).
            if LLMClient.probe_quota_status():
                cls.update_progress("[LLM] Quota probe OK — live synthesis enabled.")
            elif LLMClient.is_quota_exceeded():
                cls.update_progress("[LLM] Quota still exceeded — using non-LLM extractive fallback.")

            cls.update_progress("[ENGINE] Starting background news intelligence engine...")
            
            # Direct imports of the core logic to bypass Streamlit's @st.cache_data
            from core.fetcher import fetch_all_news
            from core.classifier import classify_articles
            from core.summariser import generate_all_summaries
            from core.history_manager import (
                save_run_to_history,
                compute_run_fingerprint,
                compute_run_processing_stats,
                is_duplicate_run,
            )

            # 1. Fetch news
            cls.update_progress("[FETCH] Ingesting and fetching AI news from RSS and web sources...")
            articles = fetch_all_news()
            if not articles:
                with cls._lock:
                    state = cls._get_state()
                    state["status"] = "failed"
                    state["error"] = "No articles found in the last 14 days."
                cls.update_progress("[FETCH] Failed: No articles found.")
                logger.warning("BG Pipeline failed: No articles found.")
                return

            # 2. Classify
            cls.update_progress(f"[CLASSIFY] Classifying {len(articles)} articles into new persona-aligned themes...")
            themed_articles = classify_articles(articles)

            # 2.5 Auto-improve keywords from Gate 3/4 articles
            try:
                from core.classifier import extract_keyword_suggestions_from_run
                suggestions = extract_keyword_suggestions_from_run(themed_articles)
                if suggestions.get("auto_applied"):
                    cls.update_progress(f"[KEYWORDS] Auto-applied {len(suggestions['auto_applied'])} keyword suggestions")
                if suggestions.get("pending"):
                    cls.update_progress(f"[KEYWORDS] {len(suggestions['pending'])} keyword suggestions pending review")
            except Exception as kw_err:
                logger.warning("Keyword auto-improvement failed: %s", kw_err)

            # 3. Summarize
            cls.update_progress("[LLM] Generating targeted Engineering Blueprint & Product Feasibility briefs...")
            theme_counts = {theme: len(themed_articles.get(theme, [])) for theme in themed_articles}
            summaries, processed_per_theme = generate_all_summaries(themed_articles, articles)

            # Run-level processing visibility: how many new unprocessed articles
            # came in, how many were summarised, how many wait for the next run.
            run_stats = compute_run_processing_stats(summaries)
            cls.update_progress(
                f"[LLM] {run_stats['new_unprocessed']} new unprocessed articles came in -> "
                f"{run_stats['processed']} summarised, {run_stats['waiting']} waiting for next run"
            )

            # 4. Save to history only if there was real synthesis and it isn't a duplicate
            any_processed = any(processed_per_theme.get(theme, []) for theme in processed_per_theme)
            if not any_processed:
                cls.update_progress("[CACHE] No new articles to summarise; skipping persistence.")
                logger.info("BG Pipeline: no unprocessed articles; not persisting a new run.")
            else:
                fingerprint = compute_run_fingerprint(articles)
                if is_duplicate_run(fingerprint):
                    cls.update_progress("[CACHE] Duplicate run detected; skipping persistence.")
                    logger.info("BG Pipeline: duplicate run fingerprint; not persisting.")
                else:
                    cls.update_progress("[CACHE] Saving intelligence run to persistent cache and Memory Wiki...")
                    save_run_to_history(
                        summaries, theme_counts, articles, themed_articles,
                        article_fingerprint=fingerprint,
                    )

                    # 4.5 Embed articles (Phase 3) — best-effort: dense
                    # embeddings are additive and must never fail the run.
                    try:
                        from core.embedding import embed_unembedded_articles
                        embedded = embed_unembedded_articles(limit=200)
                        if embedded:
                            cls.update_progress(
                                f"[EMBED] Embedded {embedded} article(s) into article_embeddings"
                            )
                    except Exception as embed_err:
                        logger.warning("Article embedding failed: %s", embed_err)

                    # Clear Streamlit cache so that subsequent normal loads get the fresh data
                    try:
                        import streamlit as st
                        st.cache_data.clear()
                        logger.info("BG Pipeline: Streamlit cache cleared successfully.")
                    except Exception as cache_err:
                        logger.debug("BG Pipeline: Failed to clear streamlit cache (expected if run outside main thread): %s", cache_err)

            # 4.6 Full-text acquisition (Phase 10.1) — best-effort: fetch the
            # article body for pending rows so later phases can embed and
            # ground on real text. A failed fetch must never fail the run.
            try:
                from config.settings import get_content_settings
                from core.content_extractor import extract_unfetched_articles
                content_limit = int(
                    get_content_settings().get("content_backfill_limit", 50)
                )
                fetched = extract_unfetched_articles(
                    limit=content_limit, progress=cls.update_progress
                )
                if fetched:
                    cls.update_progress(
                        f"[CONTENT] Processed full-text acquisition for {fetched} article(s)"
                    )
            except Exception as content_err:
                logger.warning("Full-text acquisition failed: %s", content_err)

            # 4.7 Passage chunks (Phase 10.2) — best-effort: slice stored full
            # text into sentence-boundary chunks and embed them, so Phase
            # 10.3 can ground retrieval on real passages. Either step
            # failing must never fail the run.
            try:
                from config.settings import get_chunk_settings
                from core.chunker import chunk_unchunked_articles
                chunk_settings = get_chunk_settings()
                if chunk_settings.get("chunking_enabled", True):
                    chunked = chunk_unchunked_articles(
                        limit=int(chunk_settings.get("chunk_backfill_limit", 25)),
                        progress=cls.update_progress,
                    )
                    if chunked.get("chunks"):
                        cls.update_progress(
                            f"[CHUNK] Chunked {chunked['articles']} article(s) "
                            f"into {chunked['chunks']} passage chunk(s)"
                        )
            except Exception as chunk_err:
                logger.warning("Passage chunking failed: %s", chunk_err)
            try:
                from core.embedding import embed_unembedded_chunks
                chunk_embedded = embed_unembedded_chunks(limit=100)
                if chunk_embedded:
                    cls.update_progress(
                        f"[CHUNK] Embedded {chunk_embedded} passage chunk(s) "
                        "into article_chunks"
                    )
            except Exception as chunk_embed_err:
                logger.warning("Passage chunk embedding failed: %s", chunk_embed_err)

            # 4.8 Story clustering (Phase 12.1) — best-effort: assign newly
            # embedded articles to stories (incremental centroid match), then
            # run the HDBSCAN recluster when due (merge-only, reversible).
            # Neither step may fail the run.
            try:
                from config.settings import get_story_settings
                from core.story_clusterer import (
                    assign_unassigned_articles,
                    recluster_if_due,
                )
                story_settings = get_story_settings()
                if story_settings.get("story_clustering_enabled", True):
                    story_stats = assign_unassigned_articles(
                        limit=int(story_settings.get("story_assign_limit", 300)),
                        progress=cls.update_progress,
                    )
                    if story_stats.get("processed"):
                        cls.update_progress(
                            f"[STORY] Assigned {story_stats['processed']} article(s): "
                            f"{story_stats['assigned']} joined stories, "
                            f"{story_stats['created']} new"
                        )
                    recl = recluster_if_due(progress=cls.update_progress)
                    if recl.get("applied"):
                        cls.update_progress(
                            f"[STORY] Recluster merged {recl['applied']} story pair(s)"
                        )
            except Exception as story_err:
                logger.warning("Story clustering failed: %s", story_err)

            # 5. Monthly rollups (Phase 6.1) — best-effort Tier-3 synthesis.
            # Runs even when no new articles were persisted: month rollover
            # and the biweekly current-month refresh must not be skipped.
            try:
                from core.monthly_synthesis import synthesize_due_monthly
                n_rollups = synthesize_due_monthly(progress=cls.update_progress)
                if n_rollups:
                    cls.update_progress(f"[ROLLUP] Wrote {n_rollups} monthly theme synthesis(es)")
            except Exception as rollup_err:
                logger.warning("Monthly synthesis step failed: %s", rollup_err)

            with cls._lock:
                state = cls._get_state()
                state["status"] = "completed"
                state["progress"] = "[CACHE] Pipeline completed successfully."
                state["completed_timestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            _console_print("✅ [CACHE] BG Pipeline execution successfully finished.")
            
        except Exception as e:
            with cls._lock:
                state = cls._get_state()
                state["status"] = "failed"
                state["progress"] = f"[ERROR] Failed with error: {e}"
                state["error"] = str(e)
            logger.error("Background pipeline failed: %s", e, exc_info=True)
            _console_print(f"❌ [ERROR] BG Pipeline execution failed: {e}")



def check_and_show_bg_status() -> None:
    """Helper to check background refresh status, display banners, and render control elements."""
    from core.llm_client import LLMClient
    if LLMClient.is_quota_exceeded():
        cause = LLMClient.get_degradation_cause()
        if cause == "empty_response":
            st.info(
                "**Active Non-LLM Extractive Engine**: Live Qwen Cloud LLM kept returning empty responses, "
                "so executive summaries are automatically & deterministically compiled using "
                "LexRank & Luhn extractive NLP (0-cost, sub-second & 100% faithful). "
                "Click **⚡ Fetch & Refresh Now** in the sidebar to retry the live LLM.",
                icon="⚡"
            )
        else:
            st.info(
                "**Active Non-LLM Extractive Engine**: Live Qwen Cloud LLM quota limit reached (HTTP 429). "
                "Executive summaries are automatically & deterministically compiled using LexRank & Luhn extractive NLP (0-cost, sub-second & 100% faithful).",
                icon="⚡"
            )

    # 1. Top-of-page alert banner if new data is available in the persistence layer
    if st.session_state.get('data_loaded') and st.session_state.get('loaded_timestamp'):
        last_run = get_last_run()
        if last_run:
            last_ts = last_run["timestamp"]
            loaded_ts = st.session_state.get('loaded_timestamp')
            
            if last_ts > loaded_ts:
                from core.design_system import format_display_timestamp
                st.info(f"📢 **New intelligence insights are ready!** (Generated at {format_display_timestamp(last_ts)})")
                if st.button("💡 Load New Insights Now", key="bg_refresher_load_btn", width="stretch"):
                    # Load the new data directly into session state
                    st.session_state.articles = last_run['data']['full_articles']
                    st.session_state.themed_articles = last_run['data']['themed_articles']
                    st.session_state.summaries = last_run['data']['summaries']
                    st.session_state.loaded_timestamp = last_ts
                    st.session_state.data_loaded = True
                    st.session_state.force_refresh = False
                    st.toast("✅ Loaded new insights successfully!")
                    st.rerun()


def render_sidebar_info() -> None:
    """Render background refresher status inside the Streamlit sidebar."""
    import streamlit as st
    import time
    from core.bg_refresher import BackgroundRefresher
    from core.history_manager import get_last_run_time
    
    status_info = BackgroundRefresher.get_status()
    
    st.sidebar.divider()
    st.sidebar.subheader("🔄 Background Updates")
    
    if status_info["is_running"]:
        st.sidebar.info("⏳ Updating dashboard in the background...")
        if status_info.get("progress"):
            st.sidebar.warning(f"⚡ **Current Step:**\n{status_info['progress']}")
        st.sidebar.caption("Ingesting feeds, classifying themes with LLM, and rewriting wiki memory...")
        
        # Self-throttled real-time visual refresh (auto rerun every 2 seconds when running)
        time.sleep(2)
        st.rerun()
    else:
        # Show status
        last_run_time = get_last_run_time()
        if last_run_time:
            # Clamp at 0: a future-dated run (clock/timezone skew) must never
            # render as a negative age like "-7h ago".
            hours_since = max(0.0, (datetime.now() - last_run_time).total_seconds() / 3600)
            if hours_since < 12:
                st.sidebar.success(f"✅ Cache up-to-date ({int(hours_since)}h ago)")
            else:
                st.sidebar.warning(f"⚠️ Cache expired ({int(hours_since)}h old)")
        else:
            st.sidebar.info("No cached data found.")

        # ALWAYS show manual trigger button so user can fetch new articles & refresh quota anytime
        if st.sidebar.button("⚡ Fetch & Refresh Now", key="bg_refresher_trigger_btn", width='stretch', type="primary"):
            from core.llm_client import LLMClient
            # Active probe so the flag reflects reality before the run starts.
            LLMClient.probe_quota_status()
            try:
                st.cache_data.clear()
            except Exception:
                pass
            st.session_state.force_refresh = True
            BackgroundRefresher.start()
            st.rerun()

        if status_info["status"] == "failed":
            st.sidebar.error(f"Last update failed: {status_info['error']}")
        elif status_info["status"] == "completed" and status_info["completed_timestamp"]:
            from core.design_system import format_display_timestamp
            st.sidebar.caption(f"Last update finished: {format_display_timestamp(status_info['completed_timestamp'])}")


def is_cache_expired(max_age_hours: float = 12.0) -> bool:
    """Check if the history cache is missing or older than max_age_hours."""
    from core.history_manager import get_last_run_time
    last_run_time = get_last_run_time()
    if not last_run_time:
        return True
    hours_since = (datetime.now() - last_run_time).total_seconds() / 3600
    return hours_since >= max_age_hours


