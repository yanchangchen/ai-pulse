# Supabase Reference (Developer)

Cloud persistence for cross-device access; auto-backfilled from `history.json` on first
load; degrades gracefully (`is_available()` returns `False` without env vars).

Human-facing setup guides: [SUPABASE_SETUP_GUIDE.md](../SUPABASE_SETUP_GUIDE.md),
[SUPABASE_INTEGRATION_README.md](../SUPABASE_INTEGRATION_README.md).

## Core Schema

Core 4 tables in `supabase_schema.sql`:

- `trend_runs`
- `theme_summaries`
- `articles` — deduplicated by `(content_hash, theme_name)`; carries `times_seen`
  (Phase 4.3 fair-drain counter: runs classified-but-not-summarised, 0 once included)
- `sync_metadata`

## Migrations

Ordered, idempotent SQL files live in [`supabase/migrations/`](../supabase/migrations/).
The full index, fresh-install steps, and dependency notes are in
[`supabase/migrations/README.md`](../supabase/migrations/README.md). Run them in the SQL
Editor in ascending order. For a fresh project, run
[`supabase_schema.sql`](../supabase_schema.sql) first (core tables), then the numbered
migrations.

1. `supabase/migrations/01_dedup.sql` — `UNIQUE(content_hash, theme_name)` on `articles` + lookup index.
2. `supabase/migrations/02_processed_articles.sql` — `trend_runs.article_fingerprint` + `processed_articles` ledger (skip near-duplicate runs).
3. `supabase/migrations/03_keywords.sql` — `keyword_suggestions`.
4. `supabase/migrations/04_custom_keywords.sql` — `custom_keywords` table + RLS (cloud persistence for theme keyword overlays; local `config/custom_keywords.json` fallback).
5. `supabase/migrations/05_quality_metrics.sql` — 4 deterministic-judge score columns on `quality_evaluations`.
6. `supabase/migrations/06_provenance.sql` — `generation_source` / `generation_log`.
7. `supabase/migrations/07_further_reading.sql` — `theme_summaries.further_reading` (persisted citations for the grounding and structural judges).
8. `supabase/migrations/08_user_feedback.sql` — page 8 feedback.
9. `supabase/migrations/09_backfill_articles.sql` — data backfill for missing `published_at` / `source_name` (no schema change).
10. `supabase/migrations/10_app_settings.sql` — `app_settings` KV store for evaluation-driven config.
11. `supabase/migrations/11_llm_calls.sql` — `llm_calls` append-only observability log.
12. `supabase/migrations/12_fts_articles.sql` — `articles.search_vector` (generated tsvector + GIN) and the `match_articles` FTS RPC (Phase 2.3).
13. `supabase/migrations/13_sage_evaluations.sql` — `sage_evaluations`, the chat-time Sage faithfulness judge's score store (Phase 2 evaluation baseline).
14. `supabase/migrations/14_article_embeddings.sql` — `article_embeddings` (pgvector) + `get_unembedded_articles` / `match_article_embeddings` RPCs (Phase 3). Enables `CREATE EXTENSION vector`.
15. `supabase/migrations/15_times_seen.sql` — `articles.times_seen` + partial index + `record_article_seen(theme, waiting[], included[])` UPDATE-only RPC (Phase 4.3 fair drain). UPDATE-only on purpose: PostgREST upserts cannot express per-row increments, and a partial-column upsert would insert title-less article rows. Pre-migration databases degrade to the local JSON counter (`data/times_seen.json`).
16. `supabase/migrations/16_hybrid_retrieval.sql` — `match_article_embeddings` v2 (article metadata join + date/theme bounds applied after a 4x over-fetched ANN scan) and `theme_first_seen` (Phase 5.4, backfilled from the archive).
17. `supabase/migrations/17_monthly_syntheses.sql` — `monthly_syntheses` (Phase 6.1 Tier-3 memory): one LLM macro synthesis per theme per month, `UNIQUE(year_month, theme_name)`. No inline backfill — rollups need LLM calls, so backfill via `python backfill_monthly_syntheses.py`.
18. `supabase/migrations/18_sage_evaluations_mode.sql` — `sage_evaluations.answer_mode` (`fast` | `deep`, NULL = legacy): separates the Phase 7 deep-research replies from fast-path replies in the rolling faithfulness baseline. The insert path retries without the column pre-migration, so judging never breaks while pending.
19. `supabase/migrations/19_sage_reply_feedback.sql` — `sage_reply_feedback` (Phase 8.3): 👍/👎 ratings + optional corrections on Sage replies; down-ratings with corrections feed the exemplar corpus. Supabase-primary with local JSON fallback (`data/sage_reply_feedback.json`); public read/insert/update RLS.
20. `supabase/migrations/20_sage_conversations.sql` — `sage_conversations` table for saved threads (title, theme/period filters, messages JSONB) with CRUD RLS; local JSON mirror pre-migration.
21. `supabase/migrations/21_sage_conversation_scope.sql` — resolved scope columns on `sage_conversations` (`date_from` / `date_to` / `source_filter`, Phase 9.3); additive and nullable, so legacy threads restore unchanged.
22. `supabase/migrations/22_article_content.sql` — `articles.content_text` / `content_status` / `content_fetched_at` / `extractor` / `content_error` / `content_attempts`, the `get_articles_for_content_backfill` RPC, and the `v_content_status_counts` view (Phase 10.1 full-text acquisition). Apply before running `python backfill_content.py`; pre-migration deployments degrade to no content acquisition (the pipeline step is a no-op). **Applied 2026-12-04; backlog drained (full 6,974 · summary_only 112 · failed 314 · pending 0).**
23. `supabase/migrations/23_article_chunks.sql` — `article_chunks` (Phase 10.2 passage chunks): `UNIQUE(article_id, chunk_index)`, exact `start_char`/`end_char` offsets into `articles.content_text` (never re-normalise), `context_prefix`, `embedding halfvec(768)`, `run_date`/`article_id`/partial-unembedded indexes; RPCs `get_articles_for_chunk_backfill` (server-side `p_skip_sources` source tiering — the storage-gate policy, `CHUNK_SKIP_SOURCES`) and `get_unembedded_chunks`; view `v_chunk_backlog`. There is deliberately **no `embed_text` column** — the embedded string is derived via `core.chunker.compose_chunk_embed_text(context_prefix, text, CHUNK_EMBED_MAX_CHARS)` at embed/re-embed time (≈1.5KB/row saved against the 12-month ≤300MB gate). **No HNSW index** (deferred 2026-12-04 at the gate: ~2KB/embedded row projected ≈420MB/12mo; 10.3 uses exact-ranked scans until rows >~150k or p95 >300ms, then prefer binary-quantize + halfvec rerank). Apply before `python backfill_chunks.py`; pre-migration deployments no-op the chunk steps. **Applied 2026-12-04; CLOSED 2026-12-10 — 26,465 chunks over 4,909 articles, embedding backlog 0, 100% `@cf/baai/bge-base-en-v1.5`, 0 over-cap rows.**
24. `supabase/migrations/24_passage_retrieval.sql` — Phase 10.3 passage evidence, two RPCs returning the exact passage (`passage_text` + `start_char`/`end_char` offsets into `articles.content_text`) joined with article metadata. **`best_chunks_for_articles` is the runtime path** (added 2026-12-10): scoped exact scan over ONLY the retrieved articles' chunks (`article_id` index, `DISTINCT ON` keeps each article's best-matching chunk) — strictly additive, ranking never depends on it. **`match_article_chunks`** is the global top-k exact-ranked scan (no ANN over-fetch — HNSW deferred; bounds filter on `c.run_date`), kept for the 10.4 passage-recall eval, NOT called at runtime. Only embedded chunks participate. Pre-migration deployments skip passage attachment — retrieval never breaks while pending. **Global RPC applied 2026-12-06 (smoke: 6/8 hits passage-grounded; scan 270ms @ ~17k rows); scoped RPC applied 2026-12-10 after the retrieval gate caught the replace-the-leg design (Recall@10 0.917→0.542, p95 5.5s).**

