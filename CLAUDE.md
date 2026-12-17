# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

---

## Project: AI Pulse

AI News Intelligence Dashboard — a Streamlit application that aggregates, classifies, and summarises AI industry developments from engineering blogs and newsletters into 8 strategic themes (the 8th, Robotics & Embodied AI, was added 2026-11-28). LLM work runs through a **multi-model gateway** (Qwen Cloud + Google Gemini) with routing, fallback, and provenance; a persistent memory system (local JSON + Markdown Wiki + Supabase cloud sync) feeds prior-run context back into every summary.

## Running the Application

```bash
cd aipulse
streamlit run app.py
```

First load triggers a `BackgroundRefresher` thread; the UI stays responsive (ingestion status screen) while news is fetched, classified, and summarised. Subsequent loads restore from `history.json` and only refresh in the background if the cache is older than 12 hours.

## Testing

```bash
# FAST INNER LOOP (< 0.5s) — ALWAYS prefer targeted tests during iteration:
python -m pytest tests/test_sage_agent.py tests/test_sage_conversations.py   # Sage & conversations
python -m pytest tests/test_supabase_client.py                              # Supabase operations
python -m pytest tests/test_classifier.py                                   # Classifier
python -m pytest tests/test_summariser.py                                   # Summariser
python -m pytest tests/test_summariser.py::test_name                        # Single test function
python -m pytest tests/ -k "sage"                                           # Filter by keyword pattern

# FULL REGRESSION SUITE (1,042 tests, ~2–3 min) — ONLY run once as final pre-commit check:
python -m pytest tests/
python -m pytest -m integration tests/                                      # opt-in: real LLM + Supabase wiring
```

- **⚠️ HARNESS DIRECTIVE: NEVER run the full suite (`pytest tests/`) after routine code edits.** The suite has grown to 1,042 tests. Future harnesses MUST run only the 1–2 test files relevant to the modified code during iteration (sub-second feedback), reserving the full regression run strictly for the final verification step before completing the task.
- Always target `tests/` explicitly — the root-level `test_*.py` files (`test_supabase.py`, `test_backfill.py`, `test_deduplication.py`, `test_llm_optimization.py`) are manual smoke scripts meant to be run directly with `python`, not collected by pytest.
- `tests/conftest.py` has an autouse fixture that resets `LLMClient` quota flags around every test; keep it in mind when adding fixtures that touch quota state.
- A second autouse fixture pins the Supabase manager singleton to an offline stub (`is_available() == False`) so tests never touch the production project. This matters on machines with `.streamlit/secrets.toml`: importing `config.settings` makes Streamlit export all secrets (including `SUPABASE_URL`/`SUPABASE_KEY`) into `os.environ`, which `core/supabase_client.py` reads directly. Tests that exercise Supabase-backed behaviour must patch `core.supabase_client.get_supabase_manager` with their own mock (pattern: `test_processed_articles.py::test_supabase_preferred`).

## Configuration (summary)

- API keys: `.streamlit/secrets.toml` (`QWEN_BASE_URL`, `QWEN_MODEL`, `QWEN_API_KEY`, `GEMINI_API_KEY`); optional Supabase credentials in `.env`. Embedding route: `EMBEDDING_PROVIDER` (code default `gemini`; this deployment runs `cloudflare` with `CF_ACCOUNT_ID` / `CF_API_TOKEN`).
- Gateway provider init resolves keys through `config.settings` (st.secrets → secrets.toml → env vars → default) — both `secrets.toml` and plain OS env vars work. Full details and gotchas: docs/CONFIGURATION.md.
- Summariser params must be read via `get_summariser_settings()` (merges `config/custom_settings.json`), never hardcoded.

## Long-Term Work in Progress

