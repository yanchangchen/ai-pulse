# Roadmap History — Completed Phases & Decisions

Implementation record for work that has already landed, moved out of `Future.md` to keep the
roadmap lean. Entries are preserved verbatim from the roadmap at completion time — they record
*what shipped, how, and the gotchas discovered along the way*, so future phases can build on
them without re-deriving. Pending work lives in [Future.md](../Future.md) (Sage RAG) and
[docs/ROADMAP_V2.md](ROADMAP_V2.md) (Phases 10–15).

---

## Phase 1 — Sage conversational foundations (Completed)

- [x] **Phase 1 (Completed)**: Fix query order, period selector (Last 7d, 30d, Sep 2026, All Time, Custom), theme filtering in chat, conversation persistence (JSON/Supabase sync), Markdown export.

---

## Phase 0 — Foundations: routing + observability

*(0.1–0.3 done and gate verified 2026-10; only 0.4 — Docker packaging — remains, tracked in
Future.md.)*

- [x] **0.1** Route Sage through `core/ai_gateway` (new `sage_chat` task policy): gains fallback chain, health tracking, provenance chips for free. *(Done 2026-10: `SAGE_CHAT` TaskType, Ollama-primary policy with Gemini fallbacks, `chat_with_sage` rewritten to gateway contract returning `{"response", "provenance"}`, provenance caption in the UI.)*
- [x] **0.2** Extend `Provenance` to carry token usage; add `llm_calls` table + gateway hook so every call (Sage, summariser, classifier, evaluator) is persisted with tokens/latency/cost_class. *(Done 2026-10: `Provenance.tokens_in/out` populated from provider usage; `core/ai_gateway/call_log.py` fire-and-forget writer; `insert_llm_call` on the Supabase manager; `supabase/migrations/11_llm_calls.sql` — note `correlation_id` is VARCHAR(40), not UUID, matching the 8-char request ids.)*
- [x] **0.3** Langfuse Cloud Hobby account + OTel span export from the gateway (env-gated no-op when keys absent). Link `trace_id` into `llm_calls`. *(Done 2026-10: `core/ai_gateway/tracing.py` — one span per gateway execution, OTLP HTTP export to `{LANGFUSE_HOST}/api/public/otel/v1/traces` with Basic-auth keys, `gen_ai.*`/`langfuse.observation.*` attributes so LLM calls render as generations, input/output capped at ~2000 chars. `Provenance.trace_id` (32-char hex) flows into the `llm_calls` row. Keys resolve via the `config.settings` chain (`LANGFUSE_PUBLIC_KEY`/`SECRET_KEY`/`HOST`); conftest autouse fixture pins tracing off in tests. Deps: `opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http`.)*
- **Gate**: a Sage chat produces a visible trace in Langfuse and a row in `llm_calls`. *(Verified 2026-10 with a real US-region Langfuse Hobby project: one live `sage_chat` gateway call exported a span with no OTLP errors and the newest `llm_calls` row carried the matching 32-hex `trace_id`. Project is US-region — `LANGFUSE_HOST = https://us.cloud.langfuse.com` in secrets.toml.)*

---

## Phase 2 — Article-level grounding (sparse retrieval only, no vectors yet) — CLOSED

