# Sage RAG Architecture & Long-Term Roadmap

This document outlines the architectural roadmap for evolving **Sage** from its current character-budgeted prompt-injection mechanism into a production-grade, multi-stage **Retrieval-Augmented Generation (RAG)** intelligence system.

> **Structure (2026-10):** completed phases, their implementation notes, and past decisions live in [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md). This file tracks what's ahead and why — keep it lean; record completion details in the history file as work lands.

> **Successor program (2026-12-03):** cross-cutting work beyond Sage's RAG loop — evidence depth, evaluation validity, news structure, structured answers, delivery, and hardening — is tracked in [docs/ROADMAP_V2.md](docs/ROADMAP_V2.md) as Phases 10–15. This file remains the Sage-specific roadmap and its completed-phase pointer.

> **Product view (2026-12-10):** the aggregated, plain-English roadmap across both programs is the **🗺️ Product Roadmap** page in the app (`pages/12_Product_Roadmap.py`). Use it for orientation; this file and `docs/ROADMAP_V2.md` remain the engineering plans of record.

---

## 1. Executive Summary & Vision

Sage is designed to be the conversational analyst embedded in AI Pulse, answering questions about long-term AI trends, company moves, architectural shifts, and chronology.

As the memory archive expands across months and years of daily news runs, traditional context-window stuffing degrades due to:
1. **Context Window Saturation**: Even large-context LLMs suffer from "lost in the middle" degradation when processing 50+ runs.
2. **Coarse-Grained Retrieval**: Answering granular queries (e.g., *"What did Simon Willison say about GPT-6 Astra adapters?"*) requires article-level citations rather than high-level run summaries.
3. **Temporal Incoherence**: Standard semantic vector search ignores publication chronology, confusing the order in which breakthroughs occurred.

The long-term vision transforms Sage into a **Time-Aware, Multi-Stage Hierarchical RAG Agent** — with two enabling layers:
4. **Observability first**: A 3-agent RAG pipeline cannot be debugged without traces. Every LLM call and retrieval stage must be traced and evaluated before Pillars A–E land.
5. **Decoupled operations**: Ingestion moves out of the Streamlit request thread into a scheduled job, so the UI becomes read-mostly and deployable on free hosting.

---

## 2. Core Architecture Blueprint

```
                      ┌──────────────────────────────┐
                      │          User Query          │
                      └──────────────┬───────────────┘
                                     │
                                     ▼
                ┌──────────────────────────────────────────┐
                │   Query Understanding & Routing Engine   │
                │  - Temporal entity extraction (dates)    │
                │  - Theme & keyword routing               │
                │  - Question intent (Timeline vs Deep)    │
                └────────────────────┬────────────────────┘
                                     │
                    ┌────────────────┴────────────────┐
                    │                                 │
                    ▼                                 ▼
      ┌───────────────────────────┐     ┌───────────────────────────┐
      │   Dense Vector Search     │     │   Sparse Keyword (BM25)   │
      │  (pgvector / CF BGE)     │     │   (Postgres tsvector/FTS) │
      └─────────────┬─────────────┘     └─────────────┬─────────────┘
                    │                                 │
                    └────────────────┬────────────────┘
                                     │
                                     ▼
                    ┌─────────────────────────────────┐
                    │      Reciprocal Rank Fusion     │
                    │   & Temporal Decay Re-ranking   │
                    └────────────────┬─────────────────┘
                                     │
                                     ▼
                    ┌─────────────────────────────────┐
                    │     Hierarchical Memory Assembly│
                    │  - Tier 3: Monthly Rollup       │
                    │  - Tier 2: Theme Summaries      │
                    │  - Tier 1: Cited Articles       │
                    └────────────────┬─────────────────┘
                                     │
                                     ▼
                    ┌─────────────────────────────────┐
                    │          Sage LLM Engine        │
                    │  (routed via core/ai_gateway)   │
                    │  - Chronological account        │
                    │  - Deep hyperlinks to sources   │
                    │  - Analyst synthesis            │
                    └────────────────┬─────────────────┘
                                     │
                                     ▼
                    ┌─────────────────────────────────┐
                    │  Observability (Pillar F)       │
                    │  OTel traces → Langfuse/Phoenix │
                    │  + durable llm_calls in Supabase│
                    └─────────────────────────────────┘
```

---

## 3. Key Architectural Pillars

### Pillar A: Two-Stage Hybrid Retrieval (Dense + Sparse)
* **Dense Retrieval**:
  - Vector embeddings generated through the Model Gateway's `TaskType.EMBEDDING` route. The live route is **Cloudflare Workers AI `@cf/baai/bge-base-en-v1.5`** at 768 dims (`EMBEDDING_PROVIDER=cloudflare`; migration complete, 3.6 watch closed healthy 2026-11-27); the code default for fresh installs remains Gemini `gemini-embedding-001`. Jina (`jina-embeddings-v5-omni-nano`) and a self-deployed Render embedding service are documented fallbacks in [docs/EMBEDDING_PROVIDERS.md](docs/EMBEDDING_PROVIDERS.md). *Verify current model names/limits at implementation time — provider lineups rotate.*
  - Stored in Supabase using the `pgvector` extension with HNSW indexes.
  - Generates semantic matches for conceptual questions (*"reasoning token overhead"*, *"chip export restrictions"*).