25. `supabase/migrations/25_stories.sql` — Phase 12.1 story clusters: `stories` (canonical title, `centroid halfvec(768)`, first/last seen, article/source counts, theme, `status` active|merged, `key_entities`), `articles.story_id`, and the reversible `story_merges` audit log. RPCs: `get_unassigned_articles` (chronological backlog — the database is the checkpoint), `match_story_for_article` (nearest active centroid, ±72h window, cosine ≥0.78, exact scan — no HNSW, the active set is small), `create_story_from_article`, `attach_article_to_story`, `merge_stories` / `unmerge_story` / `detach_article_from_story` (manual repair paths), `get_story_articles` (members + cosine-to-centroid explainability), `get_story_window_articles` (recluster input); `refresh_story_stats` recomputes centroid/counts/dates from members (exact AVG, no running-mean drift); view `v_story_backlog`. Pre-migration deployments no-op the clustering steps. **Applied 2026-12-18; backfill drained + repaired by 2026-12-19 (8,927 articles → 5,672 active stories, 255 corroborated, backlog 0).**

26. `supabase/migrations/26_story_guards.sql` — Phase 12.1 fix loop (2026-12-18): the first backfill exposed a centroid-drift black hole (a daily newsletter chained into one 1,123-article / 35-source / 4.5-month "story"; 30 violators held 2,034 articles). Replaces `match_story_for_article` with a 7-arg version adding **event-lifecycle guards**: story age ≤ `p_max_span_days` (14) at the article's run_date, and < `p_max_per_source` (10) articles from the same source (0 disables each). Adds `get_story_violators` (span/size/per-source repair set) and `dissolve_story` (members back to the backlog, status `dissolved`; refuses live merge targets — unmerge first). Repair flow: `python backfill_stories.py --repair` (undo touching merges → dissolve violators → chronological re-drain under the guarded matcher → recluster). The recluster planner applies the same span cap to combined merge spans. **Applied 2026-12-19; repair + guarded re-drain ran same day — 30 violators → 0.**

