-- Phase 10.2 — passage chunks (evidence depth).
--
-- Stores sentence-boundary passages sliced from articles.content_text by
-- core/chunker.py, each with its own context prefix and halfvec(768)
-- embedding:
--   article_id + chunk_index   UNIQUE — one row per passage; chunk_index is
--                              contiguous from 0, so a rewrite replaces the
--                              whole set (upsert idempotent)
--   text + start_char/end_char the EXACT slice of content_text the chunk
--                              came from (Phase 10.3 highlights this span in
--                              citations — never re-normalise it)
--   token_count                ~3 chars/token heuristic at chunk time
--   context_prefix             title · source · date · theme · nearest heading
--   (no embed_text column: the embedded string is DETERMINISTIC —
--    core/chunker.compose_chunk_embed_text(context_prefix, text,
--    CHUNK_EMBED_MAX_CHARS) — recomputed at embed/re-embed time.  Storing
--    it would add ~1.5KB/row and blow the 12-month ≤300MB storage gate;
--    the function + settings version are the audit trail instead.)
--   embedding halfvec(768)     NULL = backlog; same model as
--                              article_embeddings (@cf/baai/bge-base-en-v1.5)
--                              so both spaces stay comparable; NEVER mix
--                              model spaces across rows
--   truncated                  tail of the article exceeded
--                              CHUNK_MAX_PER_ARTICLE
--
-- Only content_status='full' articles are chunked; summary_only rows keep
-- their article-level teaser vector. Retrieval stays article-level until
-- Phase 10.3 consumes this table, so applying this migration is
-- storage-only.  Rollback: TRUNCATE + DROP TABLE below the comments.
--
-- Apply once against the project (idempotent):
--   supabase db push  /  SQL editor

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS article_chunks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    article_id UUID NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    run_date DATE NOT NULL,
    text TEXT NOT NULL,
    start_char INTEGER NOT NULL,
    end_char INTEGER NOT NULL,
    token_count INTEGER NOT NULL,
    context_prefix TEXT NOT NULL DEFAULT '',
    embedding halfvec(768),
    embedding_model VARCHAR(100),
    truncated BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    embedded_at TIMESTAMPTZ,
    UNIQUE (article_id, chunk_index)
);

COMMENT ON TABLE article_chunks IS
    'Phase 10.2: sentence-boundary passage chunks of articles.content_text.';
COMMENT ON COLUMN article_chunks.start_char IS
    'Offset into articles.content_text; text === content_text[start_char:end_char].';

-- HNSW deferred (2026-12-04 storage-gate decision, user-approved): the
-- measured index cost is ~2KB per embedded row; at the current tiered
-- ingest rate (≈31 chunked articles/day) that alone projected ≈420MB over
-- 12 months against a ≤300MB gate.  Phase 10.3 retrieval therefore uses
-- exact-ranked scans (`ORDER BY embedding <=> query LIMIT k`) — perfect
-- recall, ~10-20ms at <50k rows, well inside the p95 ≤3s budget.
-- ENABLE (re-add) when rows exceed ~150k or the measured retrieval p95
-- crosses 300ms — prefer binary_quantize(...)::bit(768) + halfvec rerank
-- over a full-precision index at that point.  Do not enable blind.
DROP INDEX IF EXISTS idx_article_chunks_embedding_hnsw;

CREATE INDEX IF NOT EXISTS idx_article_chunks_run_date
    ON article_chunks (run_date);
CREATE INDEX IF NOT EXISTS idx_article_chunks_article_id
    ON article_chunks (article_id);
CREATE INDEX IF NOT EXISTS idx_article_chunks_unembedded
    ON article_chunks (created_at) WHERE embedding IS NULL;

ALTER TABLE article_chunks ENABLE ROW LEVEL SECURITY;

-- Same public posture as article_embeddings (anon read/write for the app);
-- Phase 15.1 tightens this fleet-wide.
DROP POLICY IF EXISTS "Public read access for article_chunks" ON article_chunks;
CREATE POLICY "Public read access for article_chunks"
    ON article_chunks FOR SELECT
    USING (true);