* **Sparse Retrieval**:
  - PostgreSQL full-text search (`tsvector` and `tsquery`) with English dictionary stemmer. *(The sparse half is live — `match_articles` FTS RPC from the closed Phase 2.)*
  - Matches exact entity names, model releases, and numbers (*"Claude 3.7 Sonnet"*, *"Llama 3.3 70B"*, *"SWE-bench 87.6%"*).
* **Hybrid Fusion**:
  - Reciprocal Rank Fusion (RRF) combines scores from dense and sparse retrieval to produce the final candidate set.

**Free-tier guardrails (Supabase Free plan):** the whole project shares **500 MB of database storage** and ~1 GB RAM (Micro compute) — the RAM is the real HNSW constraint, not disk. At AI Pulse volume (~30 articles/run, 1–3 chunks each ≈ ~100 chunks/day), a 768-dim index is comfortably within limits for years; if it ever isn't: switch to `halfvec` (2 bytes/dim), or upgrade compute. Chunk text + embeddings must be the only heavy columns in the table.

### Pillar B: Hierarchical Memory Architecture

Rather than treating every record at the same level of granularity, store and index intelligence across three distinct tiers:

| Tier | Granularity | Storage Table | Purpose |
|---|---|---|---|
| **Tier 1: Article Evidence** | Granular quotes, titles, original URLs | `articles` & `article_embeddings` | Answering specific questions, providing primary source hyperlinks |
| **Tier 2: Run Briefs** | Daily theme summaries (What happened, Why it matters, Watch) | `theme_summaries` | Tracking weekly progression and thematic movements |
| **Tier 3: Monthly Syntheses** | Macro monthly trends and strategic landscape rollups | `monthly_syntheses` | Answering multi-month evolution questions without token blowout |

When a query spans multiple quarters, Sage retrieves the Tier 3 rollups for macro context, and drills down to Tier 1 articles only for the specific milestones cited.

### Pillar C: Temporal-Aware RAG

News intelligence is inherently chronological. Standard RAG produces hallucinations if it confuses which event preceded another.
1. **Query Date Parsing**:
   - Extract relative and absolute date expressions (e.g. *"last week"*, *"August 2026"*, *"between June and September"*).
   - Constrain retrieval to the resolved temporal bounding box before vector distance calculation.