**`Future.md`** is the standing roadmap for evolving Sage into a time-aware, multi-stage hierarchical RAG system (hybrid dense+sparse retrieval, 3-tier memory, pgvector schema, multi-agent synthesis). **Read it before any Sage-related work** and consult it when planning larger changes — **Phases 0–9 are complete** (0.4, the optional Dockerfile, remains); the next program (Phases 10–15: evidence depth, measurement validity, story clusters, structured answers, delivery, hardening) lives in **`docs/ROADMAP_V2.md`**, where Phase 10 (10.1–10.4) is complete and **Phase 11 is complete** (11.1 paired A/B harness closed 2026-12-14; 11.2 human calibration passed 2026-12-17 on the reader basis; 11.3 answerability metrics passed 2026-12-17 as a pre-verdict; 11.4 gate 9 shipping rule + page 7 CI bands closed 2026-12-17; Phase 12 next). The aggregated, plain-English product view is the **🗺️ Product Roadmap** page (`pages/12_Product_Roadmap.py`, data in `core/product_roadmap.py`) — update its statuses/milestones when a step closes. Move completed phases' implementation notes into `docs/ROADMAP_HISTORY.md` so the roadmaps stay lean.

## Documentation Routing

These docs are NOT auto-loaded — read the relevant one before working in that area:

| Working on | Read first |
|---|---|
| Model Gateway (`core/ai_gateway/`), providers, contracts, routing, health, fallbacks | docs/ARCHITECTURE.md |
| Classifier (`core/classifier.py`, `core/tfidf_classifier.py`, `core/classification_cache.py`, `config/themes.py`), gate stats | docs/ARCHITECTURE.md — "The 4-pass waterfall" |
| Summariser (`core/summariser.py`, `core/non_llm_summariser.py`, `core/gemini_client.py`, `core/provenance.py`) | docs/ARCHITECTURE.md — "Dual-Engine Summarization Detail" |
| Pipeline, `core/bg_refresher.py`, memory system, quota/LLMClient, caching | docs/ARCHITECTURE.md |
| Evaluation (`core/evaluator.py`, `core/eval_controller.py`, `core/auto_remediation.py`, page 7) | docs/QUALITY_EVALUATION.md |
| **All evaluation approaches, evaluation gates, paired A/B harness (`core/eval_ab.py`), human calibration (`core/sage_calibration.py`), answerability metrics (`core/sage_answerability.py`), guardrails, kill switches (implemented + planned), and the classifier-gate vs evaluation-gate vocabulary** | **docs/EVALUATION.md** |
| Evidence depth (`core/content_extractor.py`, `core/chunker.py`, `backfill_content.py`, `backfill_chunks.py`, `supabase/migrations/22_article_content.sql`, `supabase/migrations/23_article_chunks.sql`) | docs/ARCHITECTURE.md + docs/CONFIGURATION.md + docs/SUPABASE.md |
| Passage-chunk embeddings (`core/embedding.py` chunk helpers, Cloudflare 512-token cap, quota) | docs/EMBEDDING_PROVIDERS.md |
| Product roadmap (`core/product_roadmap.py`, `pages/12_Product_Roadmap.py`) — product-facing statuses | docs/ROADMAP_V2.md (keep the page's milestones current) |
| Planning the next program (Phases 10–15: evidence depth, measurement validity, story clusters, structured answers, delivery, hardening) | docs/ROADMAP_V2.md |
| **Sage & Memory Wiki** (`core/sage_agent.py`, `core/sage_pipeline.py`, `core/sage_conversations.py`, `core/sage_eval.py`, `pages/11_Sage.py`, Sage-facing parts of `pages/5_History.py`) | **docs/SAGE.md** — the focused reference (fast path, deep-research pipeline, tracing, knobs, gates, extension guide) |
| Any page/UI (`pages/*.py`, `app.py`, `core/shared_sidebar.py`, `core/design_system.py`, `core/visualiser.py`) | docs/PAGES.md |
| Config (`config/settings.py`, secrets, env vars, `custom_settings.json`, `custom_keywords.json`) | docs/CONFIGURATION.md |
| Supabase (`core/supabase_client.py`, `supabase_schema.sql`, `supabase/migrations/*.sql`, RLS, app_settings) | docs/SUPABASE.md |
| Embedding providers (`core/embedding.py`, gateway `embedding` route, `article_embeddings`) | docs/EMBEDDING_PROVIDERS.md |

Human-facing guides: README.md (quick start), SUPABASE_SETUP_GUIDE.md, SUPABASE_INTEGRATION_README.md. Test-targeting cheat sheet: AGENTS.md.