DROP POLICY IF EXISTS "Public insert access for article_chunks" ON article_chunks;
CREATE POLICY "Public insert access for article_chunks"
    ON article_chunks FOR INSERT
    WITH CHECK (true);

DROP POLICY IF EXISTS "Public update access for article_chunks" ON article_chunks;
CREATE POLICY "Public update access for article_chunks"
    ON article_chunks FOR UPDATE
    USING (true) WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE ON article_chunks TO anon;

-- Resumable chunk backlog: articles with full text and NO chunks yet.  An
-- article drops out the moment its chunks land, so re-running the backfill
-- resumes instead of redoing (core/chunker.chunk_unchunked_articles).
-- p_skip_sources implements the Phase 10.2 storage-gate source-tiering
-- policy (CHUNK_SKIP_SOURCES): news aggregators keep only their article-level
-- teaser vector and never enter the chunk backlog at all.
CREATE OR REPLACE FUNCTION get_articles_for_chunk_backfill(
    limit_count INT DEFAULT 25,
    p_source TEXT DEFAULT NULL,
    p_skip_sources TEXT[] DEFAULT NULL
)
RETURNS TABLE (
    article_id UUID,
    title TEXT,
    source_name TEXT,
    theme_name TEXT,
    published_at TIMESTAMPTZ,
    run_date DATE,
    content_text TEXT
)
LANGUAGE sql
STABLE
AS $$
    SELECT a.id,
           COALESCE(a.title, '') AS title,
           a.source_name,
           a.theme_name,
           a.published_at,
           COALESCE(tr.run_date, a.created_at::date) AS run_date,
           a.content_text
    FROM articles a
    LEFT JOIN trend_runs tr ON a.run_id = tr.id
    WHERE a.content_status = 'full'
      AND a.content_text IS NOT NULL
      AND length(a.content_text) > 0
      AND NOT EXISTS (SELECT 1 FROM article_chunks c WHERE c.article_id = a.id)
      AND (p_source IS NULL OR a.source_name = p_source)
      AND (p_skip_sources IS NULL
           OR a.source_name IS NULL
           OR NOT (a.source_name = ANY (p_skip_sources)))
    ORDER BY a.published_at DESC NULLS LAST, a.created_at DESC
    LIMIT GREATEST(limit_count, 1);
$$;

GRANT EXECUTE ON FUNCTION get_articles_for_chunk_backfill(INT, TEXT, TEXT[]) TO anon;

-- Embedding backlog: chunks without a vector (the embed pass fills them in
-- place; embedding IS NULL is the checkpoint, mirroring
-- get_unembedded_articles).  The embed pass recomputes the embedded string
-- via compose_chunk_embed_text(context_prefix, text, ...).
CREATE OR REPLACE FUNCTION get_unembedded_chunks(limit_count INT DEFAULT 50)
RETURNS TABLE (
    id UUID,
    article_id UUID,
    chunk_index INT,
    run_date DATE,
    context_prefix TEXT,
    text TEXT
)
LANGUAGE sql
STABLE
AS $$
    SELECT c.id, c.article_id, c.chunk_index, c.run_date,
           c.context_prefix, c.text
    FROM article_chunks c
    WHERE c.embedding IS NULL
    ORDER BY c.created_at DESC
    LIMIT GREATEST(limit_count, 1);
$$;

GRANT EXECUTE ON FUNCTION get_unembedded_chunks(INT) TO anon;

-- Gate + health numbers in one cheap read: backlog depth, chunk coverage,
-- truncation rate, average chunk size.
CREATE OR REPLACE VIEW v_chunk_backlog
WITH (security_invoker = true) AS
SELECT COUNT(*)::BIGINT                                  AS total_chunks,
       COUNT(*) FILTER (WHERE embedding IS NULL)::BIGINT AS unembedded_chunks,
       COUNT(*) FILTER (WHERE truncated)::BIGINT         AS truncated_chunks,
       COUNT(DISTINCT article_id)::BIGINT                AS chunked_articles,
       ROUND(AVG(token_count))::INT                      AS avg_token_count,
       SUM(octet_length(text))::BIGINT                   AS stored_text_bytes
FROM article_chunks;

GRANT SELECT ON v_chunk_backlog TO anon;

-- Verify
SELECT * FROM v_chunk_backlog;
