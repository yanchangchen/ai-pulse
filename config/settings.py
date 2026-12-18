"""
Centralized settings for AI Pulse.
Single source of truth for Qwen Cloud configuration, API keys, and app constants.

Resolution order: st.secrets → os.environ → defaults (fail gracefully).
"""

from __future__ import annotations

import json
import os
import logging
import time
from pathlib import Path
from typing import Dict, Optional

logger = logging.getLogger(__name__)


def _find_in_mapping(mapping, key: str):
    """Look for ``key`` at the top level of ``mapping``, then one level down
    inside nested sections.  secrets.toml commonly nests keys under a section
    header such as ``[general]``, which a plain top-level ``get()`` misses."""
    try:
        value = mapping.get(key)
    except Exception:
        value = None
    if value:
        return value
    try:
        for section in mapping.values():
            if isinstance(section, dict):
                value = section.get(key)
                if value:
                    return value
    except Exception:
        pass
    return None


def _get_secret(key: str, default: str = "") -> str:
    """Read a config value from Streamlit secrets, then .toml file, then env vars, then default."""
    # 1. Streamlit secrets (only available at runtime inside a Streamlit app)
    try:
        import streamlit as st
        # This will fail or return empty if not running via 'streamlit run'
        value = _find_in_mapping(st.secrets, key)
        if value:
            return str(value)
    except Exception:
        pass

    # 2. Direct TOML parse fallback (for CLI/Tests/Scripts)
    try:
        from pathlib import Path
        # Look for .streamlit/secrets.toml relative to project root
        secrets_path = Path(__file__).resolve().parent.parent / ".streamlit" / "secrets.toml"
        if secrets_path.exists():
            import toml
            secrets = toml.load(secrets_path)
            value = _find_in_mapping(secrets, key)
            if value:
                return str(value)
    except Exception:
        # Fallback to manual line parsing if toml package is missing
        try:
            with open(secrets_path, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip().startswith(key):
                        # Simple "KEY = VALUE" parser
                        parts = line.split("=", 1)
                        if len(parts) == 2:
                            val = parts[1].strip().strip('"').strip("'")
                            if val:
                                return val
        except Exception:
            pass

    # 3. Environment variable
    value = os.environ.get(key)
    if value:
        return value

    # 4. Default
    return default


def _get_secret_bool(key: str, default: bool) -> bool:
    """Boolean variant of :func:`_get_secret` (accepts 0/false/no/off)."""
    raw = _get_secret(key, "").strip().lower()
    if not raw:
        return default
    return raw not in {"0", "false", "no", "off"}


# ---------------------------------------------------------------------------
# Qwen Cloud configuration (OpenAI-compatible endpoint)
# ---------------------------------------------------------------------------
# Regional endpoint and key must match — a key issued for one region does not
# work against another region's endpoint.  The api key can also be supplied
# through the OpenAI/DashScope-standard DASHSCOPE_API_KEY variable.
QWEN_BASE_URL: str = _get_secret(
    "QWEN_BASE_URL",
    "https://token-plan.maas.qwencloudapi.com/compatible-mode/v1",
)
QWEN_MODEL: str = _get_secret("QWEN_MODEL", "qwen3.8-flash")
QWEN_API_KEY: str = _get_secret(
    "QWEN_API_KEY", _get_secret("DASHSCOPE_API_KEY", "")
)

# ---------------------------------------------------------------------------
# Google Gemini API configuration (On-Demand Deep Dive Summarisation)
# ---------------------------------------------------------------------------
GEMINI_API_KEY: str = _get_secret("GEMINI_API_KEY", "")
GEMINI_MODEL: str = _get_secret("GEMINI_MODEL", "gemini-3.8-flash")
# Stable (GA) models only per https://ai.google.dev/gemini-api/docs/models —
# gemini-3.7-flash and gemini-3.5-flash are not on the docs' stable or
# preview lists and were removed.
GEMINI_AVAILABLE_MODELS: list[str] = [
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
]

# Dense text-embedding model (Phase 3).  gemini-embedding-001 defaults to
# 3072 dims but is truncatable to 768 via output_dimensionality — the fixed
# 768 target matches the article_embeddings.embedding vector(768) column.
# (Do NOT use retired text-embedding-004.)
GEMINI_EMBEDDING_MODEL: str = _get_secret("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001")

# ---------------------------------------------------------------------------
# Embedding provider selection (Phase 3.5)
# ---------------------------------------------------------------------------
# "gemini" (default) or "cloudflare".  Credentials alone must never switch
# the live route: flip this as the FIRST step of a controlled migration
# window, then re-embed every existing row before normal ingest resumes.
#
# Both providers emit 768-dim vectors, but cosine distance is only meaningful
# within ONE model's vector space — never configure a cross-model fallback,
# and never leave the index half-switched (see docs/EMBEDDING_PROVIDERS.md).
EMBEDDING_PROVIDER: str = _get_secret("EMBEDDING_PROVIDER", "gemini").strip().lower()

# Gateway registry key for each selectable provider.  core/embedding.py
# treats ``embedding_model`` as a gateway provider key, so the default must
# track the selected route (otherwise the stale Gemini key would pin the
# Gemini provider and silently defeat the switch).
EMBEDDING_ROUTE_PRIMARY: dict[str, str] = {
    "gemini": "gemini-embedding-001",
    "cloudflare": "cloudflare-bge-base-en-v1.5",
}

# Cloudflare Workers AI (Option A).  OpenAI-compatible embeddings endpoint;
# bge-base-en-v1.5 matches Gemini's 768 dims, so no schema change is needed —
# but existing rows still need a one-time re-embed so the index is uniform.
CF_ACCOUNT_ID: str = _get_secret("CF_ACCOUNT_ID", "")
CF_API_TOKEN: str = _get_secret("CF_API_TOKEN", "")
CLOUDFLARE_EMBEDDING_MODEL: str = _get_secret(
    "CLOUDFLARE_EMBEDDING_MODEL", "@cf/baai/bge-base-en-v1.5"
)

# Raw model id stored in ``article_embeddings.embedding_model`` for the
# selected route.  The re-embed migration filters on this so a rerun targets
# only rows still carrying the old model (idempotent + interruptible).
EMBEDDING_ROUTE_MODEL: dict[str, str] = {
    "gemini": GEMINI_EMBEDDING_MODEL,
    "cloudflare": CLOUDFLARE_EMBEDDING_MODEL,
}

# ---------------------------------------------------------------------------
# Langfuse Cloud observability (Model Gateway OTel tracing, Phase 0.3)
# ---------------------------------------------------------------------------
# Tracing is env-gated: with either key absent, the gateway emits no spans
# and every trace_id stays None, so offline runs and tests stay quiet.
LANGFUSE_PUBLIC_KEY: str = _get_secret("LANGFUSE_PUBLIC_KEY", "")
LANGFUSE_SECRET_KEY: str = _get_secret("LANGFUSE_SECRET_KEY", "")
# Data region base URL (EU default; US: https://us.cloud.langfuse.com, ...)
LANGFUSE_HOST: str = _get_secret("LANGFUSE_HOST", "https://cloud.langfuse.com")

# ---------------------------------------------------------------------------
# App-level constants
# ---------------------------------------------------------------------------
DAYS_LOOKBACK: int = 14
CACHE_TTL_SECONDS: int = 12 * 3600  # 12 hours

# Maximum concurrent fetch workers
FETCH_WORKERS: int = 8

# Per-feed RSS fetch timeout (seconds).  Each feed gets up to 2 retries on
# transient errors before being skipped.
RSS_FETCH_TIMEOUT: int = 10
RSS_FETCH_RETRIES: int = 2
RSS_SUMMARY_MAX_CHARS: int = int(_get_secret("RSS_SUMMARY_MAX_CHARS", "1500"))

# ---------------------------------------------------------------------------
# Full-text acquisition (Phase 10.1 — evidence depth)
# ---------------------------------------------------------------------------
# The archive has always embedded and prompted on title + RSS summary only.
# This step fetches the article page, extracts the body with trafilatura
# (readability fallback), and stores it on `articles.content_text`.  Every
# knob is env/secrets-overridable, and extraction is best-effort: a failed
# fetch must never fail an ingestion run.
CONTENT_EXTRACTION_ENABLED: bool = _get_secret_bool("CONTENT_EXTRACTION_ENABLED", True)
CONTENT_FETCH_TIMEOUT: float = float(_get_secret("CONTENT_FETCH_TIMEOUT", "15"))
CONTENT_MIN_CHARS: int = int(_get_secret("CONTENT_MIN_CHARS", "400"))
CONTENT_MAX_CHARS: int = int(_get_secret("CONTENT_MAX_CHARS", "200000"))
CONTENT_MAX_HTML_BYTES: int = int(_get_secret("CONTENT_MAX_HTML_BYTES", "2000000"))
CONTENT_PER_HOST_DELAY: float = float(_get_secret("CONTENT_PER_HOST_DELAY", "1.0"))
CONTENT_RESPECT_ROBOTS: bool = _get_secret_bool("CONTENT_RESPECT_ROBOTS", True)
CONTENT_BACKFILL_LIMIT: int = int(_get_secret("CONTENT_BACKFILL_LIMIT", "50"))
CONTENT_MAX_ATTEMPTS: int = int(_get_secret("CONTENT_MAX_ATTEMPTS", "3"))
CONTENT_USER_AGENT: str = _get_secret(
    "CONTENT_USER_AGENT",
    "Mozilla/5.0 (compatible; AIPulse/1.0; +https://github.com/yanchangchen/ai-pulse)",
)

# ---------------------------------------------------------------------------
# Passage chunks (Phase 10.2 — evidence depth)
# ---------------------------------------------------------------------------
# content_text is sliced into sentence-boundary passage chunks so retrieval
# and citations can ground on the exact paragraph, not the teaser average.
# Sizes are in tokens (≈3 chars/token heuristic); token_count is the stored
# estimate.  Chunks embed prefix + head (chunk_embed_max_chars) because the
# live Cloudflare route caps input at 512 tokens per text.
CHUNKING_ENABLED: bool = _get_secret_bool("CHUNKING_ENABLED", True)
CHUNK_EMBEDDING_ENABLED: bool = _get_secret_bool("CHUNK_EMBEDDING_ENABLED", True)
CHUNK_MIN_TOKENS: int = int(_get_secret("CHUNK_MIN_TOKENS", "400"))
CHUNK_MAX_TOKENS: int = int(_get_secret("CHUNK_MAX_TOKENS", "800"))
CHUNK_OVERLAP_RATIO: float = float(_get_secret("CHUNK_OVERLAP_RATIO", "0.12"))
CHUNK_MAX_PER_ARTICLE: int = int(_get_secret("CHUNK_MAX_PER_ARTICLE", "20"))
CHUNK_CHARS_PER_TOKEN: float = float(_get_secret("CHUNK_CHARS_PER_TOKEN", "3.0"))
CHUNK_CONTEXT_PREFIX_MAX_CHARS: int = int(_get_secret("CHUNK_CONTEXT_PREFIX_MAX_CHARS", "300"))
CHUNK_EMBED_MAX_CHARS: int = int(_get_secret("CHUNK_EMBED_MAX_CHARS", "1500"))
CHUNK_BACKFILL_LIMIT: int = int(_get_secret("CHUNK_BACKFILL_LIMIT", "25"))
# Phase 10.2 storage-gate policy: news aggregators (~40% of ingest, heavily
# syndicated, low passage-citation value) keep only their article-level teaser
# vector; primary/engineering sources get full passage depth.  Override in
# config/custom_settings.json (list) or comma-separated env value.
CHUNK_SKIP_SOURCES: list = [
    s.strip()
    for s in _get_secret(
        "CHUNK_SKIP_SOURCES",
        "The Verge AI,Wired AI,TechCrunch AI,MIT Technology Review AI,The New Stack",
    ).split(",")
    if s.strip()
]

# ---------------------------------------------------------------------------
# Weekly quality evaluation
# ---------------------------------------------------------------------------
# Default threshold (0..1).  The Quality Evaluation page exposes a slider that
# can override this per-run; the chosen value is stored on the resulting row.
QUALITY_THRESHOLD: float = 0.80
# How many articles per run to send to the Categoriser judge LLM.
EVALUATION_SAMPLE_SIZE: int = 20
# Cap on the number of historical runs evaluated in a single weekly check.
EVALUATION_MAX_RUNS: int = 7
# Judge model selection for LLM-as-judge evaluations.  Keys are Model
# Gateway registry keys; the Quality Evaluation page lets the user pin
# every judge call to ONE model so scores stay comparable across runs.
# "Auto" (no pin) uses the gateway's default DeepSeek-first routing chain.
EVALUATION_JUDGE_MODELS: dict[str, str] = {
    "deepseek-v4.1-flash": "DeepSeek V4.1 Flash (Qwen Cloud)",
    "qwen3.8-flash": "Qwen 3.8 Flash (Qwen Cloud)",
    "gemini-3.8-flash": "Gemini 3.8 Flash",
    "gemini-3.5-flash-lite": "Gemini 3.5 Flash Lite",
}
# How often the WeeklyEvaluator background thread wakes up to check whether
# it should run (seconds).  1 hour is plenty — evaluations are weekly.
EVALUATION_CHECK_INTERVAL_SECONDS: int = 3600
# Retry cadence (seconds) when the final quality_evaluations insert fails
# because Supabase is unavailable — the finished report waits in the
# on-disk checkpoint until the database recovers.
EVAL_DB_RETRY_SECONDS: int = 20
# Minimum interval (seconds) between checkpoint disk writes during a run;
# successful judge items are otherwise saved after every item.
EVAL_CHECKPOINT_MIN_SAVE_INTERVAL: float = 1.0

# ---------------------------------------------------------------------------
# Evaluation judge budgets
# ---------------------------------------------------------------------------
# Character budgets for text truncation in the evaluation judges.
# These control how much text each judge sees per LLM call.
EVAL_CATEGORISER_SUMMARY_CHARS: int = 500
EVAL_FAITHFULNESS_SUMMARY_CHARS: int = 2000
EVAL_FAITHFULNESS_ARTICLE_BUDGET: int = 6000
# Sage faithfulness judge: how much of the wiki/article context string the
# judge prompt carries (Phase 2 gate — chat-time judging).
# Raised 8000 -> 60000 in Phase 8: live Sage contexts are ~35k chars,
# chronological ascending with article evidence LAST, so an 8k prefix showed
# the judge only the oldest narrative and systematically scored recent
# citations as unsupported (the live baseline sat at ~0.31 while the
# controlled gates — which patch this to 60k — scored 0.9+).  The guard and
# gate8 need a trustworthy signal; judging cost stays cheap (flash-class).
EVAL_SAGE_CONTEXT_CHARS: int = 60000
EVAL_OVERLAP_TEXT_CHARS: int = 1500

# Heuristic Jaccard overlap thresholds for the uniqueness judge.
# Below LOW → accept heuristic as overlap score (skip LLM).
# Above HIGH → accept heuristic as overlap score (skip LLM).
# Between LOW and HIGH → delegate to LLM for semantic scoring.
EVAL_HEURISTIC_LOW: float = 0.05
EVAL_HEURISTIC_HIGH: float = 0.85
EVAL_HEURISTIC_MAX_CHARS: int = 4000

# Keyword suggestion budgets
EVAL_KEYWORD_MAX_ARTICLES: int = 15
EVAL_KEYWORD_REASON_CHARS: int = 300

# Known fallback strings produced by the summariser when it fails or has
# insufficient data.  The faithfulness judge skips these instead of
# scoring them 1.0 (which would inflate the metric).
EVAL_FAITHFULNESS_SKIP_STRINGS: tuple = (
    "No engineering tradeoffs analyzed.",
    "No product impact analyzed.",
    "Refer to previous summaries.",
    "Unable to analyze due to error.",
    "Unable to generate summary.",
    "Limited news signal this week.",
    "No new developments to report.",
    "Unable to generate significance analysis.",
)

# ---------------------------------------------------------------------------
# LLM context window - MODEL AWARE
# ---------------------------------------------------------------------------
# Context window sizes per model (tokens).  Qwen 3.8 Flash and Max both ship
# a native 1M-token context window (QwenCloud changelog).
QWEN_MODEL_CONTEXT_WINDOWS: dict[str, int] = {
    "qwen3.8-flash": 1_000_000,
    "qwen3.8-max": 1_000_000,
}


def get_qwen_context_window(model: str = None) -> int:
    """Get the context window for a Qwen Cloud model."""
    if model is None:
        model = QWEN_MODEL
    return QWEN_MODEL_CONTEXT_WINDOWS.get(model, 131072)  # Default 128K


# Context budget used when formatting prompts for the primary model.
QWEN_NUM_CTX: int = get_qwen_context_window()
# Legacy flat cap (pre-4.4). The run pipeline now reads the budget-aware
# ceiling from get_summariser_settings()["max_articles_per_summary"]; this
# constant remains only for external/legacy importers.
MAX_ARTICLES_PER_SUMMARY: int = 12
MAX_ARTICLES_PER_GEMINI_SUMMARY: int = 75
# Rough chars-per-token ratio.  Used to budget the input side of the context window.
# 3 chars/token is a conservative estimate that errs on the side of
# truncation rather than overflow.
CHARS_PER_TOKEN: int = 3
# Fraction of the context window reserved for input (rest is for system + output).
INPUT_BUDGET_FRACTION: float = 0.6

# How close together (in minutes) two runs with the same article fingerprint
# must be for the later one to be treated as a duplicate and skipped.
DUPLICATE_RUN_WINDOW_MINUTES: int = 30

# ---------------------------------------------------------------------------
# Dynamic Summariser & Faithfulness Tuning (In-App Editing Support)
# ---------------------------------------------------------------------------
# The overlay is Supabase-backed: see the persistence block below.
CUSTOM_SETTINGS_FILE = Path(__file__).parent / "custom_settings.json"
# Key used in the Supabase app_settings table (see
# supabase/migrations/10_app_settings.sql).
CUSTOM_SETTINGS_KEY = "custom_settings"

# ---------------------------------------------------------------------------
# Supabase-backed persistence for the custom settings overlay
# ---------------------------------------------------------------------------
# The overlay holds evaluation-driven config (summariser tuner, classification
# mode, auto-remediation flag).  The local file alone does not survive app
# redeploys (Streamlit Cloud starts with a clean filesystem on every git
# push), so the overlay is loaded remote-first and written through to the
# app_settings table on every save.  The remote *fetch* result is cached for
# a short TTL so page reruns (every ~2s while an evaluation runs) don't query
# the database each time; local-file reads are never cached, which keeps
# read-after-write semantics for tests that swap CUSTOM_SETTINGS_FILE.

_REMOTE_NOT_FETCHED = object()
_CUSTOM_SETTINGS_REMOTE_CACHE_TTL = 30.0
_custom_settings_remote: Dict = {"result": _REMOTE_NOT_FETCHED, "fetched_at": 0.0}


def _get_supabase_manager():
    """Lazy import — supabase_client reads env vars this module may export
    via st.secrets, so importing it at module level would be circular."""
    from core.supabase_client import get_supabase_manager
    return get_supabase_manager()


def _load_custom_settings_from_supabase() -> Optional[dict]:
    """Fetch the custom_settings row from Supabase (TTL-cached), or None on
    miss / unavailable / table-missing.  Never raises."""
    now = time.monotonic()
    if (
        _custom_settings_remote["result"] is not _REMOTE_NOT_FETCHED
        and (now - _custom_settings_remote["fetched_at"]) < _CUSTOM_SETTINGS_REMOTE_CACHE_TTL
    ):
        return _custom_settings_remote["result"]
    result: Optional[dict] = None
    try:
        manager = _get_supabase_manager()
        if manager.is_available():
            result = manager.get_app_setting(CUSTOM_SETTINGS_KEY)
    except Exception as exc:
        logger.warning("Failed to load custom settings from Supabase: %s", exc)
    _custom_settings_remote["result"] = result
    _custom_settings_remote["fetched_at"] = now
    return result


def _reset_custom_settings_remote_cache() -> None:
    """Drop the remote-fetch cache (test hook; also used after saves)."""
    _custom_settings_remote["result"] = _REMOTE_NOT_FETCHED
    _custom_settings_remote["fetched_at"] = 0.0


def load_custom_settings() -> dict:
    """Load the custom settings overlay.

    Supabase app_settings is authoritative when it has a row (that's the
    copy that survives restarts and redeploys); a remote hit also refreshes
    the local JSON file so offline runs stay current.  Falls back to the
    local file when Supabase is unavailable or has no row yet.
    """
    remote = _load_custom_settings_from_supabase()
    if isinstance(remote, dict) and remote:
        try:
            CUSTOM_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
            with open(CUSTOM_SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(remote, f, indent=2, ensure_ascii=False)
        except Exception:
            pass  # local cache refresh is best-effort
        return dict(remote)
    if CUSTOM_SETTINGS_FILE.exists():
        try:
            with open(CUSTOM_SETTINGS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_custom_settings(data: dict) -> None:
    """Persist the overlay to the local JSON file AND Supabase app_settings
    (write-through — the remote copy is what survives redeploys).  A failed
    remote sync only warns; the local file remains the offline fallback.
    """
    with open(CUSTOM_SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    try:
        manager = _get_supabase_manager()
        if manager.is_available():
            manager.upsert_app_setting(CUSTOM_SETTINGS_KEY, data)
    except Exception as exc:
        logger.warning("Failed to sync custom settings to Supabase: %s", exc)
    # Drop the remote-fetch cache (do NOT populate it with the saved data:
    # a module-level cache holding local writes leaks across test files,
    # and the next load re-fetching is correct anyway).
    _reset_custom_settings_remote_cache()


def get_summariser_settings() -> dict:
    """Return active summariser parameters, merging defaults with custom settings."""
    defaults = {
        "temperature": 0.3,
        "max_tokens": 1500,
        "strict_faithfulness_mode": False,
        # Phase 4.3 fair drain: relevance-score boost per run an article stays
        # classified-but-unsummarised (times_seen). 0 disables the aging boost.
        "aging_boost_per_run": 2.0,
        # Phase 4.4 budget-aware capacity: ceiling on ranked articles fed to
        # split_articles_for_prompt, which then fills to the char budget.
        # Replaces the flat MAX_ARTICLES_PER_SUMMARY = 12 in the run pipeline.
        "max_articles_per_summary": 50,
        # Per-article summary truncation inside the prompt block (chars).
        "article_summary_chars": 300,
        # Phase 4.5 map-reduce overflow: batch size for the MAP pass (12 = the
        # size where the 4.4 gate measured ~93% article naming) and the batch
        # count bound (cost ceiling; beyond it, articles wait via 4.3 aging).
        "mapreduce_batch_size": 12,
        "mapreduce_max_batches": 8,
        # Phase 4.6 prioritisation refinements (each 0 disables that signal;
        # all 0 + aging_boost_per_run 0 = legacy relevance ranking):
        # Max recency bonus, decaying linearly to 0 at DAYS_LOOKBACK days old.
        "recency_weight": 1.0,
        # Score penalty per already-selected article from the same source
        # (greedy re-rank; spreads the brief across sources).
        "source_diversity_penalty": 1.5,
        # Score penalty for syndicated near-duplicates (title-token Jaccard
        # >= near_duplicate_threshold against a higher-ranked representative).
        # Demoted, never dropped — small pools still feed every article.
        "near_duplicate_penalty": 4.0,
        "near_duplicate_threshold": 0.8,
        # Scales the classification-gate confidence bonus
        # (gate 1 keyword 1.0, gates 2/3 0.7, gate 4 heuristic 0.0).
        "gate_confidence_weight": 0.5,
    }
    defaults.update(load_custom_settings())
    return defaults


# ---------------------------------------------------------------------------
# Phase 5 — Hybrid Retrieval Settings
# ---------------------------------------------------------------------------
_RETRIEVAL_DEFAULTS = {
    # Master switch: False restores the Phase 2.3 FTS-only Sage evidence path.
    "hybrid_retrieval_enabled": True,
    # Reciprocal Rank Fusion constant (standard k=60): score = sum 1/(k+rank).
    "rrf_k": 60,
    # Candidate pool size per leg before fusion.
    "retrieval_dense_candidates": 50,
    "retrieval_sparse_candidates": 50,
    # Phase 11.1 — FTS query construction.  ``and`` is the legacy behaviour:
    # ``websearch_to_tsquery`` ANDs every content word, so natural-language
    # questions match zero articles (the 10.4 eval's headline finding).
    # ``or`` builds an OR-of-lexemes query (recall-first); ``cascade`` runs
    # the AND query first and falls back to OR only when it returns fewer
    # than ``retrieval_fts_cascade_min`` rows — precision when keywords
    # work, recall when they don't.  The paired A/B harness
    # (core.eval_ab --preset fts) gates any default change.
    "retrieval_fts_query_mode": "and",
    "retrieval_fts_cascade_min": 5,
    # Applied to OR results only: keep rows whose title+summary contain at
    # least N distinct question terms.  0 disables the filter.  The A/B
    # harness gates any non-zero default.
    "retrieval_fts_min_coverage": 0,
    # Phase 10.3 — passage evidence (strictly additive): after hybrid
    # ranking, best_chunks_for_articles attaches each returned article's
    # best-matching passage (scoped exact scan, article_id index). Ranking
    # is never touched. False / missing RPC / no embedded chunks → the
    # byte-identical article-level output (teaser evidence only).
    "passage_retrieval_enabled": True,
    # Time-decay re-ranking (applied ONLY when the query carries no explicit
    # temporal bound): final = rrf * (floor + (1-floor) * exp(-age/halflife)).
    # Gate-tuned 2026-11-28: floor 0.9 / halflife 180d keeps decay a tie-break,
    # not a filter — the archive spans ~6 months, and the first gate attempt
    # (floor 0.5 / 30d) halved June/July targets below fresher neighbours
    # (Recall 0.875 -> 0.833 regression). At 0.9 the freshness preference is
    # bounded to ~1.11x, so an old rank-1 hit stays inside the top-10.
    "retrieval_time_decay_floor": 0.9,
    "retrieval_time_decay_halflife_days": 180.0,
}


def get_retrieval_settings() -> dict:
    """Return active hybrid-retrieval parameters (custom_settings overlay)."""
    settings = dict(_RETRIEVAL_DEFAULTS)
    settings.update(load_custom_settings())
    return settings


def update_summariser_settings(
    temperature: float, max_tokens: int, strict_faithfulness_mode: bool
) -> dict:
    """Update active summariser parameters and persist to custom_settings.json."""
    data = load_custom_settings()
    data["temperature"] = float(temperature)
    data["max_tokens"] = int(max_tokens)
    data["strict_faithfulness_mode"] = bool(strict_faithfulness_mode)
    save_custom_settings(data)
    return data


# ---------------------------------------------------------------------------
# Classification Mode & Gate Stats
# ---------------------------------------------------------------------------
_CLASSIFICATION_DEFAULTS = {
    "classification_mode": "hybrid",       # "hybrid" | "deterministic"
    "gate3_auto_disable_threshold": 0.05,  # switch when Gate 3 rate < 5%
    "gate_stats_history": [],              # last 20 run snapshots
}


def get_classification_settings() -> dict:
    """Return classification settings, merging defaults with custom_settings.json."""
    custom = load_custom_settings()
    merged = dict(_CLASSIFICATION_DEFAULTS)
    # Overlay any classification keys from custom_settings
    for key in _CLASSIFICATION_DEFAULTS:
        if key in custom:
            merged[key] = custom[key]
    return merged


def update_classification_settings(**kwargs) -> dict:
    """Update classification settings and persist to custom_settings.json."""
    data = load_custom_settings()
    for key, value in kwargs.items():
        if key in _CLASSIFICATION_DEFAULTS:
            data[key] = value
    save_custom_settings(data)
    return data


# ---------------------------------------------------------------------------
# Embedding pipeline (Phase 3)
# ---------------------------------------------------------------------------
# Vector width, pinned to match article_embeddings.embedding vector(768).
EMBEDDING_DIMENSIONS: int = int(_get_secret("EMBEDDING_DIMENSIONS", "768"))

_EMBEDDING_DEFAULTS = {
    "embedding_enabled": True,       # gate the ingest-time embed step
    "embedding_batch_size": 50,      # texts per embed_content call
    # Gateway provider key (not a raw model id) — must track the selected
    # EMBEDDING_PROVIDER so a stale Gemini key cannot pin the old route
    # after the switch.
    "embedding_model": EMBEDDING_ROUTE_PRIMARY.get(
        EMBEDDING_PROVIDER, GEMINI_EMBEDDING_MODEL
    ),
    "embedding_dimensions": EMBEDDING_DIMENSIONS,
    "embedding_backfill_sleep": 0.5,  # seconds between backfill batches (rate-limit headroom)
}


def get_embedding_settings() -> dict:
    """Return embedding pipeline settings, merging defaults with custom_settings.json."""
    custom = load_custom_settings()
    merged = dict(_EMBEDDING_DEFAULTS)
    for key in _EMBEDDING_DEFAULTS:
        if key in custom:
            merged[key] = custom[key]
    return merged


# ---------------------------------------------------------------------------
# Full-text acquisition (Phase 10.1 — evidence depth)
# ---------------------------------------------------------------------------
_CONTENT_DEFAULTS = {
    "content_extraction_enabled": CONTENT_EXTRACTION_ENABLED,
    "content_fetch_timeout": CONTENT_FETCH_TIMEOUT,
    "content_min_chars": CONTENT_MIN_CHARS,
    "content_max_chars": CONTENT_MAX_CHARS,
    "content_max_html_bytes": CONTENT_MAX_HTML_BYTES,
    "content_per_host_delay": CONTENT_PER_HOST_DELAY,
    "content_respect_robots": CONTENT_RESPECT_ROBOTS,
    "content_backfill_limit": CONTENT_BACKFILL_LIMIT,
    "content_max_attempts": CONTENT_MAX_ATTEMPTS,
    "content_user_agent": CONTENT_USER_AGENT,
}


def get_content_settings() -> dict:
    """Return full-text acquisition settings, merging custom_settings.json."""
    custom = load_custom_settings()
    merged = dict(_CONTENT_DEFAULTS)
    for key in _CONTENT_DEFAULTS:
        if key in custom:
            merged[key] = custom[key]
    return merged


# ---------------------------------------------------------------------------
# Passage chunks (Phase 10.2 — evidence depth)
# ---------------------------------------------------------------------------
_CHUNK_DEFAULTS = {
    "chunking_enabled": CHUNKING_ENABLED,
    "chunk_embedding_enabled": CHUNK_EMBEDDING_ENABLED,
    "chunk_min_tokens": CHUNK_MIN_TOKENS,
    "chunk_max_tokens": CHUNK_MAX_TOKENS,
    "chunk_overlap_ratio": CHUNK_OVERLAP_RATIO,
    "chunk_max_per_article": CHUNK_MAX_PER_ARTICLE,
    "chunk_chars_per_token": CHUNK_CHARS_PER_TOKEN,
    "chunk_context_prefix_max_chars": CHUNK_CONTEXT_PREFIX_MAX_CHARS,
    "chunk_embed_max_chars": CHUNK_EMBED_MAX_CHARS,
    "chunk_backfill_limit": CHUNK_BACKFILL_LIMIT,
    "chunk_skip_sources": CHUNK_SKIP_SOURCES,
}


def get_chunk_settings() -> dict:
    """Return passage-chunk settings, merging custom_settings.json."""
    custom = load_custom_settings()
    merged = dict(_CHUNK_DEFAULTS)
    for key in _CHUNK_DEFAULTS:
        if key in custom:
            merged[key] = custom[key]
    return merged


# ---------------------------------------------------------------------------
# Monthly synthesis rollups (Phase 6.1 — Tier-3 hierarchical memory)
# ---------------------------------------------------------------------------
_MONTHLY_SYNTHESIS_DEFAULTS = {
    "monthly_synthesis_enabled": True,        # kill switch for the rollup job
    "monthly_refresh_days": 14,               # current-month re-synthesis staleness
    "monthly_synthesis_max_tokens": 2500,     # output budget per theme-month call
    "monthly_synthesis_temperature": 0.3,
    "monthly_synthesis_max_input_chars": 120_000,  # ~40k tokens at 3 chars/token
    "monthly_synthesis_max_runs": 40,         # input bound: briefs per theme-month
    "monthly_synthesis_max_per_run": 8,       # pipeline cost cap (one month's themes)
}


def get_monthly_synthesis_settings() -> dict:
    """Return monthly-rollup settings, merging defaults with custom_settings.json."""
    custom = load_custom_settings()
    merged = dict(_MONTHLY_SYNTHESIS_DEFAULTS)
    for key in _MONTHLY_SYNTHESIS_DEFAULTS:
        if key in custom:
            merged[key] = custom[key]
    return merged


# ---------------------------------------------------------------------------
# Sage tier-aware assembly (Phase 6.2 — Tier-3 consumption)
# ---------------------------------------------------------------------------
_SAGE_DEFAULTS = {
    # Kill switch: False restores byte-identical pre-6.2 assembly (no rollup
    # fetch, no milestone-biased query, no question-temporal Tier-2 scoping).
    "sage_tier3_enabled": True,
    "sage_tier3_block_char_limit": 1200,   # macro prose ceiling per month block
    "sage_tier3_milestones_per_block": 3,  # rendered milestones per block
    "sage_tier3_max_blocks_per_month": 2,  # relevance-fill cap per month
    "sage_tier3_budget_share": 0.6,        # Tier-3 share of the older-tier budget
    "sage_tier3_query_rollups": 3,         # top-N rollups feeding the biased query
    "sage_tier3_query_char_limit": 600,    # cap on the appended milestone tail
    # Phase 7 deep-research pipeline (Scout -> Fact-Checker -> Analyst).
    # The UI toggle (default off) chooses per-session; this kill switch
    # disables deep mode entirely (falls back to the fast single call).
    "sage_deep_research_enabled": True,
    "sage_deep_max_subqueries": 3,         # Scout output cap / retrieval fan-out
    "sage_deep_max_revisions": 1,          # bounded fact-check revision loop
    # Phase 8 improvement loop.
    "sage_guard_enabled": False,           # grounding guard (page-7 toggle, house pattern)
    "sage_strict_grounding": False,        # guard-managed: strict cite-or-drop + temp cap
    "sage_exemplars_enabled": True,        # few-shot block from graded replies
    "sage_exemplar_max_chars": 2500,       # exemplar block budget
    # Phase 9 conversation memory & interaction quality.
    # 9.1: history over the char budget folds as recent-verbatim + a bounded
    # condensed digest of older turns (kill switch False = legacy verbatim).
    "sage_history_budget_enabled": True,
    "sage_history_char_budget": 16_000,    # total history chars before condensing
    "sage_history_verbatim_msgs": 6,       # trailing messages kept verbatim
    # 9.2: follow-up questions rewritten into standalone retrieval queries.
    "sage_condense_enabled": True,
    "sage_condense_trigger_chars": 100,    # max latest-message length to trigger
    # 9.6: suggested drill-down follow-ups after each reply.
    "sage_followups_enabled": True,
}


def get_sage_settings() -> dict:
    """Return Sage assembly settings, merging defaults with custom_settings.json."""
    custom = load_custom_settings()
    merged = dict(_SAGE_DEFAULTS)
    for key in _SAGE_DEFAULTS:
        if key in custom:
            merged[key] = custom[key]
    return merged


# ---------------------------------------------------------------------------
# Story clustering (Phase 12.1 — news structure)
# ---------------------------------------------------------------------------
_STORY_DEFAULTS = {
    # Kill switch: False stops incremental assignment AND the recluster job
    # (existing stories stay readable; nothing is deleted).
    "story_clustering_enabled": True,
    # Incremental assignment: join the nearest active story centroid when
    # cosine >= threshold within the ±window; else found a new story.
    # Conservative on purpose — wrong merges are worse than no merges
    # (ROADMAP_V2 §7); the nightly recluster + manual merge tool close gaps.
    "story_match_threshold": 0.78,
    "story_match_window_hours": 72,
    # Anti-runaway guards (2026-12-18 fix loop — the first backfill let a
    # daily newsletter chain into a 1,123-article centroid-drift black hole).
    # A story stops accepting members once it is older than max_span_days at
    # the incoming article's run_date (events are bounded; long sagas become
    # successive stories), and accepts at most max_per_source articles from
    # any one source (the 11th same-outlet article adds no corroboration).
    # 0 disables each guard.
    "story_max_span_days": 14,
    "story_max_per_source": 10,
    # Repair backstop: stories above this size are dissolved and reassigned
    # by `backfill_stories.py --repair` (also span/per-source violators).
    "story_max_articles": 100,
    # Per-run ingest cap (articles assigned per pipeline run; the backlog
    # drains over runs, mirroring content/chunk backfill limits).
    "story_assign_limit": 300,
    # Nightly HDBSCAN recluster (merge-only, stable id mapping, reversible).
    "story_recluster_enabled": True,
    "story_recluster_interval_hours": 24,
    "story_recluster_window_days": 14,
    "story_recluster_min_cluster_size": 2,
    "story_recluster_min_samples": 2,
}


def get_story_settings() -> dict:
    """Return story-clustering settings, merging custom_settings.json."""
    custom = load_custom_settings()
    merged = dict(_STORY_DEFAULTS)
    for key in _STORY_DEFAULTS:
        if key in custom:
            merged[key] = custom[key]
    return merged


