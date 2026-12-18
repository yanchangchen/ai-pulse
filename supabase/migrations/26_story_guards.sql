-- Phase 12.1 fix loop — anti-runaway guards for story assignment.
--
-- The first backfill (2026-12-18) exposed a centroid-drift black hole: a
-- daily newsletter ("The Download") chained into its founding story every
-- day inside the 72h window; last_seen kept refreshing, the centroid drifted
-- toward "generic AI news", and the story absorbed 1,123 articles from 35
-- sources over 4.5 months.  30 stories violated event boundaries, holding
-- 2,034 articles (23% of the archive).
--
-- Three conservative guards (prefer under-merging, ROADMAP_V2 §7):
--   1. SPAN CAP — a story stops accepting members once it is older than
--      p_max_span_days (14) at the incoming article's run_date.  News events
--      are bounded; long sagas become successive stories (under-merge).
--   2. PER-SOURCE CAP — a story accepts at most p_max_per_source (10)
--      articles from any one source.  The 11th Verge article adds no
--      corroboration; recurring same-source series found new stories.
--   3. REPAIR — dissolve_story() returns a runaway story's members to the
--      assignment backlog (status 'dissolved'); the chronological re-drain
--      regroups them under the fixed matcher.  get_story_violators() finds
--      the repair set.
--
-- The recluster merge planner additionally skips merges whose combined
-- story span would exceed the cap (client-side, core/story_clusterer.py).
--
-- Apply once against the project (idempotent):
--   supabase db push  /  SQL editor  /  MCP execute_sql (read-only MCP: SQL editor)

-- Signature change: drop the 4-arg matcher, recreate with guard params.
DROP FUNCTION IF EXISTS match_story_for_article(vector, DATE, INT, FLOAT);

CREATE OR REPLACE FUNCTION match_story_for_article(
    query_embedding vector(768),
    p_run_date DATE,
    p_window_hours INT DEFAULT 72,
    p_min_similarity FLOAT DEFAULT 0.78,
    p_source_name TEXT DEFAULT NULL,
    p_max_span_days INT DEFAULT 14,
    p_max_per_source INT DEFAULT 10
)
RETURNS TABLE (
    story_id UUID,
    canonical_title TEXT,
    similarity FLOAT,
    article_count INT,
    source_count INT,
    last_seen DATE
)
LANGUAGE sql
STABLE
AS $$
    SELECT s.id,
           s.canonical_title,
           1 - (s.centroid::vector(768) <=> query_embedding) AS similarity,
           s.article_count,
           s.source_count,
           s.last_seen
    FROM stories s
    WHERE s.status = 'active'
      AND s.centroid IS NOT NULL
      AND s.last_seen  >= (p_run_date - make_interval(hours => p_window_hours))::date
      AND s.first_seen <= (p_run_date + make_interval(hours => p_window_hours))::date
      -- Guard 1: event lifecycle — the story must be <= p_max_span_days old
      -- at the incoming article's run_date (0 disables).
      AND (p_max_span_days <= 0
           OR s.first_seen >= (p_run_date - make_interval(days => p_max_span_days))::date)
      -- Guard 2: per-source membership cap (0 disables; NULL source skips).
      AND (p_max_per_source <= 0
           OR p_source_name IS NULL
           OR (SELECT COUNT(*) FROM articles a2
                WHERE a2.story_id = s.id
                  AND a2.source_name = p_source_name) < p_max_per_source)
      AND 1 - (s.centroid::vector(768) <=> query_embedding) >= p_min_similarity
    ORDER BY s.centroid::vector(768) <=> query_embedding
    LIMIT 1;
$$;

GRANT EXECUTE ON FUNCTION match_story_for_article(vector, DATE, INT, FLOAT, TEXT, INT, INT) TO anon;

-- ---------------------------------------------------------------------
-- get_story_violators — the repair set
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION get_story_violators(
    p_max_span_days INT DEFAULT 14,
    p_max_articles INT DEFAULT 100,
    p_max_per_source INT DEFAULT 10
)
RETURNS TABLE (
    story_id UUID,
    canonical_title TEXT,
    article_count INT,
    span_days INT,
    max_source_count BIGINT,
    reasons TEXT[]
)
LANGUAGE sql
STABLE
AS $$
    WITH per_source AS (
        SELECT a.story_id, MAX(n) AS max_n
        FROM (
            SELECT story_id, source_name, COUNT(*) AS n
            FROM articles
            WHERE story_id IS NOT NULL
            GROUP BY story_id, source_name
        ) a
        GROUP BY a.story_id
    )
    SELECT s.id,
           s.canonical_title,
           s.article_count,
           (s.last_seen - s.first_seen) AS span_days,
           COALESCE(ps.max_n, 0) AS max_source_count,
           ARRAY_REMOVE(ARRAY[
               CASE WHEN p_max_span_days > 0 AND s.last_seen - s.first_seen > p_max_span_days
                    THEN 'span' END,
               CASE WHEN p_max_articles > 0 AND s.article_count > p_max_articles
                    THEN 'size' END,
               CASE WHEN p_max_per_source > 0 AND COALESCE(ps.max_n, 0) > p_max_per_source
                    THEN 'per_source' END
           ], NULL) AS reasons
    FROM stories s
    LEFT JOIN per_source ps ON ps.story_id = s.id
    WHERE s.status = 'active'
      AND (
          (p_max_span_days > 0 AND s.last_seen - s.first_seen > p_max_span_days)
          OR (p_max_articles > 0 AND s.article_count > p_max_articles)
          OR (p_max_per_source > 0 AND COALESCE(ps.max_n, 0) > p_max_per_source)
      );
$$;

GRANT EXECUTE ON FUNCTION get_story_violators(INT, INT, INT) TO anon;

-- ---------------------------------------------------------------------
-- dissolve_story — repair: members back to the backlog, row kept for audit
-- ---------------------------------------------------------------------
-- Refuses when the story is the TARGET of a live (not undone) merge —
-- unmerge first, so the audit log never points at a dissolved target.
CREATE OR REPLACE FUNCTION dissolve_story(p_story_id UUID)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY INVOKER
AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM stories WHERE id = p_story_id AND status = 'active') THEN
        IF EXISTS (SELECT 1 FROM story_merges
                    WHERE target_story_id = p_story_id AND NOT undone) THEN
            RETURN FALSE;
        END IF;
        UPDATE articles SET story_id = NULL WHERE story_id = p_story_id;
        UPDATE stories
           SET status = 'dissolved', article_count = 0, source_count = 0,
               updated_at = NOW()
         WHERE id = p_story_id;
        RETURN TRUE;
    END IF;
    RETURN FALSE;
END;
$$;

GRANT EXECUTE ON FUNCTION dissolve_story(UUID) TO anon;

COMMENT ON COLUMN stories.status IS
    'active | merged | dissolved; merged/dissolved rows are kept for stable id mapping and audit.';

-- Verify
SELECT * FROM get_story_violators();