27. `supabase/migrations/27_story_span_anchor.sql` — Phase 12.1 fix loop, part 2 (2026-12-19): `refresh_story_stats` no longer recomputes `first_seen` from members — it is anchored at founding. The ±72h ingest tolerance let back-dated joins ratchet `first_seen` earlier, resetting the matcher's span-cap age budget (one story reached a 17-day span). With the anchor fixed, `last_seen ≤ first_seen + story_max_span_days` is hard-bounded. The recluster also gained a client-side **per-source merge guard** (`filter_plans_by_source_cap` — two stories each under the cap could combine over it). **Applied 2026-12-19; final repair round verified 0 guard violators.**

## `stories` (Phase 12.1 — news structure)

Story clusters group articles reporting the same news event, built on the
article-level teaser embeddings (one comparable Cloudflare BGE space).
`core/story_clusterer.py` drives two paths: **incremental assignment** at
ingest (hook 4.8 — chronological, nearest active centroid within ±72h at
cosine ≥ `story_match_threshold`, else a new story) and a **nightly HDBSCAN
recluster** (merge-only, stable id mapping by member overlap, due-checked
via `app_settings.story_recluster_state`; needs `scikit-learn`). Matching is
guarded against runaway chaining (migration 26): a story stops accepting
members at `story_max_span_days` (14) of age and `story_max_per_source` (10)
articles per source — the first backfill's newsletter black-hole fix;
`backfill_stories.py --repair` dissolves violators for guarded reassignment.
Every merge
is logged in `story_merges` and reversible; wrong members can be detached
back into the backlog. Stories are a grouping layer — the article stays the
citation unit. Kill switch: `story_clustering_enabled`. Manual drain:
`python backfill_stories.py`. Gate: 100 hand-labelled pairs, precision AND
recall ≥0.85 (`python -m core.story_eval`; sheet
`eval_sets/story_pairs_12_1.json`, snapshot `story_eval_latest`). UI:
`pages/13_Stories.py`.

## `llm_calls`

Append-only Model Gateway call log (see `core/ai_gateway/call_log.py`): every completed
gateway execution — LLM success, deterministic fallback, and total failure — writes one
row with task type, provider, model, provider-reported tokens in/out, latency, cost
class, correlation id, trace id, and error text. Writes are fire-and-forget daemon
threads gated on `is_available()`, so the log never blocks or breaks an LLM task.
`trace_id` (32-char OTel hex) links each row back to its Langfuse trace when gateway
tracing is enabled (`core/ai_gateway/tracing.py`, Phase 0.3).