- [x] **2.1** Add `articles` retrieval to Sage context assembly (SQL: recent + keyword match within budget), alongside theme summaries. *(Done 2026-10: `SupabaseManager.get_articles_for_context()` fetches a bounded newest-first candidate window (theme/source/date filters, no SQL keyword matching — that's Phase 2.3 FTS); `core/sage_agent.py` scores candidates against the question client-side (`score_article_relevance`, title ×2) and renders the top `ARTICLE_TOP_K`=15 as an `=== ARTICLE EVIDENCE ===` section within a 30% slice of the char budget, unused budget flowing back to summaries. Local fallback flattens `themed_articles` from history.json. No keyword matches → newest-first, so Sage always has some Tier-1 grounding. Links carried but not rendered (Phase 2.2). Sequencing decision: the faithfulness judge below is a separate follow-up task — no pre-2.1 baseline will be recorded; judge scores start from post-2.1.)*
- [x] **2.2** Citations: Sage prompt gains article links from `articles.link`; UI renders them (accordion/evidence popover — Pillar D). *(Done 2026-10: `_render_article_section` appends a `Link:` line to each brief and returns the rendered-article list (title/source/date/link/snippet) as `build_wiki_context()["articles"]`; system prompt instructs Sage to attach context links as Markdown hyperlinks and never invent URLs. Links sanitised to http(s) only (`_safe_link`) since scraped URLs are untrusted. `pages/5_History.py` renders a `📰 Article Evidence (N)` accordion under each assistant message — the list is persisted as an `articles` key on the message dict, so popovers survive conversation reload (JSONB-friendly extra key; Supabase + local JSON paths both pass it through).*
- [x] **2.3** Add `tsvector` column + GIN index on `articles`; switch keyword matching to proper FTS queries. *(Done 2026-10: `supabase/migrations/12_fts_articles.sql` adds a `search_vector` GENERATED ALWAYS tsvector (title weight A, summary weight B — title×2 semantics in SQL) with a GIN index and an invoker-rights `match_articles(query, filters, result_limit)` RPC ranked by `ts_rank` (PostgREST's built-in fts filter can't ORDER BY `ts_rank`, so a function is the standard pattern; no backfill needed — STORED generation populates existing rows). `get_articles_for_context(query=...)` routes to the RPC when a question is supplied, degrading to the existing newest-first window on RPC failure or empty match — pre-migration databases keep working. `build_wiki_context` passes the raw question (websearch_to_tsquery does its own parsing); `_select_articles` client-side scoring stays the final provider-agnostic ranking step, and the local history.json fallback (no Postgres → no FTS) is unchanged. Riding along: `SAGE_SYSTEM_PROMPT` reworked to answer-first format — Direct Answer → Evidence (chronological for trend questions) → Assessment — with new grounding rules for partial-evidence scope, conflicting-evidence surfacing, and concrete numbers over vague characterisations; all 2.1/2.2 groundedness invariants kept. Sparse half of Pillar A.)*
- **Gate**: faithfulness judge for Sage answers added to eval infra — baseline scores recorded. *(Done 2026-10: `record_sage_faithfulness()` in `core/evaluator.py` judges each successful Sage reply chat-time, fire-and-forget on a daemon thread (the `llm_calls` pattern — the context string and the answer coexist only at the moment of reply, so judging later would rebuild a drifted context). One `TaskType.EVALUATE` call via `GatewayJudgeLLM` scores the answer against the exact wiki/article context it was given; only successful judgments insert a `sage_evaluations` row (`supabase/migrations/13_sage_evaluations.sql` — per-reply shape, not `quality_evaluations`, which is run-scoped with NOT NULL summary columns), so judge outages skip rows rather than masquerade as hallucination. Page 7 renders the rolling mean, per-reply history, and recent unsupported claims. Baseline caveat, per the recorded sequencing decision: no pre-2.1 baseline exists — scores start from post-2.3, and Phase 3 changes are measured against that batch. **Phase 2 closed.**)*

---

## Phase 3 — Embedding pipeline (Completed 2026-11-10)

*(Dense half of Pillar A. Provider decision and comparisons: [EMBEDDING_PROVIDERS.md](EMBEDDING_PROVIDERS.md).)*

- [x] **3.1 Storage (2026-10-26).** Enabled `vector`; added `article_embeddings` with `UNIQUE(article_id)` (one curated title+summary per article, no chunking yet), `embedding vector(768)`, denormalized `run_date`, `chunk_text` + `embedding_model` for audit/re-derivation, an HNSW cosine index, and the invoker-rights `match_article_embeddings` RPC.
- [x] **3.2 Gateway provider (2026-10-26).** `TaskType.EMBEDDING` carries a text batch in `embed_inputs` (empty prompt), skips templates/schemas, and writes vectors through the same health/retry/provenance/`llm_calls`/OTel wiring as every other task. `GeminiProvider.embed()` pins `output_dimensionality=768`. The policy intentionally had `fallback: []` — a rule-based embedding is meaningless and a cross-model fallback would mix vector spaces.
- [x] **3.3 Ingest-time embedding (2026-10-26).** `core/bg_refresher.py` calls `embed_unembedded_articles()` after persistence; best-effort, never fails a run.
- [x] **3.4 Resumable backfill (2026-10-26).** `backfill_embeddings.py` + the `get_unembedded_articles` RPC: the LEFT JOIN is the cursor, so an interrupted run simply resumes. Batching (50/call) and an inter-batch sleep provide rate-limit headroom.
- [x] **3.5 Cloudflare Workers AI migration (2026-11-10).** Gemini's free embedding quota was the throughput bottleneck (45 of 67 logged calls failed with 429 at 100 req/min; only 750 of 6,304 articles embedded). Migrated to `@cf/baai/bge-base-en-v1.5` via the OpenAI-compatible `/ai/v1/embeddings` endpoint.
  - **Explicit switch:** `EMBEDDING_PROVIDER` (default `gemini`) selects the route from `EMBEDDING_ROUTE_PRIMARY`; registering `CF_ACCOUNT_ID`/`CF_API_TOKEN` does not move traffic. The `embedding` fallback chain stays empty for both providers because cosine distance is only meaningful within one model's space.
  - **Context-fit bypass:** `_execute_inner()` used to check the batch's *summed* token estimate against a model window. Cloudflare's 512-token cap is **per text**, so a normal 50-article batch would have been skipped. `TaskType.EMBEDDING` now bypasses context-fit; a regression test covers a 50-item batch.
  - **Idempotent upsert:** `insert_article_embeddings()` changed from append-only to `upsert(rows, on_conflict="article_id")`, enabling in-place re-embedding under `UNIQUE(article_id)`. One retry was added for a transient Windows `WinError 10035` socket failure under rapid backfill traffic.
  - **Usage telemetry:** Cloudflare's OpenAI-compatible embeddings response omits `usage` (verified 2026-11-10), so the adapter records an estimated `tokens_in` (~3 chars/token) to keep `llm_calls` quota tracking usable; the Cloudflare dashboard remains exact. Migration rows written before this fix carry zero token counts — use call count / the dashboard for that one-off burst.
  - **Forced re-embed + resumability:** `backfill_embeddings.py --reembed` reads each row's stored `chunk_text` and re-embeds it. `get_articles_for_reembedding(exclude_model=...)` filters out rows already carrying the target model, so every successful upsert removes its rows from the next query — a rerun resumes instead of redoing the first page (observed: the first attempt stopped after 100 rows on a socket error; the retry continued from row 101 without loss).
  - **Migration result (2026-11-10):** 750 existing Gemini rows re-embedded, 5,554 backlog articles embedded → **6,304/6,304 (backlog 0)**, `embedding_model` 100% `@cf/baai/bge-base-en-v1.5`, all rows accepted by the `vector(768)` column. Cloudflare embedding calls all succeeded; the only failures in `llm_calls` were historical Gemini 429s.
- **Gate (passed 2026-11-10):** `core/retrieval_eval.py` scored **Recall@10 = 0.833** across all 8 questions (per-question 0.67–1.00), snapshot in `app_settings.retrieval_eval_latest`. Caveat: the recorded 0.510 baseline was Gemini on a partial ~100-row index, so the improvement reflects both the model and full coverage — treat it as directional, not a controlled model comparison. The 3.6 14-day quota/error/latency watch ran 2026-11-10 → 2026-11-27 and closed healthy (below).

---

## Phase 3.6 — Metrics watch (closed 2026-11-27)

The contingent 14-day watch after the Cloudflare migration (thresholds defined in
[EMBEDDING_PROVIDERS.md §8](EMBEDDING_PROVIDERS.md)). **Verdict: every gate healthy —
Option C (Render) is NOT triggered; Cloudflare stays the embedding provider.**

Results over the watch window (steady-state Nov 11–26; the Nov 10 backfill burst —
268 calls, 58k tokens, 3×429 — excluded per the watch rules):

| Metric | Observed | Threshold | Verdict |
|---|---|---|---|
| Quota headroom | 1–3 calls/day, 0.9k–13.2k tokens/day (peak Nov 18) vs ~1–2M tokens/day estimated free → ~1% | ≤25%, no day >50% | ✅ |
| Errors | 28/28 steady-state calls succeeded. All 9 failures in the window were 429s: 6 pre-migration Gemini (Nov 8–9) + 3 backfill-day | <1%; trigger >5% × 3 days | ✅ |
| p95 latency | 387–1,794 ms every steady-state day | <2 s | ✅ |
| Backlog | 0 — 7,006/7,006 embedded (up from 6,304; ~41 new articles/day all kept up) | 0, then < one day's ingest | ✅ |
| Model uniformity | 100% `@cf/baai/bge-base-en-v1.5`, all rows exactly 768 dims | single model, 768 dims | ✅ |
| Retrieval quality | Re-gated on a new curated set: **Recall@10 = 0.917** (24/24 scored) | no >5 pp drop vs baseline | ✅ (new baseline) |

Caveats: `tokens_in` is the adapter's ~3-chars/token estimate (Cloudflare omits `usage`);
the dashboard Neurons graph remains the exact quota source. Zero-call days (Nov 16–17,
21, 27) had no ingest; backlog 0 confirms nothing pending.

**Eval-set loss & recreation.** The original 8-question seed
(`data/eval_retrieval_questions.json`, baseline 0.833) lived in gitignored `data/` and
was lost — the retrieval gate could not be re-run, which also blocked Phase 5's
old-vs-new comparison. Recreated 2026-11-27 as **`eval_sets/retrieval_hit_rate.json`**
(git-tracked): 24 questions curated against the live archive, covering all 7 themes,
each with 2–3 expected keywords verified present in the target article's `chunk_text`
(title + summary) and a `target_title` provenance field. New baseline **Recall@10 =
0.917** — 21 questions at 1.00; honest weak spots kept as hard cases: SOCI cold-start
(q06, 0.00), OpenAI Lockdown Mode (q19, 0.33), Anthropic IPO (q24, 0.67). The old 0.833
is NOT directly comparable (different questions); 0.917 is the Phase 5 gate baseline.
Snapshot now carries `set_id`, `ran_at`, and `per_question` scores in
`app_settings.retrieval_eval_latest`.

**Infrastructure shipped with the closure:**
- `core/eval_sets.py` — generic registry: any `eval_sets/*.json` matching the schema
  is discoverable; pagination + best-effort results helpers, no Streamlit imports.
- `pages/9_Eval_Sets.py` — browses every eval set, 20 questions/page with prev/next,
  ground-truth keywords + target article + latest per-question score per card.
- `core/retrieval_eval.py` now loads from the registry (`RETRIEVAL_SET_ID`), and the
  snapshot includes per-question results for the UI.
- `pages/10_Blog.py` + `core/blog_index.py` — searchable rendering of BLOG.md
  (case-insensitive AND search over entry titles + bodies).

**Decision order if a future re-check trips a threshold** (unchanged): **Option C
(Render, `BAAI/bge-base-en-v1.5`) first** — same weights as Cloudflare → same vector
space → routing change, no re-embed. **Option B (Jina)** second — different weights →
full re-embed; reserve for multilingual/long-context needs or if A and C are both
constrained. Tracking queries for ad-hoc re-checks: [EMBEDDING_PROVIDERS.md §8](EMBEDDING_PROVIDERS.md).

---

## Phase 4 — Full-coverage article processing (4.1–4.6 landed)

*(4.1 skip visibility and 4.2 fallback-ledger truthfulness landed 2026-10-26/27 —
see the BLOG.md entry for that week. 4.3–4.6 below landed 2026-11-27.)*

- [x] **4.3 Fair drain / backlog carryover (2026-11-27).** Three pieces:
  - **Counter:** `articles.times_seen` (`supabase/migrations/15_times_seen.sql`) counts
    runs classified-but-not-summarised; reset to 0 on inclusion. Maintained by the
    `record_article_seen(theme, waiting[], included[])` **UPDATE-only** RPC —
    PostgREST upserts cannot express per-row increments, and a partial-column
    upsert would insert title-less rows for articles whose first `save_articles`
    happens after summarisation. Partial index on `(theme_name, times_seen) WHERE
    times_seen > 0`. Local JSON fallback `data/times_seen.json` keeps pre-migration
    and offline deployments working (`core/processed_articles.py`:
    `get_times_seen` / `record_run_seen`, Supabase-preferred like the processed ledger).
  - **Aging boost:** `_rank_articles_by_relevance` adds `aging_boost_per_run ×
    times_seen` (default 2.0 via `get_summariser_settings()`, 0 disables) to the
    shared keyword-relevance score, so waiting articles monotonically rise and
    drain inside the 14-day window. The orchestrator computes `waiting_hashes` =
    unprocessed − surfaced (NOT the skipped complement, which also contains
    already-processed articles) on all three paths (gateway, extractive fallback,
    extractive-only mode) and advances the counter before `mark_processed`.
  - **Aged-out record:** `history_manager._record_aged_out()` at persistence diffs
    the previous run's `waiting_hashes` against the current classified set;
    departed hashes become `aged_out_articles` (title/source/link/hash/last_seen)
    on the summary + `generation_log`, rendered by the History page's 🍂 expander
    in both local and Supabase modes. A feed dropping an article early is recorded
    too; if it returns later it re-competes as unprocessed (ledger unchanged).
  - **Migration batching decision:** Future.md originally batched this migration
    with 5.4's `theme_first_seen`; shipped separately because 4.3 needs the counter
    now and 5.4 is gated behind Phase 5 retrieval work. 5.4 adds its own migration.
  - Tests: `tests/test_fair_drain.py` (17 tests: boost on/off, counter local+cloud,
    RPC shape, aged-out diff incl. generation_log-only prev runs, orchestrator
    waiting set).
- [x] **4.4 Budget-aware capacity (2026-11-27, eval-gated).** Flat
  `MAX_ARTICLES_PER_SUMMARY = 12` retired from the run pipeline (constant kept for
  legacy importers); selection ranks to `max_articles_per_summary` (default 50,
  `get_summariser_settings()`) then `split_articles_for_prompt` fills to the char
  budget (1.8M chars on Qwen's 1M window — the ceiling binds, not the window).
  `article_summary_chars` (default 300) controls per-article truncation.
  - **Gate experiment** (`eval_capacity_gate.py`, controlled same-pool arms
    on the freshest run, ~272 articles / 5 themes >12): A = legacy 12/300,
    B = 50/300, C = 50/500. **True coverage (narrative-only): A 38.4% → B 54.9%
    (+16.5pp); C 56.5%** (+1.6pp over B, within single-run sampling noise at
    higher token cost → 300 kept). Processed fraction 22% → 81%; input tokens
    ~1.7× (17k → ~22-26k per arm). Per-fed-article naming rate 93% → 61%:
    synthesis compression is real; 4.5's per-batch briefs are the remedy. The
    70% absolute Coverage threshold remains open until 4.5.
  - **Measurement bug found & fixed:** the first experiment passed full summary
    dicts into `coverage_judge`, whose join of *all* dict values read the 4.1
    `skipped_articles` title payload as prose — inflating A to 98% and reversing
    the gate's apparent direction. Production was unaffected (the evaluator's
    `_load_summaries_for_run` selects only narrative columns), but
    `coverage_judge` now joins `_NARRATIVE_SECTION_KEYS` only, with regression
    tests (`tests/test_coverage_hygiene.py`). Lesson: a recall metric must
    whitelist prose sections; any metadata payload carrying titles is a leak.
  - **Environment note:** two experiment runs hit Qwen 180s timeouts followed by
    Gemini fallbacks hanging 702s / 8329s (DNS `getaddrinfo failed`); the Gemini
    provider lacks an effective timeout bound — candidate reliability fix,
    tracked outside this phase.
  - Tests: `tests/test_capacity.py` (6: defaults, ceiling, override, budget bind,
    truncation knob ×2) + adapted skip-complement test.
- [x] **4.5 Chunked overflow / map-reduce (2026-11-27, eval-gated).**
  `generate_theme_summary_mapreduce`: MAP = ranked pool sliced into
  `mapreduce_batch_size` (12) batches, each through the unchanged
  `generate_theme_summary_gateway` (semaphore 3); REDUCE = one gateway call
  merging all batch briefs + prior context under a preserve-every-name mandate
  (section-1 target 120 words/batch capped 600; further reading merged, deduped,
  kept whole). Reduce failure → `_merge_intermediates_deterministic`
  (concatenated sections, deduped reading; source `extractive:mapreduce_merge`).
  Included = union of batch-fed hashes (4.1/4.3 ledgers stay truthful); trigger
  only when unprocessed pool > ceiling; cost bounded by `mapreduce_max_batches`
  (8 → 96 articles/theme/run), remainder waits via 4.3.
  - **Reduce output budget scales** (`min(8000, max(settings, 1600+220×batches))`):
    the single-pass 2200 max_tokens would truncate the merged reading list
    mid-entry and silently drop names — caught pre-gate, regression-tested.
  - **Gate (arm D of `eval_capacity_gate.py`, same pool as 4.4):** coverage
    **74.12%** (189/255) — clears the ≥70% absolute threshold 4.4 left open;
    processed **251/274 (92%)**; missed 66 (B 115, A 157); fed-naming ≈75%
    (B 61%, A 93% at 12 fed). Cost: 26 logged calls, 66.6k tokens in / 34.1k out,
    340 s, 0 failures (~3× single-pass input; only overflow themes pay it, so
    steady-state daily runs mostly stay single-pass). **6.1 gate satisfied.**
  - Residuals: 66 pool articles still unnamed (reduce compression is real but
    bounded); 23 articles beyond the batch bound wait via aging. 4.6
    prioritisation and Phase 5 retrieval are the next levers, not more capacity.
  - Tests: `tests/test_mapreduce.py` (6: defaults, batching+union, cost bound,
    deterministic merge+dedupe, reduce budget scaling, orchestrator trigger).
- [x] **4.6 Prioritisation refinements (2026-11-27, deterministic gate).**
  Four ranking signals added to `_rank_articles_by_relevance`, each a knob via
  `get_summariser_settings()` (each 0 disables that signal; all 0 + aging 0 =
  legacy relevance order):
  - **Recency** (`recency_weight`, default 1.0): bonus decaying linearly to 0 at
    `DAYS_LOOKBACK` (14) days old; also the first tie-break (score desc →
    published_date desc → insertion order). Missing/unparseable dates are
    neutral, never penalised.
  - **Source diversity** (`source_diversity_penalty`, default 1.5): greedy
    selection subtracts the penalty per already-picked article from the same
    source — the extractive engine's diversity-filter pattern applied to prompt
    selection. Demotes, never drops: small pools still feed everything.
  - **Near-duplicate demotion** (`near_duplicate_penalty` 4.0,
    `near_duplicate_threshold` 0.8): greedy title-token Jaccard clustering in
    base-score order; syndicated copies (e.g. MarkTechPost reprints) score below
    the representative but stay selectable, so the processed ledger stays
    truthful.
  - **Gate confidence** (`gate_confidence_weight`, default 0.5): bonus scaled by
    classification gate (1 keyword → 1.0, 2 TF-IDF / 3 LLM → 0.7, 4 heuristic →
    0.0, missing → neutral 0.4). Applies to freshly classified articles;
    Supabase-restored articles carry no `gate` column and stay neutral.
  - **Gate** (`eval_ranking_gate.py`, deterministic same-pool before/after —
    ranking changes selection, not capacity, so no LLM arms; 4.3 precedent):
    freshest run, 273 articles / 7 themes, cap 50. Only Agentic Systems &
    DevTools exceeds the cap (84): distinct sources **19 → 24**, mean article
    age **7.27 → 6.34 days**, 40/50 selection overlap, duplicate pairs fed
    0 → 0 (no syndication in this pool at Jaccard 0.8 — the signal is
    unit-tested for when it appears). Other themes select identically
    (pool ≤ cap; ordering only). Results: `scratch/eval_4_6_results.json`.
  - Composition with 4.3 verified: the aging boost still flips order for
    long-waiting articles (regression test); map-reduce batch composition
    inherits the refined order unchanged.
  - Tests: `tests/test_ranking_refinements.py` (20: per-signal on/off, decay,
    tie-breaks, threshold respect, never-drop guarantees, neutral missing
    fields, legacy path, aging composition, defaults).

## Phase 5 — Hybrid retrieval + temporal awareness (CLOSED 2026-11-28)

- [x] **5.1 Dense leg in Sage.** `core/retrieval.py::hybrid_search()` replaces
  the keyword-overlap scorer in `_fetch_article_candidates` (real-client
  guard; stub/mock clients keep the legacy path). `match_article_embeddings`
  v2 (`supabase/migrations/16_hybrid_retrieval.sql`) joins article metadata
  (title/summary/theme/source/link/published_at/run_date) so dense hits are
  renderable evidence, not just chunk text. Hybrid results carry `_rrf_score`
  and `_select_articles` preserves their order instead of re-scoring.
  Fallback chain intact: hybrid empty/failed -> Phase 2.3 FTS -> newest-first
  window -> local client-side scoring. Kill switch:
  `hybrid_retrieval_enabled` (`get_retrieval_settings()`).
- [x] **5.2 RRF fusion.** `match_articles_fts` (pure FTS matches — no window
  fallback inside a fusion leg) + dense top-50, fused by
  `score = sum 1/(60+rank)`, deduped by article id (sparse `id` vs dense
  `article_id`). `chunk_text` eval haystack preserved from the dense leg,
  synthesised title+summary for sparse-only rows.
- [x] **5.3 Temporal awareness.** `parse_temporal_bounds()`: last/past N
  days/weeks/months, last week/month, this week/month, today/yesterday,
  "<month> <year>", "in/during <year>", "since <month>", "between <month>
  and <month>" (cross-year aware). Bounds intersect caller (UI) filters and
  constrain both legs. **HNSW gotcha handled in SQL**: the RPC over-fetches
  4x match_count unfiltered in an ANN CTE, then filters + limits (Pillar C
  mitigation (a)). Time-decay `rrf * (floor + (1-floor)*exp(-age/halflife))`
  applies ONLY to unbounded queries.
  - **Gate-driven tuning:** first attempt (floor 0.5 / halflife 30d)
    REGRESSED Recall 0.875 -> 0.833 — both lost targets (q05 Voltus/Google
    VPP, q21 Google Flash Cyber) were June/July articles whose scores the
    steep decay halved below fresher dense neighbours; on a ~6-month archive
    decay acted as a filter, not a tie-break. Retuned to **floor 0.9 /
    halflife 180d** (max ~1.11x freshness preference): both recovered, gate
    passed. Lesson: decay strength must be calibrated to archive age span,
    not ingest cadence.
- [x] **5.4 theme_first_seen.** Table (theme PK, first_seen_date, run_id,
  evidence) + archive backfill in the migration; insert-if-absent at ingest
  (`record_theme_first_seen`, upsert ignore-duplicates, skipped themes never
  claim first appearance); Sage's FIRST APPEARANCE tag compares run_date to
  the true archive date — the old window scan mislabelled every window's
  oldest run. Offline/pre-migration keeps the legacy scan.
- **Gate (PASSED 2026-11-28):** `python -m core.retrieval_eval --gate`,
  24-question curated set, same-day arms: dense **0.875** -> hybrid
  **0.875** (no regression), hybrid latency mean 1587ms / p95 **1918ms**
  (budget 3000ms). The 0.917 snapshot from 2026-11-27 predates archive
  growth — the same-day control is the valid comparison. Verdict +
  per-question scores in `app_settings.retrieval_eval_latest` (Eval Sets
  page). Residuals: q06/q16 missed by both arms (dense-index limits, not
  fusion); q19/q24 partial keyword recall on both arms.
- Tests: `tests/test_retrieval.py` (41: temporal parsing x14, RRF math,
  leg degradation, decay on/off, bounds intersection, source post-filter,
  Sage wiring incl. legacy-path guard, first-seen accessors, eval hybrid
  arm). Migration applied to the live project 2026-11-28 (user-approved;
  the MCP SQL tool is read-only, so it was run via the SQL Editor).

---

## Phase 6 — Hierarchical memory & monthly rollups (CLOSED 2026-11-28)

- [x] **6.1 monthly_syntheses + monthly rollup job (2026-11-28).**
  - **Schema:** `supabase/migrations/17_monthly_syntheses.sql` —
    `UNIQUE(year_month, theme_name)` (fixes the Future.md §4 draft's
    single-column UNIQUE bug, which would have allowed only one row per
    month), `macro_summary`, `key_milestones` JSONB, `source_run_count`,
    `generation_source`, `created_at`/`updated_at`. RLS FOR ALL + anon
    SELECT/INSERT/UPDATE (rows are upserted on refresh, like
    `app_settings`). Applied via SQL Editor (MCP SQL is read-only).
  - **Cadence** (`compute_due_syntheses`, pure/unit-tested): missing
    (month, theme) rows are due; the current month re-synthesizes every
    `monthly_refresh_days` (14, user-chosen biweekly); a completed month
    whose row was written mid-month (`updated_at` < next-month-start UTC)
    regenerates once after rollover, then never again. `updated_at` is
    stamped explicitly on every upsert — DEFAULT NOW() only fires on
    INSERT, and the staleness rules read it.
  - **Runner:** `core/monthly_synthesis.py::synthesize_due_monthly()`
    shared by the best-effort `bg_refresher` hook (placed AFTER the
    persistence if/else so month rollover is checked even on
    no-new-article runs; capped at `monthly_synthesis_max_per_run`=7) and
    `backfill_monthly_syntheses.py` (`--dry-run/--month/--force/--limit`)
    — the future GitHub Actions cron entry point. Offline/pre-migration
    skips silently; Supabase is the single source of truth (no local
    fallback — history.json keeps only 5 runs).
  - **Input:** `get_theme_briefs_for_month()` bounds on
    `trend_runs.run_date` (not run_timestamp), chunks run_ids by 50,
    retries without optional columns on schema drift. Feeds only the
    narrative sections (what_is_happening/why_it_matters/what_to_watch)
    plus ≤3 verbatim further-reading URLs per brief (LINKS lines are the
    only citable URL source); >`max_runs` (40) briefs → evenly-spaced
    chronological sample keeping first+last.
  - **LLM:** `TaskType.SYNTHESISE` (the previously-unused gateway route),
    `allow_deterministic_fallback=False` — an extractive "macro synthesis"
    would be misleading, so failures write no row and retry next run.
    Milestone JSON parsed defensively (last ```json fence → bare fence →
    bracket slice; any failure → [] while keeping the prose).
  - **Gotchas:** WinError 10035 transient socket errors under backfill
    traffic → one retry on the idempotent upsert (same pattern as
    `insert_article_embeddings`); two smoke-run "write failures" had
    actually landed server-side. The May archive predates 2 of the 7
    current themes — brief-less theme-months skip without a row and
    re-check cheaply each run (self-heals if briefs appear).
  - **Backfill (2026-11-28):** 47 rollups across 2026-05→2026-11 (May:
    5 themes × 22 briefs; Jun–Sep hit the 40-brief sampling cap). 47
    `synthesise` calls in `llm_calls`: 726.9k in / 60.4k out tokens, avg
    latency 12.2s, ~10 min wall clock, all qwen3.8-flash, 0 synthesis
    failures. Re-run → **0 writes in 1.7s** (idempotency proven).
    Spot-check: milestone dates/content faithful to source briefs; no
    fabricated URLs (May briefs have empty further_reading → milestones
    correctly carry no links).
  - **UI:** History → Memory Timeline 🗓️ Monthly Syntheses (Tier 3)
    expander — read-only, months desc, theme-filter aware, milestone
    sub-expander, "Updated … · covers N runs · engine" caption; silent
    pre-migration. Sage tier-aware consumption is 6.2 (pending).
  - Tests: `tests/test_monthly_synthesis.py` (41: due-check rules incl.
    14-day boundary/clock-skew/force, input bounding/sampling/LINKS,
    parser validation, gateway request contract, runner isolation/caps),
    `tests/test_supabase_client.py` (+11: month bounds/chunking/drift
    retry/upsert contract), `tests/test_bg_refresher.py` (+2: hook on
    no-persistence path, hook failure doesn't fail the run). Full suite:
    791 passed, 1 skipped.
- [x] **6.2 Tier-aware Sage assembly (2026-11-28, eval-gated).**
  - **Assembly** (`core/sage_agent.py::build_wiki_context`): older
    COMPLETED months with rollup rows render as Tier-3 macro blocks
    (`_format_month_block`: prose condensed to `sage_tier3_block_char_limit`
    1200 + ≤3 dated milestones with verbatim `_safe_link` URLs) instead of
    per-date condensed blocks. Current month always stays Tier-2 (rollup
    staleness); recent-2 dates keep full detail; a month containing a
    recent date is never double-represented; months without rollups keep
    condensed blocks. Selection: one coverage block per month (ascending),
    then global relevance fill capped at `sage_tier3_max_blocks_per_month`,
    within `sage_tier3_budget_share` (0.6) of the older budget — surplus
    flows back to condensed; a budget-starved selection never silently
    drops Tier-2 content. Chronological merge keys month blocks
    'YYYY-MM-00'. FIRST APPEARANCE on a month block when the theme's true
    first-seen month matches. Stats: `tier3_block_count` / `tier3_months`
    (return dict 6 → 8 keys); grounding caption gains "🗓️ N monthly
    rollups". Knobs: `get_sage_settings()` (`_SAGE_DEFAULTS`, key-filtered);
    `sage_tier3_enabled=False` restores byte-identical pre-6.2 assembly
    (regression-tested). Source filters disable Tier 3 (rollups aggregate
    across sources). Effective bounds = UI ∩ `parse_temporal_bounds(question)`,
    applied to the Tier-2 fetch too.
  - **Drill-down (user-chosen scope):** milestone-biased query — the hybrid
    article leg receives question + top milestones of the ≤3 most relevant
    coverage rollups (`sage_tier3_query_char_limit` 600), with ISO dates
    and 4-digit years stripped so milestone text cannot poison
    `parse_temporal_bounds`. FTS fallback keeps the raw question
    (websearch_to_tsquery dilution). Zero extra retrieval calls;
    per-milestone sub-queries stay with Phase 7's Sage Scout.
  - **Gate finding that changed the design:** activation must NOT gate on
    the fetched Tier-2 window's month span — a Full Archive fetch truncated
    by `limit=300` to one recent month (November) is precisely the case
    Tier 3 must extend. First gate run FAILED coverage (0.38) because of
    this; eligibility comes from the rollup TABLE, and the full-coverage +
    recent-exclusion rules already keep single-month windows unchanged.
    Regression test: `test_full_archive_truncated_window_still_activates`.
  - **Gate metric finding:** absolute context-char reduction is
    unachievable — both arms fill the same 40k budget greedily and Tier-3
    ADDS reach. Operationalized as chars PER COVERED MONTH (≥30% reduction)
    plus a ≥0.75 expected-month coverage guard (stops the judge rewarding
    high-scoring "no data" refusals). Also: the faithfulness judge truncates
    context to `EVAL_SAGE_CONTEXT_CHARS` (8000) — the harness patches it to
    60k for BOTH arms symmetrically, else the legacy arm is penalized
    asymmetrically (contexts are chronological ascending, articles last).
  - **Eval harness:** `core/sage_eval.py` (pattern: `core/retrieval_eval.py`)
    + git-tracked `eval_sets/sage_macro_faithfulness.json` (8 multi-month
    questions curated against the live rollups). Two arms (legacy via
    single-knob settings patch / tier3 live defaults), real gateway chats,
    `judge_sage_answer` against each arm's own context; chat/judge failures
    are excluded rows, never zeros; eval rows NOT written to
    `sage_evaluations` (rolling baseline stays clean). Verdict snapshot
    `app_settings.sage_eval_latest`, rendered on the Eval Sets page via new
    kind-agnostic helpers `result_score`/`summary_mean` (`core/eval_sets.py`).
    Console-safe ASCII prints + snapshot-before-print (a cp1252 `Δ` crash
    after a completed first run lost its verdict — both fixed).
  - **Gate (PASSED 2026-11-28):** `python -m core.sage_eval --gate`,
    8 questions, 32 LLM calls: faithfulness legacy **0.925** → tier3
    **0.975** (eps 0.02); chars/covered-month 33,640 → **6,848**
    (**−80%**, need ≥30%); month coverage **0.90** (need ≥0.75); 8/8
    scored both arms. Residual: m01 tier3 0.80 (one judge-flagged claim,
    within noise); October sometimes budget-dropped from coverage (6 of 7
    months at the live budget).
  - Tests: `tests/test_sage_agent.py` (+22: TestTier3Context incl. offline
    autouse hybrid patch — spec-mocks pass the isinstance guard and would
    otherwise embed over the network), `tests/test_sage_eval.py` (16),
    `tests/test_eval_sets.py` (+4). Full suite: 833 passed, 1 skipped.

---

## Phase 7 — Multi-agent synthesis (CLOSED 2026-11-28)

- [x] **7.1–7.3 Sage deep-research pipeline (2026-11-28, eval-gated).**
  - **Pipeline** (`core/sage_pipeline.py::chat_with_sage_deep`): Scout
    (`SAGE_SCOUT`, 2–3 JSON sub-queries) → hybrid retrieval per sub-query
    (`sage.retrieval` spans) → Analyst draft (`SAGE_ANALYST`) →
    Fact-Checker (`SAGE_FACTCHECK`, statement-level JSON
    `{unsupported_claims:[{claim,reason}]}`) → bounded revision (1,
    drop-on-flag). Opt-in via the 🔬 toggle on the new Sage page (default
    off); kill switch `sage_deep_research_enabled`. Return contract is the
    fast path's superset: `response`/`provenance` + `articles` (merged
    evidence), `context` (the rebuilt context the judge must see), and
    `pipeline` metadata (sub_queries, claims, stages, ids).
  - **Tracing made real (Pillar F):** new public
    `tracing.pipeline_span(name, attributes)` parent-span helper; nesting
    is automatic via OTel context (`start_as_current_span`), so one reply
    = one Langfuse trace: `sage.pipeline` → `gateway.sage_scout`,
    `sage.retrieval`×N (each with its `gateway.embedding` child),
    `gateway.sage_analyst`, `gateway.sage_factcheck`, optional revision.
    All agent requests share one `correlation_id` → `llm_calls` rows
    group per reply; `trace_id` links to Langfuse. Orchestration stays
    single-threaded (`asyncio.run` inside the ambient span) — thread
    pools would orphan spans without explicit context copies.
  - **New task types:** `sage_scout`/`sage_factcheck`/`sage_analyst` —
    routing mirrors `sage_chat` (Qwen primary, Gemini fallbacks, NO
    deterministic fallback), verbatim prompts, no schemas. The `system`
    field remains dead — prompts fold into `input`.
  - **Page reorganisation (user-requested):** Ask Sage extracted from
    `pages/5_History.py` into **`pages/11_Sage.py`** (all `sage_*` session
    keys moved verbatim; the tab's date/source params were dead code).
    Memory Wiki keeps Timeline + Compare + Tier-3 expander. Nav "Sage &
    memory" group now holds both. Pipeline-detail expander shows
    sub-queries, stage table, flagged claims, correlation/trace ids.
  - **Documentation (user-requested):** new **docs/SAGE.md** — the focused
    reference for ALL Sage & Memory Wiki work (page map, fast path,
    pipeline stages + degradation table, tracing, conversations, knobs,
    gates, extension guide). CLAUDE.md routing row added; README gained a
    "🔮 Sage" section; PAGES.md internals subsection moved to SAGE.md.
  - **Gate run 1 FAILED — and caught two real design bugs:** deep 0.863
    vs fast 0.950. (a) The pipeline REPLACED the fast path's
    eval-validated milestone-biased evidence with sub-query hits; the
    Analyst embellished narratives around the new articles (m03 0.50:
    export-control framing beyond the sources). (b) The soft "cite-or-drop"
    revision let flagged claims survive rephrased (m03 revised=true, still
    0.50). Fixes: evidence **augments** (base articles first, scout finds
    append within budget, dedupe by link); Fact-Checker treats
    exaggeration/generalization as unsupported; revision DROPS flagged
    statements entirely unless explicitly supported. Regression tests
    pin both (`test_base_evidence_survives_scout_finds`).
  - **Gate (PASSED 2026-11-28, run 2):** `python -m core.sage_eval --gate7`,
    8 macro questions: deep **0.950** vs fast 0.900 (improved; eps 0.02),
    coverage **0.90** (≥0.75), deep mean latency **44.1s** (≤60s budget),
    8/8 scored both arms. Note: the fast arm scored 0.950 in run 1 and
    0.900 in run 2 — judge noise across runs; the same-run controlled
    comparison is the valid one (Phase 5 lesson applies to judges too).
    Verdict snapshotted to `app_settings.sage_eval_latest` (arm "deep").
  - Tests: `tests/test_sage_pipeline.py` (17: happy path + shared
    correlation, per-stage degradation, bounded revision, kill switch,
    evidence augmentation/dedupe), `tests/test_gateway_sage_tasks.py` (4),
    `tests/test_gateway_tracing.py` (+4: pipeline_span nesting/no-op/
    broken-tracer), `tests/test_sage_eval.py` (+4: deep arm judges the
    rebuilt context, gate7 verdict matrix).

---

## Phase 8 — Sage improvement loop (CLOSED 2026-11-28)

- [x] **8.1–8.4 The loop closes (2026-11-28, gate8 passed).**
  - **8.1 Exemplar memory** (`core/sage_exemplars.py`): bounded few-shot
    block between persona and context in BOTH modes — 2 newest ≥0.95
    replies (Q + condensed A), judge-flagged claims (≤2/row, 2 rows),
    ≤2 reader corrections. Budget `sage_exemplar_max_chars` 2500, kill
    switch `sage_exemplars_enabled`. Design note: exemplars teach answer
    *shape*, not grounding — no per-reply context copy stored
    (`sage_evaluations` has no context column; the live context is
    already in the prompt).
  - **8.2 Grounding guard** (`core/sage_guard.py`): the auto_remediation
    structure (enable flag, app_settings write-through state, action
    audit) PLUS the two things the summariser tuner lacks — a rolling
    window (shared `rolling_sage_faithfulness`, last 20) and automatic
    reversibility (trigger <0.8 with ≥10 judgments → strict mandate +
    temp cap 0.2; recover ≥0.85 → auto-revert; hysteresis prevents
    oscillation). Host: fire-and-forget after every judge insert in
    `record_sage_faithfulness`. Page-7 🛡️ toggle + status card; off by
    default (house pattern).
  - **8.3 Human feedback**: `sage_reply_feedback` table
    (`supabase/migrations/19_sage_reply_feedback.sql`, public read/insert/
    update RLS), 👍/👎 + correction box on every reply (ratings ride the
    message dict through conversation persistence), Supabase-primary with
    local JSON fallback. Down+correction → "READER CORRECTION" negative
    exemplars. Page 8 shows counts + recent ratings.
  - **8.4 Regression gate**: `python -m core.sage_eval --gate8` — current
    macro-set mean must not regress (eps 0.02) the live rolling baseline
    (≥10 judgments or the gate refuses) NOR the previous gate8 snapshot;
    verdict → `sage_eval_latest` arm "gate8". Shipping rule documented in
    docs/SAGE.md §5.4/§9.
  - **The loop's first catch was its own instrument:** the live baseline
    sat at 0.307 while controlled gates scored 0.9+. Cause: the chat-time
    judge truncated context to `EVAL_SAGE_CONTEXT_CHARS`=8000 — contexts
    are ~35k chars chronological-ascending with evidence LAST, so the
    judge never saw what recent citations referenced (the same artifact
    the 6.2 harness patches around). Raised to 60000; live judging now
    matches the harness. Old rows wash out of the rolling window as fair
    judgments accumulate. Lesson: before closing a loop, audit the
    signal it feeds on.
  - **Gate (PASSED 2026-11-28):** gate8 current mean **0.925** (8/8) vs
    live baseline 0.307 (n=14, recovering) — PASS; no previous gate8.
  - Tests: `tests/test_sage_guard.py` (11: rolling window/mode filter,
    enablement, trigger/min-n/hysteresis/revert, audit write-through,
    history cap, never-raises), `tests/test_sage_exemplars.py` (9),
    `tests/test_sage_eval.py` (+4 gate8 matrix), `test_sage_agent.py` (+3
    mandate/temp-cap/exemplar injection/kill switch), `test_evaluator.py`
    (+2 guard hook), `test_supabase_client.py` (+4 feedback CRUD).

---

## Phase 9 — Conversation memory & interaction quality *(CLOSED 2026-12-03)*

Opened from a full assessment of the conversation module. Findings and the
remaining sub-steps (9.3 scope fidelity, 9.4 retry, 9.5 thread reliability,
9.6 polish) live in [Future.md](../Future.md).

- [x] **9.1 Bounded conversation memory (2026-12-02).**
  - `core/sage_agent.py::fold_conversation(messages, settings)` — shared by
    `chat_with_sage` and the pipeline's `_conversation_block`. Under
    `sage_history_char_budget` (16k content chars) the fold is the legacy
    verbatim join, byte-identical. Over budget: last
    `sage_history_verbatim_msgs` (6) verbatim; older turns → extractive
    digest (`_condense_text`, user 160 / assistant 240 chars) under
    "EARLIER CONVERSATION (condensed memory — NOT evidence)" markers,
    bounded by `budget − recent_chars`, oldest entries dropped first.
    Deterministic by design — no extra LLM call, no new failure mode; an
    LLM rolling summary is a later refinement only if evals show the digest
    loses continuity.
  - Persona rule added: prior replies are conversation memory, NOT
    evidence — re-ground every claim in the current context. This also
    removes the judge false-positive path where recycled stale citations
    (contexts long gone from the prompt) were scored unsupported.
  - Notice handling: `is_notice_response()` detects engine-failure strings;
    the UI marks them `kind: "notice"` on the message dict, the fold
    excludes them, and rating/evidence widgets skip them. (Retry button
    remains in 9.4.)
  - Kill switch `sage_history_budget_enabled` (False = legacy unbounded
    verbatim). Storage is untouched — full history stays persisted and
    exportable; the bound applies at prompt time only.
- [x] **9.2 Follow-up query condensation (2026-12-02).**
  - `TaskType.SAGE_CONDENSE` + scout-shaped routing (Qwen primary, Gemini
    safety net, verbatim, no deterministic fallback); registered in all
    three model task lists.
  - `condense_question(messages)`: triggers only when a completed prior
    exchange exists AND the latest user message is <
    `sage_condense_trigger_chars` (100) AND carries fragment phrases
    ("what about", "and in", …), leading conjunctions, or anaphoric
    pronouns. One call (temp 0.1, 150 tokens) with the last 4 turns
    condensed to 300 chars each; output validated (non-empty, ≤300 chars,
    first line, quotes stripped). Any failure → the original question.
  - Wiring: the UI passes the rewrite to `build_wiki_context(question=…)`
    and `chat_with_sage_deep(question=…)` (new override consumed by the
    Scout). The conversation fold and the faithfulness judge keep the
    ORIGINAL message. "🔎 Interpreted as" caption when rewritten.
  - Kill switch `sage_condense_enabled`.
- [x] **9.3 Scope fidelity (2026-12-02).**
  - **Discovery:** the native `sage_conversations` table was never created
    in the cloud project — threads have been living in the `sync_metadata`
    fallback (`sage_conversations_store`) all along. Both migration files
    were shipped (`supabase/migrations/20_sage_conversations.sql` original +
    `supabase/migrations/21_sage_conversation_scope.sql` additive nullable
    `date_from`/`date_to`/`source_filter`) and **applied 2026-12-02**; the
    2 existing threads were backfilled into the native table
    (`scratch/backfill_sage_conversations.py`, idempotent, via the app's
    PostgREST client — MCP execute_sql is read-only). The scope fields
    ride in the shared save payload, so pre-migration installs still
    persist them via the sync_metadata fallback. Vestigial-store caveat:
    the old sync_metadata copy remains; deleting every native row would
    resurrect it via the list fallback.
  - Persistence: `save_conversation` / `save_sage_conversation` accept
    `date_from`/`date_to` (resolved bounds, date_to exclusive) +
    `source_filter`; local mirror stores them; all three UI save call
    sites pass them (bar/rating sites read the resolved scope stashed in
    `sage_resolved_*` session keys — the bar renders before scope
    resolution).
  - Restore: widget keys set directly (`sage_theme_select_input`,
    `sage_period_select_input`, `sage_custom_start/end`) — plain session
    keys lose to widget state on the rerun (latent pre-9.3 restore bug).
    Stale "🍂 Current Month (…)" labels re-anchored by prefix; source
    restored via a `sage_pending_source` handoff applied inside the scope
    expander once the live source list is known.
  - Stamping + annotation: every user/assistant message carries `scope`
    (theme/period/bounds/source). Different-scope replies get a caption;
    `fold_conversation` tags turns whose scope differs from the latest
    message's `[scope then: theme · period · source]` — inert for
    unstamped threads and the eval sets (byte-identical fold).
  - Gate8: first post-9.3 run 0.912 vs the 1.000 snapshot tripped the
    prev-leg; verified the eval-path prompt is byte-identical (no scope
    stamps in eval messages; eval rows never enter the exemplar corpus)
    → run variance, re-gated **PASSED 0.925**. Observed same-prompt
    variance band across four runs: 0.887–1.000 — gate8's eps 0.02 is
    tight against it; on a prev-leg failure, check prompt byte-identity
    or run a same-day control before touching code.
  - Tests: `test_sage_conversations.py` (+3 scope roundtrip/pass-through/
    legacy-None), `test_sage_agent.py` (+4 fold scope annotation).
- [x] **9.4 Retry (2026-12-03).** ↻ Retry button on a trailing notice
  message: pops the notice, reuses the last user question (no duplicate
  turn), regenerates in place. Notice marking/exclusion landed with 9.1.
- [x] **9.5 Thread reliability & visible progress (2026-12-03).**
  - Thread auto-created + user turn persisted BEFORE generation — judge
    and feedback rows carry a real `conversation_id` from the first reply;
    a refresh mid-generation no longer loses the turn.
  - Per-message UUIDs (`id`) key rating/correction widgets — index keys
    collided across thread switches. Feedback linkage stays question-text
    based (a `message_id` column would need a schema add — deferred).
  - Deep mode: `chat_with_sage_deep(progress=callable)` reports stage
    boundaries (Scout / Retrieval i/N / Analyst / Fact-Check / Revision);
    the UI renders them in `st.status` (fast mode keeps the spinner).
    Callback errors swallowed — progress never breaks a reply.
  - Persistence fix found by live smoke: the "Interpreted as" caption and
    the deep pipeline breakdown only rendered during the generation run
    and vanished on `st.rerun()`. Both now ride on the assistant message
    (`interpreted_question`, `pipeline`) and render in the history loop.
- [x] **9.6 Polish (2026-12-03).** Clickable starter buttons; ✏️ rename
  popover; 🔍 title-search popover filtering the thread selector; export
  enriched (resolved window/source header + per-reply mode/scope/notice
  footnotes). Plus:
  - **Suggested drill-downs**: `TaskType.SAGE_FOLLOWUPS` (same routing
    shape) + `suggest_followups(question, answer, articles)` — one cheap
    call (temp 0.3, 200 tokens) over the question, condensed answer, and
    top-5 evidence titles → 2 validated chips (≤100 chars, deduped) under
    the LATEST reply only; persisted on the message; click feeds the
    starter/pending-question path. Degrades to `[]` on any failure; kill
    switch `sage_followups_enabled`. Not part of the answer prompt — no
    gate8 implication.
  - **Tier-2/3 citation popovers (Pillar D complete)**:
    `parse_reply_citations()` extracts `[Theme · Run YYYY-MM-DD]` and
    `[Theme · Month YYYY-MM]` cites (Markdown-link forms included,
    deduped, capped 12). A per-reply "📚 Inspect run/rollup citations"
    button toggles a session flag; only then are the cited blocks fetched
    (one `get_summaries_across_runs` per distinct date + one rollup fetch)
    — collapsed history never hits the database. Works retroactively on
    old replies (parsed from content, nothing extra stored).
  - **Live-smoke findings (Playwright, real app + archive):** (a) widget
    keys cannot be set after instantiation — the starter's scope widening
    must hand off via a pending key applied pre-widget on the next run
    (`sage_pending_period`), same pattern as the restored-source handoff;
    (b) historical starters under the default Last-30-Days window
    intersect to nothing — starters now widen to Full Archive; (c) the
    collapsed selectbox label can lag a rerun (Streamlit cosmetic quirk —
    dropdown options are correct). Verified end-to-end: starter → scoped
    retrieval → auto-save to the native table → thread restore (scope +
    messages) → follow-up condensation ("What about robotics?" → September
    robotics; "And in October?" → October robotics) → persisted captions →
    deep pipeline with 30 merged evidence articles.
  - Tests: `test_sage_pipeline.py` (+2 progress callback),
    `test_sage_conversations.py` (+2 enriched export), `test_sage_agent.py`
    (+10 followups/citation parsing), `test_gateway_sage_tasks.py`
    (SAGE_FOLLOWUPS in the agent-task matrix).
- **Gate (PASSED 2026-12-02):** gate8 current **1.000** (8/8) vs live
  baseline 0.381 (n=16) and same-day pre-change control **0.975**.
  Methodology note: the first post-change run scored 0.887 and tripped the
  stale-snapshot leg (previous gate8 0.925 from 2026-11-28). A same-day
  control (stash changes → gate8 → restore → gate8, the Phase 5 lesson)
  isolated the drop as run variance — the controlled comparison passed.
  When a gate fails against an old snapshot, run the same-day control
  before touching the code.
- Tests: `test_sage_agent.py` (+20: fold verbatim/condense/digest-bound/
  notice-exclusion/kill-switch, notice detection, condense trigger matrix /
  degradation / kill switch), `test_sage_pipeline.py` (+2: shared fold in
  the Analyst prompt, question override reaches Scout not conversation),
  `test_gateway_sage_tasks.py` (SAGE_CONDENSE added to the agent-task
  matrix). 128 targeted tests pass.

---

## Phase 10.1 — Full-text article acquisition *(CLOSED 2026-12-04)*

- **Landed** (commit 562c2fe): `core/content_extractor.py`
  (trafilatura primary → readability fallback; cached robots.txt checks,
  per-host throttle, capped download; statuses `pending / full /
  summary_only / failed / skipped` with `content_attempts` cap);
  `supabase/migrations/22_article_content.sql` (`articles.content_*` columns,
  `get_articles_for_content_backfill` RPC, `v_content_status_counts`);
  `backfill_content.py` (resumable CLI — the database is the cursor);
  `eval_content_extraction.py` (spike, writes nothing); best-effort
  `bg_refresher` step 4.6; 15 targeted tests in `test_content_extractor.py`.
- **Spike gate (2026-12-03):** 200 recent articles × 31 sources — 198 full
  (99.0%), median 5,494 chars, p95 1,011 ms, 0 skipped, 0 robots violations.
- **Backfill drain (2026-12-04):** 7,400 articles attempted in ~16.3 h
  (~7.9 s/article, politeness-dominated). Mid-run one DB write was lost to a
  transient `WinError 10054`; the next run self-repaired it (resumability by
  DB checkpoint, no recovery code). Ended cleanly at pending 0.
- **520 retry:** scoped one-off retry of the 305 `http_520` rows (attempts
  1→2, 403/404/429 budget untouched) recovered 84 (27.5%) in 326 s. Verdict:
  MarkTechPost 520s are persistent origin behaviour at crawl volume, not
  transient. Rows stay `failed` under the cap.
- **Final coverage:** full 6,974 (94.2%) · summary_only 112 (1.5%) · failed
  314 (4.2%) — http_520 × 221, http_403 × 56, http_404 × 20, http_429 × 11,
  request_error × 6. Consumers read `COALESCE(content_text, summary)`.
- **Feeds 10.2:** no sentence splitter ships with trafilatura 2.x → chunker
  carries its own; Cloudflare embedding route caps at 512 tokens/text →
  chunks store full text but embed `context_prefix + head` (~1,500 chars).

---

## Phase 10.2 — Passage chunks *(CLOSED 2026-12-10)*

- **Landed** (commits c5a6f72, b127a7f, a5b5055): `core/chunker.py`
  (dependency-free regex sentence splitter; 400–800-token chunks, 12%
  overlap carried at sentence boundaries, ≤20 chunks/article, context-prefix
  v1 = title · source · date · theme · nearest detected heading; exact
  `start_char`/`end_char` so 10.3 can highlight the supporting span);
  `supabase/migrations/23_article_chunks.sql` (`article_chunks` with
  `embedding halfvec(768)`, `UNIQUE(article_id, chunk_index)`, resumable
  `get_articles_for_chunk_backfill` — with server-side `p_skip_sources`
  tiering — and `get_unembedded_chunks` RPCs, `v_chunk_backlog`);
  `backfill_chunks.py` CLI (`--embed-only`, `--reembed`,
  `--include-all-sources`); `embed_unembedded_chunks` /
  `backfill_chunk_embeddings` / `reembed_chunks` in `core/embedding.py`;
  six `SupabaseManager` chunk methods; best-effort ingest hook 4.7;
  34 tests in `test_chunker.py`.
- **Chunk phase:** 4,780 articles → 25,752 chunks (5.39/article; the
  newest-300 smoke had shown 4.11 — older posts are longer). Final state
  2026-12-10: **26,465 chunks over 4,909 articles, avg 712 tokens, 0 empty,
  embedding backlog 0, 100% `@cf/baai/bge-base-en-v1.5`** (model
  uniformity checked by count; null-model rows 0).
- **Storage gate (≤300MB @ 12 months) — three decisions, user-approved:**
  1. **Source tiering** — `CHUNK_SKIP_SOURCES` (The Verge AI, Wired AI,
     TechCrunch AI, MIT Technology Review AI, The New Stack; applied
     server-side in the backlog RPC) removes ~31% of `full` articles
     (~35% of recent ingest) from the chunk pool.
  2. **Derived, not stored, embed text** — no `embed_text` column; the
     embedded string is recomputed by `compose_chunk_embed_text(prefix,
     text, cap)` at embed/re-embed time (≈1.5KB/row saved).
  3. **HNSW deferred** — measured 77MB total at 25,837 rows pre-full-embed
     (heap 44 / TOAST 19 / indexes 14MB, the last ≈ the partial HNSW over
     5.2k embedded rows ≈2KB/row). Full HNSW projected ≈420MB/12mo → over
     the gate. Retrieval therefore uses exact-ranked scans (perfect recall,
     ~10–20ms at <50k rows vs the p95 ≤3s budget); re-enable trigger:
     rows >~150k or retrieval p95 >300ms, prefer binary quantize + halfvec
     rerank over a full-precision index. Projection without the index:
     ≈270MB at 12 months ✓. Fully-embedded table estimated ≈100MB.
- **Cloudflare free-tier quota (empirical):** ≈2.5–2.9M input tokens/day
  (`llm_calls`, task_type='embedding') ≈ 5–6k chunks/day. The one-time
  backlog drained over 6 days via a 2-hourly resumable top-up (Windows
  scheduled task `AIPulse-EmbedTopup`, since retired); every run stops
  cleanly at 429 with no cross-model fallback. Steady-state ingest embeds
  ~60–100k tokens/day ≈ 3% of the cap.
- **Gate-caught bug (fixed same day):** 19 of 26,149 chunks exceeded the
  800-token cap (worst 1,147). Cause: on chunk close, the overlap
  carry-over takes the previous chunk's final segment — which can be an
  entire ~2.4k-char hard-split piece — and the next segment was appended
  after the flush unchecked. Fix: post-flush carry-over trim + an
  unconditional group-level enforcement pass (word-boundary cuts preserve
  slice exactness); regression + property tests added; the 9 affected
  articles were re-chunked (117 rows) and re-embedded automatically.
- **Left for 10.3:** passage retrieval RPC over the unindexed halfvec
  column (exact scan), RRF dedupe to article-with-best-passage, citation
  spans in Sage/UI, context-budget check (≤10% growth).

---

## Phase 10.3 — Passage retrieval & citations *(closed 2026-12-11)*

**What shipped (strictly additive, §14 contract).** Ranking stays
byte-identical to Phase 5 hybrid retrieval. After RRF fusion,
`_attach_passages` (core/retrieval.py) calls the NEW scoped RPC
`best_chunks_for_articles(query_embedding, article_ids)` —
`DISTINCT ON (article_id)` over the `article_id` index, milliseconds —
and attaches each returned article's best passage (`chunk_id`,
`passage_text`, `start_char`, `end_char`, `chunk_index`). Fusion itself
is passage-agnostic. `build_wiki_context`/`_normalise_article` carry the
passage keys; `_render_article_section` renders a bounded VERBATIM
excerpt (`ARTICLE_PASSAGE_SNIPPET_CHARS = 700`) with a render-time
duplicate guard (same excerpt text OR same link → skip; skipped rows
consume no budget; teaser-only briefs keep legacy behaviour). Persona
passage rule: ground specific claims in the passage text, quote
directly, never attribute wording the passage doesn't contain. The 📄
evidence popover quotes the exact span (pages/11_Sage.py). Kill switch:
`passage_retrieval_enabled` (default True). The global
`match_article_chunks` scan RPC is retained **for the 10.4 eval only**,
not runtime. Migration: `supabase/migrations/24_passage_retrieval.sql`
(applied in the SQL editor 2026-12-10; 255ms, one row per article).

**The gate-caught redesign.** The first landing (2026-12-06) REPLACED
the article-level dense leg with the global passage scan and collapsed
to best passages before RRF. The Phase 5 retrieval gate caught it:
Recall@10 **0.917 → 0.542** (passage matching surfaces primary sources
over the curated news-coverage targets — e.g. q02 "Introducing Falcon
ASR" outranks the MarkTechPost WER-numbered coverage) and p95
**5.5s > 3s** (cold 26k-row global scans). The budget harness found the
same verbatim passage rendered up to ×5 (re-ingested article copies are
separate rows sharing a link; per-article-id collapse doesn't catch
them). Redesigned to the additive attachment above; re-gated clean.

**Gate verdicts (shipping code).**
- Retrieval (Phase 5 gate, 24 questions): Recall@10 **0.917 = 0.917**
  control (Δ0.00 on every question); p95 **1989.5ms ≤ 3000ms**. PASSED.
- gate8: **0.975 (8/8)** vs same-day pre-change control 0.950 (Phase 9
  stash→gate→restore→gate methodology; run history
  0.900/0.950/0.900/0.950/0.975 confirms pointwise-judge variance) and
  live rolling baseline 0.600 (n=20). After the persona relevance fix:
  **1.000 (8/8)** vs baseline 0.625. PASSED.
- Context budget: mean **+1.11%**, max **+6.60%** (≤10%). PASSED.
- Duplicate passages in context: **0**. Offset integrity: exact on every
  check (5/5, 13/13, 7/7, 11/11, 9/9 across runs). §15.3 five-macro
  smoke recorded (passage briefs present in all five contexts).

**Citation-support gate — the two fix loops.** Harness:
`eval_citation_support.py` (18 questions = 8 macro + 10 entity; claim
extraction with governing-citation rule → citation resolution chain →
claim-vs-cited-evidence judging via the EVALUATE route; conservative
definition: uncited/unresolved = unsupported; cited-only rate reported
alongside; stratified 50-claim human audit sheet, seed 103; reply +
evidence payloads saved per question; offsets verified programmatically).
- Runs 1–2 (2026-12-10): harness fidelity fixes — resolver missed
  `[Theme · Source · Date]` headers, extractor counted refusal
  meta-statements, JSON truncation, bare `[Source]` secondary
  attributions and `[Theme · Run YYYY-MM]` shorthand unresolved.
- Run 3: **94.4% all / 98.8% cited-only** pre-verdict. **Human check
  FAILED 44/50 = 88.0%**: one override (C36, m05) — a tier3-backed
  model-release fact whose compute-relevance clause ("promises
  significant throughput gains") was dropped in condensing. Standard
  tightened: *supported requires question-relevant support*; persona
  rule added (keep the source's question-link clause; drop facts with
  no connection to the question's axis).
- Run 4: 89.8% pre-verdict — diagnosis showed **7 of 10 failures were
  harness/judge artifacts**: compound cites `[A; B]` mis-resolved;
  legitimate milestone/dated-source cites (`[Elastic Blog ·
  2026-10-03]`, `[Latent.Space · 2026-10-15]`) unresolved because the
  resolver only checked article briefs, not rollup milestone lines or
  Tier-2 run blocks that name the source; the relevance rule
  over-penalised explicitly-framed scope evidence in persona-mandated
  partial answers (q12 "Amazon (not Meta)…"). Fixed: compound
  splitting, `_resolve_milestone` (tier3 milestone lines + tier2
  named-source run blocks), judge sees the ANSWER and the claim
  as-stated. Also corrected an earlier misdiagnosis: q07's "Opus 4.8
  routing" was **never a fabrication** — the July Governance rollup
  states it verbatim; runs 3–4 stated it uncited (compliance defect).
- Run 5: **95.3% all / 98.8% cited-only** pre-verdict (85 claims;
  passage 15/15, tier2 17/17, tier3 32/32). **Human check PASSED
  48/50 = 96.0%** under the **per-fact-within-the-reply** standard
  (user decision): a Direct Answer sentence whose fact is cited
  elsewhere in the same reply is supported — C05/C10 (q16 "Lao"/"93%",
  quoted verbatim in the cited Evidence passage) overridden to
  supported; C15 (q07) to partial ("before lifting export controls"
  sequencing implied, not stated); C36 (m04 $2.5T figure cited to the
  wrong-dated MIT Tech Review article) partial confirmed.
- Genuine defects retained for 10.4: q07 sequencing partial; m04
  wrong-date misattribution. q02/q10/q18 refusals are the pre-existing
  Phase 6.2 milestone-biased query drift (entity questions reach raw
  hybrid top-15 but not the assembled context) — a 10.4 retrieval
  finding, not a 10.3 regression.

**10.4 hand-off:** passage-labelled eval (the global scan RPC is ready);
automate per-fact citation resolution in the harness; claim-level
relevance metric; milestone-biased query drift on entity questions.

**Files:** core/retrieval.py, core/sage_agent.py, core/supabase_client.py,
config/settings.py, pages/11_Sage.py, eval_citation_support.py (new),
supabase/migrations/24_passage_retrieval.sql (new),
eval_sets/citation_support_10_3_audit.md (new, human-checked),
tests/test_retrieval.py, tests/test_sage_agent.py,
tests/test_sage_pipeline.py; docs ARCHITECTURE/SAGE/SUPABASE/
CONFIGURATION/ROADMAP_V2 updated.

---

## Phase 10.4 — Retrieval evaluation upgrade *(closed 2026-12-11)*

**What shipped.** An 88-question retrieval eval with gold **article AND
passage** labels (`eval_sets/retrieval_passage_10_4.json`), stratified
entity 37 / conceptual 11 / temporal 17 / multi-hop 10 / unanswerable 13,
curated against the live archive. Gold is copy-aware: re-ingested article
copies share a link (one family), equivalent passages share text (one
family); recall counts a family found when ANY member is retrieved, and
nDCG/MRR relevance is family-deduplicated (the first retrieved member
scores 1, later copies 0 — retrieving three copies is one relevant result).
64 questions are passage-scorable; tiered-skip sources and summary-only
articles carry article-level gold only. The 13 unanswerables were verified
absent (title + 50-chunk scans) and are excluded from the averages, reported
separately with a `top10_focal_hits` diagnostic. Runner
`core/retrieval_eval_10_4.py`: Recall@10 / nDCG@10 / MRR at both levels;
arms `hybrid` (the runtime path; passage recall is STRICT — the attached
best passage must be gold) and `passage-scan` (the global
`match_article_chunks` instrument kept out of runtime by the 10.3 additive
contract). Snapshot `retrieval_eval_10_4_latest` (both arms, per-stratum,
gate verdict; top-level hybrid-arm fields render on the Eval Sets page).

**Baseline (reproducible to three decimals across two runs).** Hybrid
article Recall@10 0.662 / nDCG 0.567 / MRR 0.616; attached-passage Recall
0.370. Passage-scan passage Recall **0.657** / nDCG **0.547** / MRR 0.588;
scan article Recall 0.565 full-set, **0.662 on the passage-scorable subset**
(the scan can never retrieve chunkless articles — structural zeros).

**Gate recalibration (contract-allowed: "initial targets; recalibrate
after baseline").** The initial passage Recall ≥0.85 / nDCG ≥0.65 were not
met. `run_gate` now records the baseline on first run and thereafter applies
REGRESSION GUARDS (scan passage Recall + nDCG, hybrid article Recall, each
within eps 0.02 of the recorded baseline — the Phase 5 philosophy: defend
the measurement, detect drift). The initial targets remain aspirational
improvement goals. Structural reasons documented: (1) the temporal stratum
asks for EARLIEST mentions while ranking favours recency (hybrid temporal
article Recall 0.471); (2) the scan can't retrieve chunkless articles;
(3) the hybrid attaches ONE best-match passage per article, often not the
answer passage (0.370 vs scan 0.657); (4) the inert sparse leg (below).

**Headline finding — the FTS sparse leg is inert for natural-language
questions.** `match_articles` (supabase/migrations/12_fts_articles.sql) uses
`websearch_to_tsquery('english', query)`, which ANDs every content word. A
full question ("What indexing technique reduces container cold start times
on Deep Learning AMIs and containers?") requires the article to contain
`techniqu` AND `reduc` AND `time` AND `ami`… — the SOCI article has none of
"technique"/"AMI", so it matches ZERO rows. Short keyword queries work;
full questions don't. **71 of 75 eval questions ran dense-only** (the
runner's leg-health guard flags all-dense provenance). The Phase 5 gate's
Δ0.00 on all 24 questions was hybrid≡dense, not a coincidence — the
"hybrid" has been effectively dense-only at runtime since Phase 5. This is
a retrieval-quality fix (a ranking change with its own gate loop), out of
10.4's measurement scope: **the #1 retrieval priority for Phase 11** is to
rework the FTS query construction (OR/websearch operators, stopword /
question-word stripping, or keyword extraction) and re-gate. The 10.4
measurement did exactly its job — it detected this.

**Milestone-drift fix (the 10.3 hand-off).** The Phase 6.2 milestone-biased
query (question + top rollup milestones) dilutes entity questions so badly
the answer article drops out of the top-15 entirely: measured on q02/q10/q18,
raw rank 1 vs biased >15. `_fetch_article_candidates` now runs BOTH the
biased and raw queries when the bias is active and merges via `_merge_ranked`
(each article keeps its best rank across the two lists; ties favour the
biased list so macro drill-down is preserved; the kept entry's attached
passage matches the query that surfaced it). Cost: +1 hybrid call when the
bias is active. Verified end-to-end: q02/q10/q18 now answer (citation run 6
q02 went refusal → 3/3 supported); gate8 **1.000 (8/8)**; budget recheck
mean **−0.61%** / max **+5.30%**, zero duplicate passages/chunks/links;
Phase 5 gate recheck **0.917 = 0.917** (an earlier standalone 0.875 was a
transient WinError 10035 socket failure under load, not drift).

**Citation-harness upgrades.** Per-fact inheritance automated
(`apply_per_fact`): an uncited claim whose distinctive fact tokens appear in
a cited claim's text, resolved evidence, or citation label/URL inherits that
citation (number word-forms 40%↔forty percent; stopword filter for
sentence-initial capitals; donor evidence capped ≤6000 chars). Claim-level
`relevant` flag from the judge → `relevance_rate` reported alongside support.
Fixed a **whole-context evidence fallback**: `[Theme · Run date]` cites with
no matching block fell back to the entire 36k context, which let the judge
pass loose cites and caused a false per-fact inheritance (q10's Manchester
claim inherited an AXA cite whose "evidence" was the whole context). Now
falls back to the theme+date article brief (`run_format_fallback` flag) or
unresolved — never whole context. Verified on real run-6 data: the AXA cite
resolves to the actual 479-char brief; the false inheritance is gone.
Paraphrase cases beyond token matching remain for the human check.

**Infra robustness (eval runner).** Scan RPC timeouts retried once then
EXCLUDED (never scored as zeros — project rule). Hybrid leg-health guard:
detect empty/all-dense provenance, retry once, flag `leg_degraded`
(unanswerables exempt — empty retrieval is expected). The first baseline
run coincided with concurrent diagnostics under Windows socket load
(WinError 10035); a clean re-run reproduced the numbers exactly, confirming
the baseline is sound. Contaminated-run snapshot preserved at
scratch/eval104_baseline_contaminated.json.

**Citation gate re-run (run 6, post drift-fix): PASS 47/50 = 94.0%**
human-checked. Pre-verdict 90.2% all / 93.5% cited-only; claim-level
relevance 100%; offsets 9/9 exact. Human check: 4 overrides → supported
(per-fact: q18 ×2 40%/36% and q07 ×2 guardrails/jailbreak-impossible, all
quoted verbatim in the cited Evidence — cases the conservative matcher
missed on word-forms/paraphrase); 3 confirmed against (q10 ×2 + q03
misattributions — Sage cited the wrong NVIDIA article for Manchester/Topping
facts, and a 'Sufficient Context Agent' not in the cited brief). Genuine
defects retained for Phase 11.

**Curation artifacts fixed along the way:** SOCI/ASPIRE substring noise
(word-boundary regex — "SOCI" matched "associ…", "ASPIRE" matched the verb);
temporal gold truncation (earliest-mention gold must include all distinct
articles, not just the first); q17 non-breaking-hyphen keywords; m10's
Elastic Forrester article located by hand (the 362% ROI figure lives only in
the tier-2/3 summaries, not the article body).

**Files:** core/retrieval_eval_10_4.py (new),
eval_sets/retrieval_passage_10_4.json (new), core/sage_agent.py
(`_merge_ranked` + dual-query fetch), eval_citation_support.py (per-fact
automation, relevance metric, resolver fallback fix),
tests/test_retrieval_eval_10_4.py (new, 34), tests/test_eval_citation_support.py
(new, 18), tests/test_sage_agent.py (drift-merge tests); docs
ROADMAP_V2/SAGE/ARCHITECTURE/SUPABASE updated; product roadmap Phase 10
shipped / Now → Phase 11.

---

## Phase 11.1 — Paired A/B harness *(closed 2026-12-14)*

**Objective:** make every gate able to separate a real change from run
variance, and stop treating a pointwise absolute score as an oracle.

**What shipped**

- `core/eval_ab.py` (new): config A vs B on the same question set, R
  replicates each, paired per question. Replicates are averaged within
  `(question, arm)`; the mean paired difference gets a percentile
  bootstrap 95% CI over **questions** (2000 resamples, deterministic
  seed); win/tie/loss rates and a per-question table are reported.
  Failures are excluded rows, never zeros. Arm order alternates by
  replicate (cheap insurance against cache/rate-limit order effects).
- Presets: `fts` (runtime `hybrid_search`, scored by the 10.4 eval's
  article/passage metrics; deterministic, one seed) and `sage`
  (`tier3`/`legacy`/`deep` with `get_sage_settings` overrides; three seeds
  — the gateway exposes no seed parameter, so repeats measure sampling
  noise). Both snapshot to `app_settings.eval_ab_latest` with the arm
  settings and sparse-leg diagnostics.
- `core/sage_eval.py`: extracted `run_sage_question()` (answer + judge one
  question) from `run_sage_eval()` so the harness can drive Sage arms
  without duplicating assembly or judge semantics; added
  `settings_overrides` plumbing.
- FTS query construction (`core/retrieval.py`, `config/settings.py`):
  `retrieval_fts_query_mode` = `and` (legacy) / `or` (OR-of-lexemes built
  client-side; `websearch_to_tsquery` understands the `or` operator) /
  `cascade` (AND first, OR fallback when the strict query returns fewer
  than `retrieval_fts_cascade_min` rows). `retrieval_fts_min_coverage`
  filters OR rows by distinct-term overlap in title+summary and
  **stable-sorts by coverage** as a cheap IDF surrogate (ts_rank rewards
  frequency, so a row matching only `model`/`company` can outrank one
  matching several distinctive terms).

**Instrument gate — PASSED**

- Baseline for the simulation: recorded 10.4 hybrid-arm per-question
  article recall (75 answerable questions, mean 0.662).
- A/A false positives: **7/200 = 3.5%** (< 10%). A/A uses 200 trials, not
  20: with a true 5% rate, Binomial(20, 0.05) lands at >=2 positives 26%
  of the time, so a 20-trial rate cannot test a 10% bound.
- Injected 5% relative degradation: detected **20/20 = 100%** (>= 80%),
  direction-correct (significant regression).

**Applied — FTS sparse-leg A/B (10.4 set, 88 questions)**

- Probe before the change: the AND query returned **0 rows for 84/88**
  questions (mean 0.1); the OR query returned 50 candidates for **88/88**.
  This is the cleanest confirmation of the 10.4 "inert leg" finding.
- Candidate `cascade` + `min_coverage=2` vs legacy `and`:

  | Metric | A (`and`) | B (`cascade`) | Delta | 95% CI | Verdict |
  |---|---|---|---|---|---|
  | article Recall@10 | 0.662 | 0.698 | +0.036 | -0.030..+0.105 | no detectable difference |
  | article nDCG@10 | 0.566 | 0.598 | +0.032 | -0.017..+0.081 | no detectable difference |
  | attached-passage Recall@10 | 0.370 | 0.378 | +0.008 | -0.055..+0.078 | no detectable difference |

  Diagnostics: hybrid provenance **4/88 -> 88/88** questions; mean sparse
  hits per top-10 **0.45 -> 10.0**. Coverage 3 and sparse-candidate 15
  were slightly worse than coverage 2 / 50 candidates.
- **Decision: default stays `and`.** The point estimates are positive on
  all three metrics and no metric shows a significant regression, but
  Phase 11's premise is that a null paired result is not evidence of
  improvement. Flipping a default on it would repeat the pre-11 habit the
  harness exists to stop. The candidate is live behind
  `retrieval_fts_query_mode` for the evaluation-gate-9 shipping rule; next
  candidates are content-text FTS, an IDF-aware sparse ranker, and RRF
  re-tuning.

**Files:** core/eval_ab.py (new), core/sage_eval.py (`run_sage_question`
+ overrides), core/retrieval.py (FTS modes, coverage filter/sort),
config/settings.py (three settings), tests/test_eval_ab.py (new, 16),
tests/test_retrieval.py (+11), tests/test_sage_eval.py (+1); docs
EVALUATION/ROADMAP_V2/SAGE/ARCHITECTURE/CONFIGURATION updated; product
roadmap Phase 11 11.1 shipped, Now → 11.2.

---

## Phase 11.2 — Human calibration *(closed 2026-12-17)*

**Objective:** prove the judge is a valid proxy for a human reader, and
detect judge drift when the model or prompt changes.

**What shipped**

- `core/sage_calibration.py` (new): deterministic 60-answer sample
  (8 macro fast + 8 macro deep + 34 answerable retrieval: entity 15 /
  conceptual 5 / temporal 8 / multi-hop 6; evenly spaced within each
  stratum; plus 10 verified-absent questions), a
  4-dimension 1-5 rubric (support / specificity / citation_validity /
  usefulness), and a pinned judge (`gemini-3.5-flash-lite`, prompt
  `11.2-v6` after the first-pass review below, temperature 0.1, no
  cross-model fallback).
- The LLM judge scores support/specificity/usefulness. **Citation
  validity is deterministic** (`11.2-cite-v2`): labels are extracted and
  matched against the full context, then scored by presence/reachability.
  This followed a real finding: the pinned small model claimed "no
  citations" on answers with dozens of `[Theme · Date]` labels, while
  Qwen 3.8 Flash read them correctly. Label validity is a string check;
  claim-level support is 11.3.
- The judge sees the **full context the answer saw** (up to 40k chars).
  The reader gets a 12k tail excerpt plus the same `citation_check` list.
  The first attempt at a 12k-only shared excerpt was discarded: it made
  the judge mark citations to entries outside the excerpt as fabricated.
- `eval_sets/human_calibration.json` (git-tracked): answers, full
  evidence, excerpt, citation checklist, judge scores, and null human
  scores. Checkpointed after every answer; `--fill-failures` regenerates
  only failed/empty rows; `--rejudge` skips rows on the current prompt
  version and preserves a prior score when a call fails.
- Human workflow: `--score S P C U --id ...`, `--next` to print the next
  unscored answer, or `--export-csv` / `--import-csv` for spreadsheet
  scoring. No judge scores are shown in the CSV or the print sheet
  (blind rating).
- Agreement: quadratic-weighted Cohen's κ (overall + per dimension),
  Spearman, MAE and exact agreement; unscored answers and judge failures
  are excluded, never zeroed. Gate: ≥30 paired answers and κ ≥0.6 OR
  Spearman ≥0.7; below that, revise the rubric/prompt before trusting
  any evaluation gate. Snapshot: `app_settings.sage_calibration_latest`.
- `run_sage_question(include_text=True, judge_answer=False)` exposes the
  answer + exact context for sheet construction without paying for the
  chat-time faithfulness judge.
- Tests: `tests/test_sage_calibration.py` (40) + a text/arm test in
  `tests/test_sage_eval.py`.

**Gate status: sample ready; awaiting the reader.** The first generation
attempt (2026-12-15) was blocked by the Gemini free-tier daily request cap
(`429`) with no Qwen key. After `QWEN_API_KEY` was configured, the full
sample generated on Qwen 3.8 Flash: **60/60 answers** (8 macro fast +
8 macro deep + 34 answerable retrieval + 10 unanswerable), with the pinned judge scoring all rows on
`11.2-v5`. The judge was re-run after the citation-format fix; rows that
hit transient judge rate limits are retried by `--rejudge` without losing
completed work. **Next:** collect the reader's 1–5 ratings
(`--export-csv` or `--score`), then `--analyze`. No calibration claim is
made until κ/Spearman are recorded. If the gate fails, the documented
next action is a rubric/prompt revision, not raising the threshold.

**First-pass review (same day).** An independent LLM first-pass anchor
(Option B, clearly labelled in `sheet.anchor`, `human_validated: false`,
never snapshotted) read all 60 answers and grepped disputed claims
against the evidence. Findings: the judge endorsed absence claims without
searching the context (false first-appearance date on `t02`; a
false-absence refusal on `n17`), plus theme misattribution (`m06`),
a corpus-scope fabrication (`n01`), and a placeholder label (`n07`).
Response: prompt/rules revised to `11.2-v6` / `11.2-cite-v2` and all 60
rejudged (paced to respect the provider burst limit). Support κ rose
0.111 → 0.664, overall κ 0.522 → 0.671 (ρ 0.592); the anchor verdict
stays suppressed. Genuine judge misses under v6 remain for 11.3 (theme
reachability, scope claims, placeholder labels, first-appearance
over-trigger on `t16`). **The human ratings are still the gate.**

**Human calibration and closeout (2026-12-17).** The reader scored
**38 of the 60** rows blind in `data/human_calibration_scores.csv`: 12 macro
rows first, then 20 more (flagged disagreement rows plus a stratified clean
sample), then the six rows where the judge itself scored below 5. Scores
were imported with `--import-csv`; the other 22 rows keep the LLM first-pass
anchor and are **excluded from the gate**. `analyze_sheet` now computes on
`anchor.reader_verified_rows` (`gate_basis` / `n_basis`) whenever the sheet is
LLM-anchored but has a human-verified subset, so the mixed sheet cannot
inflate agreement; a reader basis of ≥30 enables the snapshot, an LLM-only
sheet remains suppressed.

The first human pass **failed**: κ 0.031 / ρ 0.021 on 38 rows with
`gemini-3.5-flash-lite` + `11.2-v6`. Structured diagnosis: the judge was too
severe on absence/first-appearance rows (`n17`, `t16`, `t02`) and too lenient
on macro support/specificity/usefulness and `n07`'s specificity. Prompt
iterations: `v7` restored refusals to 5 and softened first-appearance to a
one-point omission; `v8` added question-is-not-evidence, named-system
attribution, and a sharper 4-vs-5 anchor but its earlier-class check
over-fired (`t16`, `deep-m08`); `v9` kept v8's wins and dropped the check.
`gemini-3.5-flash-lite` could not follow the v8 rules (n07 stayed 5/5/5), so
the pinned judge moved to **`qwen3.8-flash`** (thinking disabled by the
adapter). κ progression: 0.026 (v8/gemini) → 0.387 (v8/Qwen) → 0.501
(v9/Qwen). One reader-scoring error was found and corrected with the reader's
confirmation: `retrieval-n17` 5/5/5 → 3/3/5/3, because the answer claims the
context lacks feature ranges while its own excerpt contains "Very local
(1–3 residues)".

**Final gate (reader basis, n=38): κ 0.679 PASS** (κ branch), Spearman
0.593 (below 0.7), MAE 0.158, exact 84%. Per-dimension κ: support 0.542,
specificity 0.653, usefulness 0.403, citation −0.036 (deterministic rule vs
human reading; not tuned). The pass is thin and ceiling-heavy — 30 of 38
reader overalls are 5 — with six ±1 residuals (`m02`, `m03`, `m06`, `q06`,
`n17`, `t02`). The 22 unread rows are the holdout: scoring them, plus a blind
re-score of ~10 existing rows, is the natural next validation before treating
0.679 as stable. `--rejudge` now invalidates rows on a **model** change as
well as a prompt-version change (`_judge_is_current`), with a regression test.
Tests: 44 in `tests/test_sage_calibration.py`.

**Files:** core/sage_calibration.py (new), core/sage_eval.py
(`include_text` / `judge_answer`), eval_sets/human_calibration.json (new),
tests/test_sage_calibration.py (new, 44), tests/test_sage_eval.py (+1);
docs EVALUATION/ROADMAP_V2/SAGE/PAGES; product roadmap 11.2 complete.

---

## Phase 11.3 — Answerability metrics *(closed 2026-12-17, pre-verdict)*

**Objective:** measure truth-support rather than context-faithfulness -
citation precision/recall, link validity, and refusal correctness - and
close the four checks carried over from the 11.2 calibration record.

**What shipped**

- `core/sage_answerability.py`: runs over an existing answer set (default
  the 11.2 sheet, no new Sage chats).
  - **citation precision/recall** - claims extracted with the 10.3 prompts;
    every `[Theme · Month/Run …]` label resolves to its exact context block
    and every `[Theme · Source · Date]` label to its exact article-evidence
    entry before a support verdict. Uncited claims can inherit a cited
    donor's citation (per-fact rule). Precision is over cited claims;
    recall over all claims.
  - **refusal accuracy** - deterministic classification of the
    verified-absent rows. A corrective answer ("does not contain X;
    rather, ...") is not miscounted; a limitation noted after a positive
    answer is a partial answer, not a refusal.
  - **link validity** - malformed URLs, placeholder labels (`[Link]`,
    `[Theme · Month …]`), label reachability.
  - **corpus-scope claims** - a stated archive/date-range window that
    misses >31 days of the context's actual span (`n01`).
  - **theme reachability** - a claim's evidence should sit under the theme
    its label names (`m06`); heuristic, reported not gated.
  - **first-appearance risk** - subject-only named tokens, scoped to the
    date's own entry, so `t02` fires (earlier 2026-10-07) and `t16` does
    not (ESM lineage is a different model).
- CLI `--gate` / `--no-llm` / `--limit` / `--interval` / `--out`; audit
  sheet at `scratch/answerability_11_3_audit.md`; snapshot
  `app_settings.sage_answerability_latest`; infra failures excluded.
- Tests: `tests/test_sage_answerability.py` (12, offline with an injected
  judge).

**Recorded run (2026-12-17).** Citation precision **0.908** (262 claims,
gate ≥0.9 - passes narrowly), recall **1.000**, refusal accuracy
**10/10 = 1.000**, label validity 0.996. The split is the finding:
**rollup labels 0.973 / article labels 0.868** - specific
`[Theme · Source · Date]` citations fail the 0.9 bar on their own
(`retrieval-q10` cites the 2026-10-01 NVIDIA AI Blog entry for Earth-2
claims, but that entry is about GPT-6 Astra). Deterministic flags:
placeholder `n07`, corpus-scope `n01`, first-appearance `t02`, 80
theme-reachability flags (heuristic). The audit is a **pre-verdict**;
the unsupported/partial list needs a human spot check.

**Files:** core/sage_answerability.py (new), tests/test_sage_answerability.py
(new, 12); docs EVALUATION/ROADMAP_V2/SAGE; product roadmap 11.3 complete.

---

## Phase 11.4 — Gate integration *(closed 2026-12-17)*

**Objective:** make the paired A/B verdict the shipping rule for
answer/assembly changes, surface it on page 7, and retire absolute gate 8
to historical comparison.

**What shipped**

- `core/sage_eval.run_eval_gate9` + CLI `--eval-gate9` / `--gate9`:
  wraps `core.eval_ab.run_sage_ab` (3 seeds, paired per question,
  bootstrap 95% CI) and maps the statistical verdict to a decision:
  `block` on a CI entirely below zero, `ship` on a CI entirely above zero,
  `do_not_ship_on_null` for `no_detectable_difference` (a null result is
  not evidence of improvement), `insufficient_data` below 2 paired
  questions. Snapshots to `sage_eval_gate9_latest` - a separate key, so
  gate 8's `sage_eval_latest` baseline is never overwritten. CLI passes
  arms, settings overrides, seeds, iterations, limit and eval-set path.
- Page 7 **🚦 Shipping Gates**: decision, mean delta, 95% CI, paired-question
  count, a Plotly CI band against zero, the per-question A/B/delta table
  (excluded rows show their errors), and the judge-calibration +
  answerability status from `sage_calibration_latest` /
  `sage_answerability_latest`.
- Shipping rule rewritten in `docs/SAGE.md` §5.4 and `docs/EVALUATION.md`
  (permanent rule; gate 8 retained for historical comparison only).
- Tests: `tests/test_sage_eval.py` +5 (ship/block/null/insufficient/no-run
  does not overwrite the snapshot) - 31 pass.

**Files:** core/sage_eval.py, pages/7_Quality_Evaluation.py,
tests/test_sage_eval.py; docs EVALUATION/ROADMAP_V2/SAGE;
product roadmap 11.4 complete.

---

## Decision: tracing backend — Langfuse Cloud (Hobby) *(2026-10)*

> **Decision (2026-10): Langfuse Cloud (Hobby).** Alternatives recorded below for future reference; since instrumentation is OpenTelemetry-based, switching backends later means changing the exporter, not the code.

| Option | License | Cost to run | Ops burden | Fit |
|---|---|---|---|---|
| **Langfuse Cloud (Hobby)** ✅ chosen | MIT (cloud is SaaS) | Free tier (~50k units/mo, 30-day retention — verify current terms) | None | **Chosen default.** Single-user volume fits easily; prompt management + evals included |
| **AgentOps** | OSS | Free, self-host dashboard | Low | Runner-up: Python SDK with `agentops.init()` auto-instrumentation, session replay, per-session cost tracking. Best if we ever want fully local tracing with near-zero setup |
| **Arize Phoenix** | Apache-2.0 | Free, single container | Low | Self-host fallback if data must stay local; strongest RAG/retrieval-trace debugging (UMAP over embeddings) |
| **Langfuse self-hosted** | MIT | Free, but 6 services (web, worker, Postgres, ClickHouse, Redis, MinIO) | High | Only worth it on a paid VPS with real ops intent; overkill for this project today |
| LangSmith | Closed | Paid | — | Ruled out |
| Helicone | Free tier + OSS | Free | Low | Ruled out: proxy/gateway-first — would duplicate the routing/fallback layer `core/ai_gateway` already provides |

*Context: Langfuse was acquired by ClickHouse in Jan 2026; it remains open-source and self-hostable, but production self-hosting grew heavy (the 6-service stack above). Phoenix remains lightweight.*

---

## Decision: generation provider — Qwen Cloud replaces Ollama *(2026-11-11)*

> **Decision (2026-11-11): remove Ollama Cloud; make Qwen Cloud (`qwen3.8-flash`) the generation primary.** Ollama is no longer free, so it was dropped from the gateway entirely rather than left as a dead fallback.

**What changed**

- `OllamaCloudProvider` and every `OLLAMA_*` setting were deleted; `QwenCloudProvider` (`core/ai_gateway/providers/qwen.py`) calls QwenCloud's OpenAI-compatible `POST /chat/completions` with `Authorization: Bearer <key>`.
- The legacy synchronous `core/llm_client.py` was ported to the same API (chat `messages` in, `choices[0].message.content` out). Its quota probe tries `GET /models` first and falls back to a 1-token chat request when the deployment answers 404/405.
- Config: `QWEN_BASE_URL`, `QWEN_MODEL` (default `qwen3.8-flash`), `QWEN_API_KEY` (also accepts `DASHSCOPE_API_KEY`). The Token Plan endpoint is `https://token-plan.maas.qwencloudapi.com/compatible-mode/v1`; keys are plan/region-specific.
- Context window: `qwen3.8-flash` / `qwen3.8-max` are documented with a native 1M-token window (`QWEN_MODEL_CONTEXT_WINDOWS`).

**Routing**

| Task | Primary | Fallbacks |
|---|---|---|
| summarise / synthesise / project / sage_chat | qwen3.8-flash | gemini-3.6-flash, gemini-3.8-flash |
| categorise / extract / evaluate | gemini-3.5-flash-lite | gemini-3.8-flash, qwen3.8-flash |

The Gemini-first tasks stay that way by design: classification is cheaper on flash-lite, and keeping the judges Gemini-first means a Qwen outage cannot disable evaluation. Qwen took Ollama's former slots (primary where Ollama was primary, fallback where it was a fallback).

**Provenance compatibility**

- New summaries carry `qwen:<model>` and render a Qwen chip. The old `ollama:` chip mapping is retained only so summaries cached before this migration still render correctly; no runtime path emits it.

**Verification (2026-11-11)**

- Live direct provider call: `qwen3.8-flash` → `"OK"`, usage reported.
- Gateway `SAGE_CHAT` and a Qwen-pinned `CATEGORISE` (schema-validated JSON) both succeeded through the token-plan endpoint.
- Legacy `LLMClient.probe_quota_status()` / `is_available()` / `generate()` all succeeded.
- Full suite: 589 passed, 1 skipped (tracing tests excluded because `opentelemetry` was absent from the local venv).
