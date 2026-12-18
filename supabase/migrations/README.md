# Supabase migrations

Ordered, idempotent SQL migrations for the AI Pulse Supabase project. Run them in the
Supabase SQL Editor. There is no migration-tracking table — apply pending files manually
and record the date in [docs/SUPABASE.md](../../docs/SUPABASE.md#migrations).

## Fresh project

1. Run [`../../supabase_schema.sql`](../../supabase_schema.sql) first — it creates the four core
   tables (`trend_runs`, `theme_summaries`, `articles`, `sync_metadata`) plus
   `quality_evaluations`, `processed_articles`, and `app_settings`.
2. Run the numbered files below in ascending order. They are idempotent (`IF NOT EXISTS`
   / `ADD COLUMN IF NOT EXISTS`) and safe to re-run, so re-running an already-applied
   migration is harmless.

## Existing project

Run only the migrations that have not been applied yet, in ascending order. Features whose
migration is missing degrade gracefully (for example, `times_seen` falls back to local
JSON, and the content/chunk ingest steps become no-ops).

## Order

| # | File | Adds |
|---|---|---|
| 01 | [`01_dedup.sql`](01_dedup.sql) | `UNIQUE(content_hash, theme_name)` on `articles` + lookup index |
| 02 | [`02_processed_articles.sql`](02_processed_articles.sql) | `trend_runs.article_fingerprint` + `processed_articles` ledger |
| 03 | [`03_keywords.sql`](03_keywords.sql) | `keyword_suggestions` |
| 04 | [`04_custom_keywords.sql`](04_custom_keywords.sql) | `custom_keywords` table (cloud keyword overlays) |
| 05 | [`05_quality_metrics.sql`](05_quality_metrics.sql) | deterministic-judge score columns on `quality_evaluations` |
| 06 | [`06_provenance.sql`](06_provenance.sql) | `generation_source` / `generation_log` provenance |
| 07 | [`07_further_reading.sql`](07_further_reading.sql) | `theme_summaries.further_reading` (grounding/structural judges) |
| 08 | [`08_user_feedback.sql`](08_user_feedback.sql) | page-8 user feedback |
| 09 | [`09_backfill_articles.sql`](09_backfill_articles.sql) | data backfill for missing `published_at` / `source_name` (no schema change) |
| 10 | [`10_app_settings.sql`](10_app_settings.sql) | `app_settings` key-value store |
| 11 | [`11_llm_calls.sql`](11_llm_calls.sql) | `llm_calls` observability log |
| 12 | [`12_fts_articles.sql`](12_fts_articles.sql) | `articles.search_vector` + `match_articles` FTS RPC |
| 13 | [`13_sage_evaluations.sql`](13_sage_evaluations.sql) | `sage_evaluations` (chat-time judge) |
| 14 | [`14_article_embeddings.sql`](14_article_embeddings.sql) | pgvector extension, `article_embeddings`, embedding RPCs |
| 15 | [`15_times_seen.sql`](15_times_seen.sql) | `articles.times_seen` + fair-drain RPC |
| 16 | [`16_hybrid_retrieval.sql`](16_hybrid_retrieval.sql) | `match_article_embeddings` v2 + `theme_first_seen` |
| 17 | [`17_monthly_syntheses.sql`](17_monthly_syntheses.sql) | `monthly_syntheses` Tier-3 rollups |
| 18 | [`18_sage_evaluations_mode.sql`](18_sage_evaluations_mode.sql) | `sage_evaluations.answer_mode` (fast/deep) |
| 19 | [`19_sage_reply_feedback.sql`](19_sage_reply_feedback.sql) | `sage_reply_feedback` ratings/corrections |
| 20 | [`20_sage_conversations.sql`](20_sage_conversations.sql) | `sage_conversations` saved threads |
| 21 | [`21_sage_conversation_scope.sql`](21_sage_conversation_scope.sql) | resolved scope columns on `sage_conversations` |
| 22 | [`22_article_content.sql`](22_article_content.sql) | full-text content fields, backfill RPC, status view |
| 23 | [`23_article_chunks.sql`](23_article_chunks.sql) | `article_chunks` passage library + chunk RPCs |
| 24 | [`24_passage_retrieval.sql`](24_passage_retrieval.sql) | passage-evidence RPCs (`best_chunks_for_articles`, `match_article_chunks`) |
| 25 | [`25_stories.sql`](25_stories.sql) | `stories` + `articles.story_id` + `story_merges`, assignment/merge RPCs, `v_story_backlog` |
| 26 | [`26_story_guards.sql`](26_story_guards.sql) | anti-runaway matcher guards (span cap, per-source cap), `get_story_violators` + `dissolve_story` repair RPCs |
| 27 | [`27_story_span_anchor.sql`](27_story_span_anchor.sql) | `refresh_story_stats` anchors `first_seen` at founding (span-cap ratchet fix) |

## Dependency notes

- **14 before 16 and 23** — hybrid retrieval replaces the embedding RPC; chunks use `halfvec`.
- **20 before 21** — the scope migration alters the table created by 20.
- **22 before 23** — chunks carry character offsets into `articles.content_text`.
- **13 before 18** — `answer_mode` alters `sage_evaluations`.
- **14 before 25** — story centroids are computed from `article_embeddings`; articles without a vector stay out of the assignment backlog.
- **25 before 26** — the guard migration replaces 25's matcher signature and adds the repair RPCs.
- **26 before 27** — the anchor fix replaces the stats function 25 created, closing the span-cap ratchet the guards exposed.