## Sage article retrieval

`SupabaseManager.get_articles_for_context()` (`core/supabase_client.py`) is Sage's
Tier-1 evidence query. Phase 2.1 was a bounded newest-first window on `articles`
with period/theme/source filters and client-side keyword scoring. Phase 2.3 moved
keyword matching into Postgres FTS: with a `query` (the raw Sage question), the
method calls the `match_articles` RPC, which matches `articles.search_vector`
(a GENERATED ALWAYS tsvector, title weight A / summary weight B) via
`websearch_to_tsquery` and returns rows ranked by `ts_rank`. On RPC failure or
no keyword match it degrades to the original newest-first window, so
pre-migration databases and no-match questions keep working. Final top-K
selection stays client-side in `core/sage_agent.py`.

## `sage_evaluations`

One row per successfully judged Sage reply (Phase 2 evaluation baseline): `core.evaluator.record_sage_faithfulness()`
runs the judge fire-and-forget on a daemon thread right after each grounded reply in the chat tab
(the context and the answer coexist only then), and `SupabaseManager.insert_sage_evaluation()`
persists the score, unsupported claims, and the judge/answer models. The Quality Evaluation page
reads it back with `get_sage_evaluations()`. Judge failures skip the row — never a zero score —
so a judge outage can't masquerade as hallucination in the trend chart.

## `article_embeddings`

One 768-dim dense vector per article (Phase 3, the storage half of Pillar A). The
ingest step (`core/embedding.py::embed_unembedded_articles`, wired into
`core/bg_refresher.py` after persistence) and the manual `backfill_embeddings.py` both
drain the `get_unembedded_articles` RPC — a LEFT JOIN to `article_embeddings` that
returns only articles **without** an embedding, so a re-run resumes wherever the
previous run stopped (the table is the checkpoint, not a cursor file). `chunk_text`
records the exact `"title summary"` string that was embedded; `embedding_model` records
which model produced it. `embedding vector(768)` + HNSW (`vector_cosine_ops`) + a
`run_date` btree index (denormalized from `trend_runs`). `match_article_embeddings` (v2, Phase 5) is the
dense leg of the hybrid retriever (`core/retrieval.py`) and the Phase 3 retrieval gate:
it joins article metadata (title/summary/theme/source/link/published_at/run_date)
and applies optional date/theme bounds after a 4x over-fetched ANN scan
(HNSW+filter under-fill gotcha). RLS mirrors
`sage_evaluations`: public SELECT + insert. Embeddings go through the gateway
(`TaskType.EMBEDDING`, `gemini-embedding-001`), so each batch is traced and mirrored to
`llm_calls` with `task_type='embedding'`.

**Dimension and model-space contract.** `embedding vector(768)` and the
`match_article_embeddings(query_embedding vector(768), …)` signature are fixed together. A
replacement embedding model must emit 768 dims, or the column type, RPC signature, HNSW
index, and every stored row must change in one migration. Vectors from *different* models
are not comparable even at equal width, so a provider swap requires re-embedding the whole
table; `embedding_model` is the audit column that makes a partial migration visible.
`insert_article_embeddings()` is append-only (a duplicate `article_id` is logged, not
upserted), so re-embedding needs a delete-or-upsert path first. Provider options and the
re-embed runbook: [docs/EMBEDDING_PROVIDERS.md](EMBEDDING_PROVIDERS.md).

## Hybrid retrieval & `theme_first_seen` (Phase 5)

