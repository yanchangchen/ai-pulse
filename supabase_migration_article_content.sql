-- Phase 10.1 — full-text article acquisition (evidence depth).
--
-- Adds the storage and the resumable backlog query for `core/content_extractor.py`:
--   content_text       extracted article body (NULL when extraction failed)
--   content_status     pending | full | summary_only | failed | skipped
--   content_fetched_at last attempt timestamp
--   extractor          trafilatura | readability | none
--   content_error      short diagnostic (http_403, non_html, extraction_empty, ...)
--   content_attempts   bounded retries for transient failures
--
-- Semantics: `summary_only` means "page fetched, no body extracted; use the
-- stored summary". Consumers should read COALESCE(content_text, summary).
-- `skipped` (robots, non-HTML, invalid URL) is terminal; `failed` is retried
-- until content_attempts reaches CONTENT_MAX_ATTEMPTS.
--
-- Apply once against the project (idempotent):
--   supabase db push  /  SQL editor  /  MCP execute_sql

ALTER TABLE articles
    ADD COLUMN IF NOT EXISTS content_text TEXT,
    ADD COLUMN IF NOT EXISTS content_status VARCHAR(20) NOT NULL DEFAULT 'pending',
    ADD COLUMN IF NOT EXISTS content_fetched_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS extractor VARCHAR(50),
    ADD COLUMN IF NOT EXISTS content_error VARCHAR(500),
    ADD COLUMN IF NOT EXISTS content_attempts INTEGER NOT NULL DEFAULT 0;

COMMENT ON COLUMN articles.content_text IS
    'Phase 10.1: extracted article body; NULL when extraction failed.';
COMMENT ON COLUMN articles.content_status IS
    'Phase 10.1: pending | full | summary_only | failed | skipped.';
COMMENT ON COLUMN articles.content_attempts IS
    'Phase 10.1: bounded retries for transient content-fetch failures.';

-- The backlog query filters on status; only retryable rows need the partial
-- index. Full rows are the common case and should not pay for it.
CREATE INDEX IF NOT EXISTS idx_articles_content_backlog
    ON articles (content_status, published_at DESC)
    WHERE content_status IN ('pending', 'failed');

-- Resumable backlog: each successful update removes the row from the next
-- result, so re-running the backfill picks up where it stopped.
CREATE OR REPLACE FUNCTION get_articles_for_content_backfill(
    limit_count INT DEFAULT 100,
    p_source TEXT DEFAULT NULL,
    include_failed BOOLEAN DEFAULT FALSE,
    max_attempts INT DEFAULT 3
)
RETURNS TABLE (
    article_id UUID,
    link TEXT,
    summary TEXT,
    source_name TEXT,
    published_at TIMESTAMPTZ,
    content_status TEXT,
    content_attempts INT
)
LANGUAGE sql
STABLE
AS $$
    SELECT a.id,
           COALESCE(a.link, '') AS link,
           COALESCE(a.summary, '') AS summary,
           a.source_name,
           a.published_at,
           a.content_status,
           a.content_attempts
    FROM articles a
    WHERE (
            a.content_status = 'pending'
            OR (include_failed
                AND a.content_status = 'failed'
                AND a.content_attempts < GREATEST(max_attempts, 1))
          )
      AND (p_source IS NULL OR a.source_name = p_source)
    ORDER BY a.published_at DESC NULLS LAST, a.created_at DESC
    LIMIT GREATEST(limit_count, 1);
$$;

GRANT EXECUTE ON FUNCTION
    get_articles_for_content_backfill(INT, TEXT, BOOLEAN, INT) TO anon;

-- Lightweight status counts for the Sources page / CLI summaries.  The
-- articles read policy already permits anon SELECT; security_invoker keeps
-- the view subject to it.
CREATE OR REPLACE VIEW v_content_status_counts
WITH (security_invoker = true) AS
SELECT content_status, COUNT(*)::BIGINT AS article_count
FROM articles
GROUP BY content_status;

GRANT SELECT ON v_content_status_counts TO anon;

-- Verify
SELECT * FROM v_content_status_counts ORDER BY content_status;