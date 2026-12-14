-- Phase 10.3 — passage retrieval (evidence depth).
--
-- TWO RPCs over article_chunks (Phase 10.2), both returning the EXACT
-- passage (text + start_char/end_char offsets into articles.content_text)
-- joined with article metadata, so Sage's Tier-1 evidence can quote what
-- was actually written and the UI can highlight the supporting span:
--
-- 1. best_chunks_for_articles — THE RUNTIME PATH (added 2026-12-10 after
--    the retrieval gate).  Scoped exact scan over ONLY the retrieved
--    articles' chunks (article_id index; DISTINCT ON keeps each article's
--    best-matching chunk).  Milliseconds at any archive size.
--    DESIGN DECISION (gate-caught, 2026-12-10): 10.3 ships STRICTLY
--    ADDITIVE (ROADMAP_V2 §14).  The first implementation REPLACED the
--    article-level dense leg with a global chunk scan; the Phase 5 gate
--    measured Recall@10 0.917 -> 0.542 (passage matching surfaces primary
--    sources over the curated news-coverage targets — a real semantic
--    shift, but the standing recall guardrail forbids it until 10.4's
--    passage-labelled eval can measure it properly) and p95 5.5s > 3s
--    (cold 26k-row scans).  Ranking therefore stays byte-identical to
--    Phase 5; passages attach AFTER fusion via this scoped RPC.
--
-- 2. match_article_chunks — GLOBAL top-k chunk scan, kept for the 10.4
--    passage-recall eval and ad-hoc probes (NOT called at runtime).
--    EXACT-RANKED SCAN, deliberately no ANN over-fetch: the HNSW index on
--    article_chunks is deferred (2026-12-04 storage-gate decision — see
--    supabase/migrations/23_article_chunks.sql).  Without an index, Postgres
--    computes distances over the filtered set and sorts: perfect recall.
--    MEASURED 2026-12-06: 270ms server-side at 16,985 embedded rows;
--    ~linear growth.  The Phase 5 4x over-fetch gotcha applies ONLY to
--    HNSW+filter scans; do not add it here.  When an index is re-added
--    (rows >~150k or scan p95 >300ms), revisit filter/over-fetch then.
--    Bounds filter on c.run_date (same semantics as
--    match_article_embeddings).
--
-- Only embedded chunks participate (embedding IS NULL = drain backlog).
-- Idempotent: safe to re-run.  Rollback: DROP FUNCTIONs at the bottom.
-- The Python side skips passage attachment when the scoped RPC is missing
-- (ranking never depends on it), so applying/removing never breaks retrieval.

CREATE OR REPLACE FUNCTION match_article_chunks(
  query_embedding halfvec(768),
  match_count int DEFAULT 150,
  date_from date DEFAULT NULL,
  date_to date DEFAULT NULL,
  theme_filter text DEFAULT NULL
)
RETURNS TABLE (
  chunk_id uuid,
  article_id uuid,
  chunk_index int,
  passage_text text,
  start_char int,
  end_char int,
  token_count int,
  similarity float,
  title text,
  summary text,
  theme_name text,
  source_name text,
  link text,
  published_at timestamptz,
  run_date date
)
LANGUAGE sql
STABLE
AS $$
  SELECT c.id, c.article_id, c.chunk_index,
         c.text, c.start_char, c.end_char, c.token_count,
         1 - (c.embedding <=> query_embedding) AS similarity,
         a.title, COALESCE(a.summary, '') AS summary, a.theme_name,
         a.source_name, a.link, a.published_at, c.run_date
  FROM article_chunks c
  JOIN articles a ON a.id = c.article_id
  WHERE c.embedding IS NOT NULL
    AND (date_from IS NULL OR c.run_date >= date_from)
    AND (date_to IS NULL OR c.run_date <= date_to)
    AND (theme_filter IS NULL OR a.theme_name = theme_filter)
  ORDER BY c.embedding <=> query_embedding
  LIMIT GREATEST(match_count, 1);
$$;

GRANT EXECUTE ON FUNCTION match_article_chunks(halfvec, int, date, date, text) TO anon;

-- Runtime path: best-matching passage per retrieved article (scoped scan).
-- DISTINCT ON (article_id) + ORDER BY distance keeps ONE row per article —
-- its closest chunk. Uses the article_id index; no date/theme bounds needed
-- (the retrieval legs already applied them before fusion).
CREATE OR REPLACE FUNCTION best_chunks_for_articles(
  query_embedding halfvec(768),
  article_ids uuid[]
)
RETURNS TABLE (
  chunk_id uuid,
  article_id uuid,
  chunk_index int,
  passage_text text,
  start_char int,
  end_char int,
  token_count int,
  similarity float,
  title text,
  summary text,
  theme_name text,
  source_name text,
  link text,
  published_at timestamptz,
  run_date date
)
LANGUAGE sql
STABLE
AS $$
  SELECT DISTINCT ON (c.article_id)
         c.id, c.article_id, c.chunk_index,
         c.text, c.start_char, c.end_char, c.token_count,
         1 - (c.embedding <=> query_embedding) AS similarity,
         a.title, COALESCE(a.summary, '') AS summary, a.theme_name,
         a.source_name, a.link, a.published_at, c.run_date
  FROM article_chunks c
  JOIN articles a ON a.id = c.article_id
  WHERE c.article_id = ANY(article_ids)
    AND c.embedding IS NOT NULL
  ORDER BY c.article_id, c.embedding <=> query_embedding;
$$;

GRANT EXECUTE ON FUNCTION best_chunks_for_articles(halfvec, uuid[]) TO anon;

-- Verify (cheap: one embedded chunk's nearest neighbours):
-- SELECT chunk_id, article_id, similarity, left(passage_text, 80)
-- FROM match_article_chunks(
--   (SELECT embedding FROM article_chunks WHERE embedding IS NOT NULL LIMIT 1),
--   5);
-- SELECT article_id, chunk_index, similarity FROM best_chunks_for_articles(
--   (SELECT embedding FROM article_chunks WHERE embedding IS NOT NULL LIMIT 1),
--   ARRAY(SELECT article_id FROM article_chunks LIMIT 5));

-- Rollback:
-- DROP FUNCTION IF EXISTS best_chunks_for_articles(halfvec, uuid[]);
-- DROP FUNCTION IF EXISTS match_article_chunks(halfvec, int, date, date, text);