`core/retrieval.py::hybrid_search()` fuses the `match_articles` FTS leg with
the `match_article_embeddings` dense leg via Reciprocal Rank Fusion, parses
temporal bounds from the question, and applies bounded time-decay only to
unbounded queries. See [docs/ARCHITECTURE.md](ARCHITECTURE.md#hybrid-retrieval-phase-5--coreretrievalpy).

**Phase 10.3 — passage mode (strictly additive):** with
`passage_retrieval_enabled`, hybrid ranking stays byte-identical to Phase 5;
after fusion, `best_chunks_for_articles` (scoped exact scan over the returned
articles' chunks) attaches each article's best-matching passage
(`passage_text` + offsets + `chunk_id`) to the entries feeding Sage's evidence
briefs and the UI popover. Missing RPC / no embedded chunks / kill switch
off → no attachment, output unchanged.

`theme_first_seen` (one row per theme: `first_seen_date`, `first_seen_run_id`,
`evidence_summary`) is maintained at ingest by `record_theme_first_seen()`
(upsert with ignore-duplicates => earliest run wins) and read whole by
`get_theme_first_seen()` for Sage's first-appearance annotation. RLS: public
read + insert (single-user app). Pre-migration databases degrade to the
legacy render-time window scan.

## `monthly_syntheses` (Phase 6.1 — Tier-3 memory)

One row per `(year_month, theme_name)` (composite UNIQUE — the Future.md draft's
single-column UNIQUE was a bug): `macro_summary` prose, `key_milestones` JSONB
(`[{date, milestone, source_link?}]`, links copied verbatim from the briefs'
further-reading URLs), `source_run_count` (briefs fed), `generation_source`
(provider:model audit), `created_at` / `updated_at`.

Write path: `core/monthly_synthesis.py::synthesize_due_monthly()` — shared by the
best-effort post-save hook in `core/bg_refresher.py` (runs even on no-new-article
runs so month rollover isn't skipped) and the `backfill_monthly_syntheses.py` CLI
(the future scheduled-pipeline entry point). Cadence: completed months synthesized
once; the current month re-synthesized every `monthly_refresh_days` (default 14);
a month whose row was written mid-month regenerates once after rollover.
`upsert_monthly_synthesis()` stamps `updated_at` explicitly on every upsert
(DEFAULT NOW() only fires on INSERT; the staleness rules read it). LLM calls route
through `TaskType.SYNTHESISE` with `allow_deterministic_fallback=False` — a failed
call writes no row and is retried next run.

Read path: `get_monthly_syntheses()` (due-check + History-page expander);
`get_theme_briefs_for_month()` bounds on `trend_runs.run_date` (not
`run_timestamp`) and retries without optional columns on schema drift.

RLS: public read + insert + update (FOR ALL, like `app_settings` — rows are
upserted on refresh). Degradation: offline / pre-migration the rollup job skips
silently and the expander renders nothing; Supabase is the single source of
truth for rollups (no local fallback — `history.json` keeps only 5 runs).
Knobs: `get_monthly_synthesis_settings()` in `config/settings.py`.

## RLS

RLS is enabled with read-only public access (`app_settings` / `custom_keywords` /
`monthly_syntheses` allow public write — single-user app).

## `app_settings` KV store

`core/supabase_client.py` `get_app_setting()` / `upsert_app_setting()` are the generic
accessors; the table comes from `supabase/migrations/10_app_settings.sql` (already applied to
the live project; sync degrades to local-only when missing). Used for the
`custom_settings` overlay and auto-remediation state persistence — see
[docs/CONFIGURATION.md](CONFIGURATION.md#summariser-tuner-settings--configcustom_settingsjson).
Eval snapshots also live here: `retrieval_eval_latest` (Phase 5 retrieval gate),
`sage_eval_latest` (evaluation gate 8, arm `gate8`), `citation_support_latest` (10.3 citation-support evaluation gate,
human-checked verdict included), and `retrieval_eval_10_4_latest` (10.4
passage eval — both arms, per-stratum breakdown, evaluation-gate verdict; top-level
hybrid-arm fields render on the Eval Sets page).

## Test isolation

`tests/conftest.py` pins the Supabase manager singleton to an offline stub
(`is_available() == False`) so tests never touch the production project. This matters on
machines with `.streamlit/secrets.toml`: importing `config.settings` makes Streamlit
export all secrets (including `SUPABASE_URL` / `SUPABASE_KEY`) into `os.environ`, which
`core/supabase_client.py` reads directly. Tests that exercise Supabase-backed behaviour
must patch `core.supabase_client.get_supabase_manager` with their own mock (pattern:
`test_processed_articles.py::test_supabase_preferred`).