2. **First-Appearance Tracking**:
   - Maintain a dedicated `theme_first_seen` index to answer queries like *"When was this concept first mentioned?"* with single-millisecond index lookups. *(Live since Phase 5.4: maintained at ingest, backfilled from the archive; Sage's annotation reads the table, with the render-time window scan kept only as offline fallback.)*
3. **Time-Decayed Relevance Scoring**:
   - Score formula: $S(d, q) = \lambda \cdot \text{Similarity}(d, q) + (1 - \lambda) \cdot e^{-\gamma (T_{current} - T_{run})}$.
   - Balances relevance against freshness unless historical comparison is explicitly requested.

**⚠️ pgvector gotcha for the temporal bounding box:** combining an HNSW index with a `WHERE run_date BETWEEN …` filter can return *fewer* rows than requested `LIMIT` (the ANN graph doesn't guarantee matching rows). Mitigations, in order of preference: (a) keep the filtered date range wide and post-filter, (b) use pgvector's iterative search if available on the Supabase Postgres version, (c) partial indexes per month. Do not rely on naive filter+LIMIT.

### Pillar D: Deep Grounding & Interactive Citations

1. **Direct Article Links**:
   - Sage responses should cite original articles using Markdown hyperlinks retrieved from the `articles.link` column:
     > *"On September 12, OpenAI launched o1 [OpenAI Announcement](https://openai.com/...)."*
2. **Evidence Popovers**:
   - In the Streamlit UI, cited runs and articles should be inspectable in an accordion or side-drawer showing the exact article snippet that grounded each claim. *(Both landed with the closed Phase 2.)*

### Pillar E: Multi-Agent Synthesis Workflow

For complex research questions, expand Sage from a single LLM call into a 3-agent pipeline:
1. **Sage Scout (Retriever Agent)**: Analyzes the question, generates 2–3 sub-queries, executes vector + date queries, and compiles the relevant context documents.
2. **Sage Fact-Checker (Faithfulness Evaluator)**: Validates that each statement in the proposed response is explicitly supported by retrieved context.
3. **Sage Analyst (Synthesis Agent)**: Drafts the final prose using the strict AI Pulse voice (Factual chronological account + "My read on this").

**Gate:** this phase lands *last* and only after Pillar F — a 3-agent pipeline without per-agent traces is undebuggable by construction.

### Pillar F: Observability & Evaluation

Agent traces are the troubleshooting backbone for everything above.

> **Decision (2026-10): Langfuse Cloud (Hobby, US region)** — chosen free-first; instrumentation is OpenTelemetry-based, so switching backends later means changing the exporter, not the code. The alternatives comparison (AgentOps, Phoenix, self-hosted Langfuse, LangSmith, Helicone) is archived in [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md).

**Instrumentation status:** the Phase 0 items are live — Sage routes through `core/ai_gateway` (provenance on every call), token usage is carried and mirrored into the durable `llm_calls` table, and OTel spans export to Langfuse with `trace_id` linkage. Sage-answer faithfulness judging landed with Phase 2. **Input-side coverage tracking landed with Phases 4.1–4.5 (2026-11-27):** per-run skipped/waiting/aged-out article records, a coverage judge that names missed articles (narrative sections only), and map-reduce overflow summarisation — eval-gated at 74.1% narrative coverage. Remaining observability work rides along with the Phase 5 retrieval changes.

---

## 4. Supabase Database Schema Additions for Future RAG

> `articles`, `theme_summaries`, and `sage_conversations` **already exist** (see `supabase_schema.sql` + `supabase/migrations/20_sage_conversations.sql` — note the real column is `period_label`, not `period_info`). Also already live from completed phases: `llm_calls` (`supabase/migrations/11_llm_calls.sql`), the `search_vector` FTS column + `match_articles` RPC (`supabase/migrations/12_fts_articles.sql`), `sage_evaluations` (`supabase/migrations/13_sage_evaluations.sql`), and `article_embeddings` (pgvector + HNSW, `supabase/migrations/14_article_embeddings.sql`). `theme_first_seen` (Phase 5.4) and `monthly_syntheses` (Phase 6.1) are now live too — no genuinely new tables remain in this blueprint.

```sql
-- Enable pgvector
CREATE EXTENSION IF NOT EXISTS vector;

-- Article chunks & embeddings for granular retrieval
CREATE TABLE IF NOT EXISTS article_embeddings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    article_id UUID REFERENCES articles(id) ON DELETE CASCADE,
    run_date DATE NOT NULL,
    chunk_text TEXT NOT NULL,
    embedding vector(768),          -- switch to halfvec(768) if storage pressure
    embedding_model VARCHAR(100) NOT NULL,  -- model + version, for re-embed decisions
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_article_embeddings_hnsw
ON article_embeddings USING hnsw (embedding vector_cosine_ops);

CREATE INDEX IF NOT EXISTS idx_article_embeddings_run_date
ON article_embeddings (run_date);  -- supports the temporal bounding box

-- Monthly macro rollups (live since Phase 6.1; supabase/migrations/17_monthly_syntheses.sql)
CREATE TABLE IF NOT EXISTS monthly_syntheses (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    year_month VARCHAR(7) NOT NULL,        -- e.g. '2026-09'
    theme_name VARCHAR(255) NOT NULL,
    macro_summary TEXT NOT NULL,
    key_milestones JSONB NOT NULL DEFAULT '[]'::jsonb,
    source_run_count INT NOT NULL DEFAULT 0,
    generation_source VARCHAR(100),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    UNIQUE (year_month, theme_name)        -- one row per theme per month
);

-- First-appearance index (Pillar C #2) — maintained at ingest, replaces render-time scan
CREATE TABLE IF NOT EXISTS theme_first_seen (
    theme_name VARCHAR(255) PRIMARY KEY,
    first_seen_date DATE NOT NULL,
    first_seen_run_id UUID,
    evidence_summary TEXT
);

-- llm_calls is already deployed (supabase/migrations/11_llm_calls.sql; correlation_id
-- is VARCHAR(40), not UUID, matching the 8-char gateway request ids).
```

---

## 5. Phased Implementation Roadmap

Phases are deliberately small — each sub-step is independently shippable and verifiable, and most have an explicit evaluation gate before moving on.

**Where we are (2026-11):** Phase 0 foundations are live — Sage is routed through the gateway (fallback + provenance), every LLM call is mirrored to `llm_calls`, and OTel traces land in Langfuse Cloud; the gate was verified end-to-end with a live trace + matching `llm_calls` row. Phase 2 (article-level grounding) is **closed**: Sage answers are grounded in retrieved `articles` via Postgres FTS, citations render as clickable evidence popovers, and a chat-time faithfulness judge writes `sage_evaluations` rows (no pre-2.1 baseline exists — Phase 3 changes are measured against the post-2.3 batch). **Embedding provider decision (2026-11-09):** replace Gemini with **Cloudflare Workers AI** (Option A); keep **Render self-hosted BGE** (Option C, same model/vector space) and **Jina** (Option B, different space) as documented fallbacks. **Status (2026-11-10):** migration complete — the live index is 6,304/6,304 articles, 100% `@cf/baai/bge-base-en-v1.5`, backlog 0; retrieval gate Recall@10 = 0.833. **Watch closed (2026-11-27):** the 3.6 14-day metrics watch passed every gate (no Option C trigger); the retrieval gate was re-run on a new curated 24-question set (`eval_sets/retrieval_hit_rate.json`, git-tracked, rendered on the Eval Sets page) — **Recall@10 = 0.917 is now the Phase 5 baseline**. **Phases 4.3–4.6 landed 2026-11-27** (fair drain; budget-aware capacity; map-reduce overflow; prioritisation refinements — coverage threshold cleared, 6.1 gate satisfied). **Phase 5 closed 2026-11-28**: hybrid retrieval (dense + FTS, RRF fusion, temporal bounds + gate-tuned decay) is live in Sage; gate PASSED — hybrid Recall@10 **0.875 = dense baseline 0.875** (same-day control; the 0.917 snapshot predates archive growth), p95 latency 1.9s ≤ 3s budget. **Phase 6 CLOSED 2026-11-28**: 6.1 (monthly_syntheses + rollup job + backfill CLI + History expander; 47 rollups backfilled, idempotency verified) and 6.2 (tier-aware Sage assembly, gate PASSED — faithfulness 0.925 → 0.975, chars/covered-month −80%, coverage 0.90). **Phase 7 CLOSED 2026-11-28** (Scout → Analyst → Fact-Checker deep-research pipeline, opt-in toggle; gate PASSED — deep 0.950 vs fast 0.900, coverage 0.90, 44.1s mean; Sage extracted to its own page; docs/SAGE.md is the focused reference). **Phase 8 CLOSED 2026-11-28** (exemplar memory, auto-reverting grounding guard, 👍/👎 + corrections, standing --gate8 regression gate; judge truncation fixed 8k→60k). **The phased roadmap (0–8) is complete** — remaining optional item: 0.4 (Dockerfile). **Phase 9 (conversation memory & interaction quality) CLOSED 2026-12-03** — opened 2026-12-02 from a full assessment of the conversation module; all six sub-steps landed. Next: the §6 decoupled-ingestion/scheduled-pipeline migration, the rolling-baseline watch, and the Phases 10–15 program in [docs/ROADMAP_V2.md](docs/ROADMAP_V2.md). Rationale and the contingent thresholds for building Option C live in Phase 3.6; implementation detail is in [docs/EMBEDDING_PROVIDERS.md](docs/EMBEDDING_PROVIDERS.md). Direction from here: **embeddings (Phase 3) → full-coverage processing (Phase 4) → hybrid retrieval + temporal awareness (Phase 5) → hierarchical memory (Phase 6) → multi-agent synthesis (Phase 7) → closed-loop agent improvement (Phase 8)**. Full implementation notes for everything landed so far: [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md).

### Phase 0 — Foundations *(0.1–0.3 done, gate verified — one item remains)*
- [ ] **0.4** (optional but cheap) `Dockerfile` + `docker-compose.yml` (app + nothing else — Supabase stays cloud) for reproducible deploys.

### Phase 3 — Embedding pipeline (dense half of Pillar A) — COMPLETE

*3.1–3.5 closed 2026-11-10. Final state: **6,304 / 6,304 articles embedded** (backlog 0), **100% `@cf/baai/bge-base-en-v1.5`**, 768 dims; retrieval gate **Recall@10 = 0.833** (the recorded Gemini baseline was 0.510, but covered only ~100 rows — treat the comparison as directional, not controlled). 3.6 watch closed healthy 2026-11-27; re-gate on the new curated 24-question set: **Recall@10 = 0.917**. This deployment runs `EMBEDDING_PROVIDER=cloudflare`; the code default stays `gemini` for fresh installs. Provider decision, migration gotchas, and implementation notes: [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md#phase-3--embedding-pipeline-completed-2026-11-10).*

- [x] **3.1** Storage: `CREATE EXTENSION vector`, `article_embeddings` + HNSW + run_date indexes.
- [x] **3.2** Gateway embedding provider with per-article `embedding_model` provenance.
- [x] **3.3** Ingest-time embedding for new articles.
- [x] **3.4** Resumable, DB-as-cursor backfill (`backfill_embeddings.py`).
- [x] **3.5** Cloudflare Workers AI migration: adapter, explicit `EMBEDDING_PROVIDER` switch, idempotent upsert, forced re-embed (`--reembed`), context-fit bypass; live index uniform.
- [x] **3.6 (contingent) — 14-day metrics watch: CLOSED 2026-11-27, all gates healthy — no Option C trigger.** Steady-state (Nov 11–26): ≤13.2k embedding tokens/day (~1% of estimated free capacity), 28/28 calls succeeded, p95 ≤1.8 s, backlog 0 (7,006/7,006 embedded), 100% `@cf/baai/bge-base-en-v1.5` at 768 dims. Retrieval re-gate on the new curated 24-question set: **Recall@10 = 0.917**. Threshold definitions, full results, and the Option C/B decision order: [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md#phase-36--metrics-watch-closed-2026-11-27); tracking queries stay in [docs/EMBEDDING_PROVIDERS.md](docs/EMBEDDING_PROVIDERS.md) for ad-hoc re-checks.
- **Gate**: retrieval hit-rate eval on a hand-labelled question set (reuse eval infra; snapshot in `app_settings.retrieval_eval_latest`, rendered on the Eval Sets page). *(Passed 2026-11-10: Recall@10 = 0.833 on the 8-question seed — since lost with gitignored `data/`. Re-gated 2026-11-27: **Recall@10 = 0.917** on the curated 24-question `eval_sets/retrieval_hit_rate.json`, now the Phase 5 baseline; the two numbers are not directly comparable.)*

### Phase 4 — Full-coverage article processing (input-side) — 4.1–4.6 LANDED
*Landed between the embedding pipeline and retrieval work deliberately: the retrieval gates below (hit-rate evals, old-vs-new side-by-side) are confounded if theme-summary coverage is silently drifting, and Tier 2 gaps must be closed before monthly rollups bake them into Tier 3. Situational facts (re-verified 2026-11-27): per theme the summariser feeds only the unprocessed articles ranked by theme-keyword relevance plus the 4.3 aging boost, hard-capped at `MAX_ARTICLES_PER_SUMMARY = 12` (`config/settings.py`), then trimmed by `split_articles_for_prompt` to the char budget `QWEN_NUM_CTX × CHARS_PER_TOKEN × INPUT_BUDGET_FRACTION` = 1M × 3 × 0.6 = **1.8M chars** on the Qwen Cloud window (the ~59k figure recorded 2026-10 predates the migration). 12 blocks ≈ 6k chars ≈ 0.3% of that budget — the flat cap, not the context window, is the sole capacity constraint. Skipped articles are no longer silent: 4.1/4.3 record skipped, waiting, and aged-out sets; what remains is the drain *rate*, which 4.4 raises.*

- [x] **4.1** Skip visibility: persist the skipped complement (classified-but-not-summarised per theme — the summariser already computes `included_hashes`; persist counts + hashes for the rest) into run metadata / `history.json` / Supabase, and surface it — "12 of 37 articles reflected" caption, missed-article list in History run detail, and the Coverage judge recording *which* articles were missed instead of aggregate-only counts. No dependencies; shippable immediately.
- [x] **4.2** Fix the fallback ledger asymmetry: on gateway fallback the non-LLM extractive path marks the whole selected pool processed while surfacing ~3 articles by name — mark only actually-surfaced ones so 4.1's numbers are truthful.
- [x] **4.3** Fair drain / backlog carryover *(landed 2026-11-27)*: aging boost (`aging_boost_per_run`, default 2.0, via `get_summariser_settings()`) × `articles.times_seen` in `_rank_articles_by_relevance`; counter maintained by the `record_article_seen` UPDATE-only RPC (`supabase/migrations/15_times_seen.sql`) with local JSON fallback; per-run `waiting_hashes` on summaries; `history_manager._record_aged_out()` records window-departed waiting articles as `aged_out_articles` (History 🍂 expander). Migration shipped separately from 5.4's `theme_first_seen` (4.3 needed the counter now; 5.4 adds its own migration). Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) fair-drain bullet + [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md).
- [x] **4.4** Raise effective capacity *(landed 2026-11-27, eval-gated)*: flat 12 replaced by `max_articles_per_summary` ceiling (default 50, `get_summariser_settings()`) + existing char-budget fill; `article_summary_chars` knob (default 300; 500 tested, +1.6pp coverage — within noise, not adopted). **Gate (controlled same-pool experiment, `eval_capacity_gate.py`):** true narrative-only coverage **38.4% → 54.9%** (+16.5pp), processed fraction 22% → 81%, input tokens ~1.7×. The 70% absolute threshold stays open for 4.5; per-fed-article naming rate drops 93% → 61% (synthesis compression) — 4.5's per-batch briefs are the designed remedy. Gate experiment initially mis-measured (judge fed the `skipped_articles` payload); `coverage_judge` now joins narrative sections only (+ regression tests). Details: [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md).
- [x] **4.5** Chunked overflow summarisation ("eventually ALL") *(landed 2026-11-27, eval-gated)*: `generate_theme_summary_mapreduce` — MAP batches of `mapreduce_batch_size` (12) through the normal gateway brief (semaphore 3), REDUCE merge under a preserve-every-name mandate, deterministic merge fallback (`extractive:mapreduce_merge`); included = union of batch-fed hashes; cost bounded by `mapreduce_max_batches` (8); reduce output budget scales with batch count. **Gate (arm D, same pool as 4.4):** coverage **74.1%** (≥70% threshold cleared), processed **251/274 (92%)**, missed 66 (vs 115 cap-50 / 157 legacy), naming ≈75% (vs 61%); cost 66.6k in / 34.1k out tokens, 26 calls, 0 failures. **6.1 gate satisfied.** Details: [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md).
- [x] **4.6** Prioritisation refinements *(landed 2026-11-27, deterministic gate)*: four `get_summariser_settings()` knobs in `_rank_articles_by_relevance` — `recency_weight` (1.0, linear decay over `DAYS_LOOKBACK`, first tie-break), `source_diversity_penalty` (1.5, greedy per-source demotion), `near_duplicate_penalty`/`near_duplicate_threshold` (4.0/0.8, title-token Jaccard demotion of syndicated copies — demoted, never dropped), `gate_confidence_weight` (0.5; neutral for Supabase-restored articles, which carry no `gate`). Each 0 disables; all 0 + aging 0 = legacy order (regression-tested). Gate (`eval_ranking_gate.py`, same-pool before/after, no LLM arms — ranking changes selection, not capacity): on the one theme over the cap, distinct sources 19→24, mean age 7.27→6.34 days, 40/50 overlap, 0 duplicate pairs fed. Details: [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md).
- **Gate**: rolling Coverage-judge score ≥ threshold with a shrinking named-missed list; aged-out articles exist only as explicit records; `llm_calls` cost delta within budget. *(Absolute ≥70% threshold cleared by the 4.5 gate at 74.1%; the rolling watch continues on page 7.)*

### Phase 5 — Hybrid retrieval + temporal awareness — CLOSED 2026-11-28

*All four sub-steps landed in `core/retrieval.py` + `supabase/migrations/16_hybrid_retrieval.sql`; Sage wiring in `_fetch_article_candidates`/`_select_articles`, knobs via `get_retrieval_settings()`. Implementation notes: [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md).*

- [x] **5.1** Dense top-k search replaces the keyword-overlap relevance scorer in Sage context assembly — `match_article_embeddings` v2 joins article metadata; hybrid results arrive pre-ranked and `_select_articles` preserves the order. FTS → newest-first window → local client-side scoring kept as the fallback chain; `hybrid_retrieval_enabled` kill switch.
- [x] **5.2** Sparse (`match_articles` FTS, pure-match leg `match_articles_fts`) + dense candidates fused via RRF (k=60), deduped by article id.
- [x] **5.3** `parse_temporal_bounds()` (relative + absolute + between/since) constrains both legs; RPC applies bounds **after** a 4× over-fetched ANN scan (HNSW+filter gotcha, Pillar C mitigation (a)). Time-decay re-rank applies only to unbounded queries; **gate-tuned floor 0.9 / halflife 180d** — the first attempt (0.5/30d) regressed Recall 0.875→0.833 by halving June/July targets below fresher neighbours.
- [x] **5.4** `theme_first_seen` maintained at ingest (insert-if-absent in `_save_to_supabase`, backfilled from the archive); Sage's FIRST APPEARANCE tag now uses the true archive date, render-time window scan kept only as offline fallback.
- **Gate**: side-by-side eval old-vs-new retrieval on the labelled question set + latency budget check. **PASSED 2026-11-28** (`python -m core.retrieval_eval --gate`, 24 questions): dense 0.875 → hybrid **0.875** (no regression; q05/q21 recovered after decay tuning), hybrid p95 **1918ms** ≤ 3000ms budget (mean 1587ms). Verdict + per-question scores snapshotted to `app_settings.retrieval_eval_latest`. Note: same-day dense control is 0.875, not the 0.917 recorded 2026-11-27 — the archive grew; the controlled comparison is the valid one.

### Phase 6 — Hierarchical memory & monthly rollups
- [x] **6.1** `monthly_syntheses` table + monthly rollup job generating Tier 3 syntheses per theme *(landed 2026-11-28; the 4.5 coverage gate prerequisite was satisfied 2026-11-27)*. Runs best-effort in `BackgroundRefresher` (the scheduled GitHub Actions pipeline is still the §6 target) + `backfill_monthly_syntheses.py` CLI as the future cron entry point. Cadence: completed months once (idempotent), current month every 14 days, mid-month-written completed months regenerate once after rollover. 47 rollups backfilled across 2026-05→11; History page shows them read-only. Details: [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md).
- [x] **6.2** Tier-aware assembly: macro queries pull Tier 3 rollups; drill down to Tier 1 only for cited milestones *(landed 2026-11-28, eval-gated)*. Older completed months render as Tier-3 macro blocks in `build_wiki_context` (current month + recent-2 dates stay Tier-2); the hybrid article leg gets a milestone-biased query (per-milestone sub-queries remain Phase 7 Scout work). Gate PASSED: faithfulness 0.925 → **0.975**, chars/covered-month **−80%**, month coverage 0.90 (`python -m core.sage_eval --gate`, `eval_sets/sage_macro_faithfulness.json`, snapshot `sage_eval_latest`). Details: [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md).

### Phase 7 — Multi-agent synthesis (Pillar E; gated on Phase 0 tracing being live) — CLOSED 2026-11-28
- [x] **7.1** Sage Scout: sub-query generation + retrieval execution (traced as nested spans). `TaskType.SAGE_SCOUT`, 2–3 sub-queries, hybrid retrieval per sub-query under `sage.retrieval` spans; evidence **augments** the fast path (never replaces).
- [x] **7.2** Sage Fact-Checker: statement-level faithfulness against retrieved context. Dedicated `SAGE_FACTCHECK` prompt (exaggeration/generalization counts as unsupported); the Phase 2 judge still grades every published reply post-hoc. Bounded revision: flagged statements dropped unless explicitly supported.
- [x] **7.3** Sage Analyst: final synthesis in AI Pulse voice; full trace visible end-to-end in Langfuse — one `sage.pipeline` parent span per reply, shared `correlation_id` across all `llm_calls` rows.
- **Gate (PASSED 2026-11-28, run 2):** `python -m core.sage_eval --gate7` — deep **0.950** vs fast 0.900 (no regression, improved), coverage 0.90, mean latency 44.1s ≤ 60s, 8/8 scored. Run 1 FAILED (0.863) — evidence replacement + soft revision; fixed by augmentation + drop-on-flag. Opt-in UI toggle (default off); Sage extracted to `pages/11_Sage.py`; focused reference **docs/SAGE.md**. Details: [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md).

### Phase 8 — Sage improvement loop (evaluate → *improve* the agent)

Phase 0 and Phase 2 measure Sage — traces, and a per-reply faithfulness score with named `unsupported_claims`. Nothing yet feeds that signal back into the agent that produces the answers, so evaluation is currently descriptive, not corrective. This phase closes the loop, giving Sage the same "evaluate → remediate → re-measure" cycle the summariser already has via `core/auto_remediation.py`.

- [x] **8.1** Eval-driven exemplar memory *(landed 2026-11-28)*: `core/sage_exemplars.py` — newest ≥0.95-scored replies as positive few-shot exemplars (Q + condensed A; shape not facts — no context copy stored), judge-flagged claims + reader corrections as negatives; bounded block injected in both modes; kill switch.
- [x] **8.2** Grounding guard *(landed 2026-11-28)*: `core/sage_guard.py` — rolling mean <0.8 (≥10 judgments) → strict cite-or-drop mandate + temp cap 0.2; **auto-revert at ≥0.85** (hysteresis); checked after every judge insert; audited to `app_settings.sage_grounding_state`; page-7 toggle, off by default.
- [x] **8.3** Human-feedback signal *(landed 2026-11-28)*: 👍/👎 + optional correction on every reply (`sage_reply_feedback` table, local fallback); down-ratings with corrections become negative exemplars; ratings surfaced on page 8.
- [x] **8.4** Regression gate *(landed 2026-11-28)*: `python -m core.sage_eval --gate8` — current assembly vs the live rolling baseline AND the previous gate8 snapshot (eps 0.02, ≥10 baseline judgments); documented shipping rule in docs/SAGE.md.
- **Gate (PASSED 2026-11-28)**: gate8 current macro mean **0.925** ≥ live baseline (0.307, n=14 — depressed by the now-fixed 8k judge truncation; recovers as fair judgments accumulate). Every loop action audited in `app_settings`; judge signal fixed (`EVAL_SAGE_CONTEXT_CHARS` 8000→60000). The rolling "claims list shrinking" watch continues on page 7. Details: [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md).

### Phase 9 — Conversation memory & interaction quality *(opened 2026-12-02)*

*Opened from a full assessment of the conversation module (`core/sage_conversations.py`, prompt folding in `sage_agent.py`/`sage_pipeline.py`, `pages/11_Sage.py`). Findings, in severity order: (1) conversation history is folded into every prompt **unbounded** — per-turn cost/latency grow linearly, stale answers dilute grounding, and claims recycled from prior replies (whose contexts are gone) trip the faithfulness judge, polluting the rolling baseline the guard and gate8 defend; (2) follow-up questions ("what about Gemini?", "and in October?") go to hybrid retrieval and temporal parsing as bare fragments — the Scout never sees conversation either; (3) scope changes mid-thread are silent, saved Custom-Range/source scopes don't persist, and a saved "Current Month (November 2026)" preset silently restores as Last-30-Days in a later month; (4) engine-failure notices persist as normal Sage turns and re-enter prompts, with no retry; (5) generation is blocking — a refresh mid-reply loses the turn, new threads aren't auto-saved (judge/feedback rows carry `conversation_id=None`), and deep-mode stages are invisible until completion. Sub-steps are independently shippable; 9.1–9.2 touch prompts/assembly and must pass gate8 before shipping.*

- [x] **9.1** Bounded conversation memory *(landed 2026-12-02)*: shared `fold_conversation()` used by both paths — history under `sage_history_char_budget` (16k chars) folds verbatim (byte-identical legacy); over budget, the last `sage_history_verbatim_msgs` (6) stay verbatim and older turns render as a bounded "EARLIER CONVERSATION (condensed memory — NOT evidence)" digest (extractive `_condense_text`, oldest entries dropped first — deterministic, no extra LLM call; an LLM rolling summary is a later refinement only if evals show the digest loses continuity). Persona rule: prior replies are conversation memory, never evidence — re-ground every claim in the current context. Notice messages (`kind: "notice"`) excluded from the fold; the UI marks them via `is_notice_response()` and skips rating/evidence widgets. Kill switch `sage_history_budget_enabled`. Details: [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md).
- [x] **9.2** Follow-up query condensation *(landed 2026-12-02)*: new `TaskType.SAGE_CONDENSE` (scout-shaped routing, temp 0.1, verbatim, no deterministic fallback). Conservative trigger — prior exchange exists AND latest message < `sage_condense_trigger_chars` (100) AND anaphora/fragment markers — one cheap call rewrites it into a standalone question for `build_wiki_context` + deep-mode Scout (`question=` override); the original message stays in the conversation fold and the judge. Any failure/overlong output → original question (never fatal). UI "🔎 Interpreted as" caption. Kill switch `sage_condense_enabled`. Details: [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md).
- **Gate (9.1+9.2, PASSED 2026-12-02)**: `python -m core.sage_eval --gate8` — current **1.000** (8/8) vs live baseline 0.381 (n=16) AND same-day pre-change control **0.975**. First run scored 0.887 vs the stale 2026-11-28 snapshot (0.925) — a same-day control (stash → gate → restore → gate, the Phase 5 methodology) showed the drop was run variance, not the change. 128 targeted tests pass (`test_sage_agent.py`, `test_sage_pipeline.py`, `test_gateway_sage_tasks.py`, `test_sage_conversations.py`).
- [x] **9.3** Scope fidelity *(landed 2026-12-02)*: resolved `date_from`/`date_to`/`source_filter` persist with the thread (payload keys + native-table columns via `supabase/migrations/21_sage_conversation_scope.sql`; the native `sage_conversations` table itself had never been created — discovered during 9.3, both migrations applied 2026-12-02 and the 2 existing threads backfilled from `sync_metadata`). Every turn stamped with its `scope`; different-scope replies captioned; `fold_conversation` tags earlier turns `[scope then: …]` (inert for unstamped threads/eval sets). Stale "Current Month" presets re-anchored on load; custom ranges + source filter restore exactly (widget keys set directly). Gate8 PASSED (0.925; the fold diff is byte-identical on the eval path — a 0.912 run vs the 1.000 snapshot was confirmed as run variance before re-gating). Details: [docs/ROADMAP_HISTORY.md](docs/ROADMAP_HISTORY.md).
- [x] **9.4** Failure notices & retry *(landed 2026-12-03)*: notice marking + fold exclusion + widget skip landed with 9.1; ↻ Retry on a trailing notice re-runs the last question in place (notice popped, no duplicate user turn).
- [x] **9.5** Thread reliability & visible progress *(landed 2026-12-03)*: thread auto-created and user turn persisted BEFORE generation (judge/feedback rows get a real `conversation_id`; refresh-safe); per-message UUIDs key the rating/correction widgets (feedback linkage stays question-text-based — a `message_id` column is a future schema add); deep-mode `st.status` live stage progress via a `progress` callback on `chat_with_sage_deep` (errors swallowed, never fatal); deep-pipeline metadata + "Interpreted as" caption persisted on the message so they survive the post-reply rerun. Token streaming deferred until the gateway supports it.
- [x] **9.6** Interaction polish *(landed 2026-12-03)*: clickable starter prompts (with Full-Archive scope widening so historical starters don't intersect the default window to nothing); conversation rename (✏️ popover) + title search (🔍 popover); export enriched with resolved window/source + per-reply mode/scope footnotes; **suggested drill-downs** — one cheap `SAGE_FOLLOWUPS` call per real reply, 2 chips under the latest reply (persisted, degrade to nothing, kill switch `sage_followups_enabled`); **Tier-2/3 citation popovers** — `parse_reply_citations` extracts `[Theme · Run date]` / `[Theme · Month YYYY-MM]` cites and an on-demand button fetches the exact briefs/rollups (Pillar D now covers all three tiers). **Phase 9 CLOSED 2026-12-03.**
- **Gates**: 9.1/9.2 — `tests/test_sage_agent.py`, `tests/test_sage_pipeline.py`, `tests/test_gateway_sage_tasks.py` + **gate8** (9.1 should *raise* the judge baseline by removing stale-citation false positives). 9.3–9.6 — targeted tests + manual smoke; no assembly/prompt change except 9.3's scope annotation (gate8 if it lands in the prompt).

---

## 6. Deployment & Operations

### Verdict on Streamlit
**Keep Streamlit as the UI.** It is the right tool for a single-user analytics dashboard — a FastAPI+React rewrite would cost weeks and buy nothing at this scale. What *should* change is the operational shape around it:

1. **Decouple ingestion from the request thread.** Today `BackgroundRefresher` runs as a thread on app load (12h cache). Target state: a **scheduled pipeline** runs ingestion/classification/summaries/embeddings daily and writes to Supabase; the app becomes read-mostly and starts instantly.
   - **Recommended (free): GitHub Actions cron** (~daily, off-peak minute) running the pipeline as a job. Secrets via GitHub Actions secrets. Free for public repos, generous free minutes for private ones.
   - pg_cron inside Supabase is *not* suitable — it can't call external LLM APIs cleanly; keep it for DB-only maintenance (rollup triggers, retention pruning) if ever needed.
   - Keep the on-load background refresh as a *fallback* for local/first-run, not the primary path.
2. **Hosting options (free-first):**

| Host | Cost | Notes |
|---|---|---|
| Local (status quo) | Free | Fine while this is a personal tool; nothing to migrate until you want always-on access |
| **Hugging Face Spaces (CPU Basic)** | Free | 2 vCPU / 16 GB RAM / 50 GB disk; sleeps after 48h idle (keep-alive via UptimeRobot ping); Streamlit SDK supported — **best free always-reachable option** once ingestion is decoupled |
| Streamlit Community Cloud | Free | Deploys from GitHub on push; viewer allow-lists for privacy; sleeps on inactivity; modest resources |
| VPS (e.g. ~$5/mo) | Paid | Only needed if self-hosting Phoenix/Langfuse or wanting zero sleep + custom domains |

3. **Supabase stays the single source of truth** (already the design intent — `app_settings` exists precisely because cloud deploys have ephemeral filesystems). Everything stateful (history, conversations, embeddings, llm_calls, rollups) lives there; the host is stateless and replaceable.

### Cost posture
- **Free stack end-to-end is viable**: Supabase free (500MB DB — embedding math in Pillar A), HF Spaces free, GitHub Actions free, Langfuse Cloud Hobby free, Gemini/Qwen-Cloud existing keys.
- **Paid trigger points** (only when hit): Supabase storage/RAM pressure (compute add-on), always-on hosting (VPS), Langfuse retention/features (Core), heavier embedding volume.
- With `llm_calls` recording every call, upgrade decisions become data-driven rather than speculative.

---

## 7. References (researched 2026-10)

- Langfuse self-hosting stack & ClickHouse acquisition: [Langfuse GitHub](https://github.com/langfuse/langfuse/), [production self-host writeups](https://cloud.tencent.com/developer/article/2698255)
- Observability comparison (Langfuse vs LangSmith vs Phoenix): [2026 platform comparison](https://zhuanlan.zhihu.com/p/2070013256492643730), [Langfuse vs LangSmith](https://zhuanlan.zhihu.com/p/1979937430023980217)
- Supabase pgvector guidance: [pgvector docs](https://supabase.com/docs/guides/database/extensions/pgvector)
- HF Spaces free tier & keep-alive: [deployment walkthrough](https://post.smzdm.com/p/avg57884/)
- AgentOps (session replay, self-host monitoring): [AgentOps monitoring comparison](https://blog.csdn.net/2501_91590464/article/details/162110801)
- Langfuse Cloud metered billing shape: [Stripe case study](https://stripe.com/en-br/customers/langfuse)
- Langfuse Cloud Hobby pricing (~50k units/mo, 30-day retention): from training knowledge — **verify at [langfuse.com/pricing](https://langfuse.com/pricing)** before committing.
