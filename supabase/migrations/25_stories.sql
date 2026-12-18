-- Phase 12.1 — News structure: story clusters over the article stream.
--
-- Articles become events.  A story is a group of articles reporting the same
-- news event, built from the EXISTING article-level teaser embeddings
-- (article_embeddings, 100% @cf/baai/bge-base-en-v1.5 — one comparable
-- 768-dim space).  Stories are a GROUPING layer, never a replacement for
-- evidence: the article stays the citation unit (ROADMAP_V2 §7 risk note).
--
-- Assignment (core/story_clusterer.py):
--   incremental — each unassigned article joins the nearest active story
--   centroid within a ±72h run_date window when cosine >= 0.78, else founds
--   a new story.  Chronological processing (oldest run_date first) keeps the
--   window semantics honest during backfill.
--   nightly — HDBSCAN recluster over a recent window proposes MERGES only
--   (stable id mapping by member overlap); every merge is logged in
--   story_merges and reversible (wrong merges are worse than no merges).
--
-- Centroids are recomputed from member embeddings on every attach / merge /
-- detach (AVG over article_embeddings) — exact, no running-mean drift.
-- halfvec(768) storage mirrors article_chunks (Phase 10.2 storage posture);
-- NO HNSW index: the active-story set is small (hundreds), so an exact scan
-- is milliseconds — same decision as 23_article_chunks.sql.
--
-- Pre-migration deployments degrade to no clustering: every RPC wrapper in
-- core/supabase_client.py returns empty/None and the ingest hook is a no-op.
--
-- Apply once against the project (idempotent):
--   supabase db push  /  SQL editor  /  MCP execute_sql

CREATE EXTENSION IF NOT EXISTS vector;

-- ---------------------------------------------------------------------
-- stories
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS stories (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    canonical_title TEXT NOT NULL,
    centroid halfvec(768),
    first_seen DATE NOT NULL,
    last_seen DATE NOT NULL,
    article_count INTEGER NOT NULL DEFAULT 0,
    source_count INTEGER NOT NULL DEFAULT 0,
    theme_name TEXT,
    -- active | merged (merged rows keep their id for stable mapping/audit)
    status TEXT NOT NULL DEFAULT 'active',
    key_entities JSONB NOT NULL DEFAULT '[]'::jsonb,
    merged_into UUID REFERENCES stories(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

COMMENT ON TABLE stories IS
    'Phase 12.1: story clusters — groups of articles reporting the same news event.';
COMMENT ON COLUMN stories.centroid IS
    'AVG of member article_embeddings.embedding (halfvec cast); recomputed on attach/merge/detach.';
COMMENT ON COLUMN stories.status IS
    'active | merged; merged rows are kept for stable id mapping and unmerge audit.';

CREATE INDEX IF NOT EXISTS idx_stories_last_seen ON stories (last_seen DESC);
CREATE INDEX IF NOT EXISTS idx_stories_status ON stories (status);
CREATE INDEX IF NOT EXISTS idx_stories_theme ON stories (theme_name);

ALTER TABLE stories ENABLE ROW LEVEL SECURITY;

-- Same public posture as article_chunks (single-user app); Phase 15.1
-- tightens this fleet-wide.
DROP POLICY IF EXISTS "Public read access for stories" ON stories;
CREATE POLICY "Public read access for stories"
    ON stories FOR SELECT USING (true);

DROP POLICY IF EXISTS "Public insert access for stories" ON stories;
CREATE POLICY "Public insert access for stories"
    ON stories FOR INSERT WITH CHECK (true);

DROP POLICY IF EXISTS "Public update access for stories" ON stories;
CREATE POLICY "Public update access for stories"
    ON stories FOR UPDATE USING (true) WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE ON stories TO anon;

-- ---------------------------------------------------------------------
-- articles.story_id
-- ---------------------------------------------------------------------
ALTER TABLE articles
    ADD COLUMN IF NOT EXISTS story_id UUID REFERENCES stories(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_articles_story_id ON articles (story_id);

COMMENT ON COLUMN articles.story_id IS
    'Phase 12.1: the story this article belongs to (NULL = not yet assigned).';

-- ---------------------------------------------------------------------
-- story_merges — reversible merge audit log (manual + recluster)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS story_merges (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_story_id UUID NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    target_story_id UUID NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    article_ids UUID[] NOT NULL DEFAULT '{}',
    origin TEXT NOT NULL DEFAULT 'manual',   -- manual | recluster
    created_at TIMESTAMPTZ DEFAULT NOW(),
    undone BOOLEAN NOT NULL DEFAULT FALSE,
    undone_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_story_merges_created_at
    ON story_merges (created_at DESC);

ALTER TABLE story_merges ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Public read access for story_merges" ON story_merges;
CREATE POLICY "Public read access for story_merges"
    ON story_merges FOR SELECT USING (true);

DROP POLICY IF EXISTS "Public insert access for story_merges" ON story_merges;
CREATE POLICY "Public insert access for story_merges"
    ON story_merges FOR INSERT WITH CHECK (true);

DROP POLICY IF EXISTS "Public update access for story_merges" ON story_merges;
CREATE POLICY "Public update access for story_merges"
    ON story_merges FOR UPDATE USING (true) WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE ON story_merges TO anon;

-- ---------------------------------------------------------------------
-- refresh_story_stats — recompute a story's aggregate fields from members
-- ---------------------------------------------------------------------
-- Exact recomputation (no running-mean drift): centroid = AVG of member
-- embeddings, counts/dates from the member set.  An emptied story keeps its
-- last centroid/dates and shows count 0 (the recluster/merge tooling decides
-- its fate; nothing is silently deleted).
CREATE OR REPLACE FUNCTION refresh_story_stats(p_story_id UUID)
RETURNS VOID
LANGUAGE plpgsql
SECURITY INVOKER
AS $$
BEGIN
    UPDATE stories s SET
        article_count = sub.n,
        source_count  = sub.src,
        first_seen    = COALESCE(sub.first_d, s.first_seen),
        last_seen     = COALESCE(sub.last_d, s.last_seen),
        centroid      = COALESCE(sub.centroid, s.centroid),
        updated_at    = NOW()
    FROM (
        SELECT COUNT(*)                          AS n,
               COUNT(DISTINCT a.source_name)     AS src,
               MIN(COALESCE(tr.run_date, a.created_at::date)) AS first_d,
               MAX(COALESCE(tr.run_date, a.created_at::date)) AS last_d,
               AVG(e.embedding::halfvec(768))    AS centroid
        FROM articles a
        LEFT JOIN article_embeddings e ON e.article_id = a.id
        LEFT JOIN trend_runs tr ON a.run_id = tr.id
        WHERE a.story_id = p_story_id
    ) sub
    WHERE s.id = p_story_id;
END;
$$;

GRANT EXECUTE ON FUNCTION refresh_story_stats(UUID) TO anon;

-- ---------------------------------------------------------------------
-- get_unassigned_articles — the resumable assignment backlog
-- ---------------------------------------------------------------------
-- Articles WITH an embedding but no story, OLDEST run_date first: the
-- incremental 72h-window semantics require chronological processing, and an
-- article drops out the moment it is assigned (the table is the checkpoint —
-- same pattern as get_unembedded_articles).
CREATE OR REPLACE FUNCTION get_unassigned_articles(limit_count INT DEFAULT 500)
RETURNS TABLE (
    article_id UUID,
    run_date DATE,
    title TEXT,
    summary TEXT,
    theme_name TEXT,
    source_name TEXT,
    link TEXT,
    content_hash TEXT,
    published_at TIMESTAMPTZ,
    embedding vector(768)
)
LANGUAGE sql
STABLE
AS $$
    SELECT a.id,
           COALESCE(tr.run_date, a.created_at::date) AS run_date,
           a.title,
           COALESCE(a.summary, '') AS summary,
           a.theme_name,
           a.source_name,
           a.link,
           a.content_hash,
           a.published_at,
           e.embedding
    FROM articles a
    JOIN article_embeddings e ON e.article_id = a.id
    LEFT JOIN trend_runs tr ON a.run_id = tr.id
    WHERE a.story_id IS NULL
    ORDER BY COALESCE(tr.run_date, a.created_at::date) ASC, a.created_at ASC
    LIMIT GREATEST(limit_count, 1);
$$;

GRANT EXECUTE ON FUNCTION get_unassigned_articles(INT) TO anon;

-- ---------------------------------------------------------------------
-- match_story_for_article — nearest active centroid within the window
-- ---------------------------------------------------------------------
-- Exact scan over active stories (small set; no HNSW — see header).  The
-- window is symmetric (±p_window_hours around the article's run_date):
-- last_seen bounds the past, first_seen tolerates slightly out-of-order
-- ingest.  halfvec centroid is cast to vector so it shares the query's
-- operator space (pgvector: CAST(halfvec AS vector) is exact).
CREATE OR REPLACE FUNCTION match_story_for_article(
    query_embedding vector(768),
    p_run_date DATE,
    p_window_hours INT DEFAULT 72,
    p_min_similarity FLOAT DEFAULT 0.78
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
      AND 1 - (s.centroid::vector(768) <=> query_embedding) >= p_min_similarity
    ORDER BY s.centroid::vector(768) <=> query_embedding
    LIMIT 1;
$$;

GRANT EXECUTE ON FUNCTION match_story_for_article(vector, DATE, INT, FLOAT) TO anon;

-- ---------------------------------------------------------------------
-- create_story_from_article — found a new story from one article
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION create_story_from_article(p_article_id UUID)
RETURNS UUID
LANGUAGE plpgsql
SECURITY INVOKER
AS $$
DECLARE
    v_story_id UUID;
    v_run_date DATE;
BEGIN
    SELECT COALESCE(tr.run_date, a.created_at::date) INTO v_run_date
    FROM articles a
    LEFT JOIN trend_runs tr ON a.run_id = tr.id
    WHERE a.id = p_article_id;

    IF v_run_date IS NULL THEN
        RETURN NULL;
    END IF;

    INSERT INTO stories (
        canonical_title, centroid, first_seen, last_seen,
        article_count, source_count, theme_name, key_entities
    )
    SELECT a.title,
           e.embedding::halfvec(768),
           v_run_date, v_run_date,
           1, 1,
           a.theme_name,
           '[]'::jsonb
    FROM articles a
    JOIN article_embeddings e ON e.article_id = a.id
    WHERE a.id = p_article_id
    RETURNING id INTO v_story_id;

    IF v_story_id IS NULL THEN
        RETURN NULL;   -- no embedding: article stays in the backlog
    END IF;

    UPDATE articles SET story_id = v_story_id WHERE id = p_article_id;
    RETURN v_story_id;
END;
$$;

GRANT EXECUTE ON FUNCTION create_story_from_article(UUID) TO anon;

-- ---------------------------------------------------------------------
-- attach_article_to_story — join an existing story (stats recomputed)
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION attach_article_to_story(
    p_story_id UUID,
    p_article_id UUID
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY INVOKER
AS $$
DECLARE
    v_old_story UUID;
BEGIN
    SELECT story_id INTO v_old_story FROM articles WHERE id = p_article_id;
    IF NOT FOUND THEN
        RETURN FALSE;
    END IF;
    IF v_old_story IS NOT DISTINCT FROM p_story_id THEN
        RETURN TRUE;   -- idempotent
    END IF;

    UPDATE articles SET story_id = p_story_id WHERE id = p_article_id;
    PERFORM refresh_story_stats(p_story_id);
    IF v_old_story IS NOT NULL THEN
        PERFORM refresh_story_stats(v_old_story);
    END IF;
    RETURN TRUE;
END;
$$;

GRANT EXECUTE ON FUNCTION attach_article_to_story(UUID, UUID) TO anon;

-- ---------------------------------------------------------------------
-- merge_stories — move every member of source into target, reversibly
-- ---------------------------------------------------------------------
-- The moved article ids are logged so unmerge_story can restore exactly the
-- original membership.  Source keeps its row (status 'merged', merged_into
-- target) for stable id mapping.
CREATE OR REPLACE FUNCTION merge_stories(
    p_source_id UUID,
    p_target_id UUID,
    p_origin TEXT DEFAULT 'manual'
)
RETURNS UUID
LANGUAGE plpgsql
SECURITY INVOKER
AS $$
DECLARE
    v_merge_id UUID;
    v_article_ids UUID[];
    v_status TEXT;
BEGIN
    IF p_source_id = p_target_id THEN
        RETURN NULL;
    END IF;
    SELECT status INTO v_status FROM stories WHERE id = p_source_id;
    IF v_status IS NULL OR v_status <> 'active' THEN
        RETURN NULL;
    END IF;
    PERFORM 1 FROM stories WHERE id = p_target_id AND status = 'active';
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    SELECT ARRAY(SELECT id FROM articles WHERE story_id = p_source_id)
      INTO v_article_ids;

    INSERT INTO story_merges (source_story_id, target_story_id, article_ids, origin)
    VALUES (p_source_id, p_target_id, v_article_ids, p_origin)
    RETURNING id INTO v_merge_id;

    UPDATE articles SET story_id = p_target_id WHERE story_id = p_source_id;
    UPDATE stories
       SET status = 'merged', merged_into = p_target_id,
           article_count = 0, source_count = 0, updated_at = NOW()
     WHERE id = p_source_id;
    PERFORM refresh_story_stats(p_target_id);

    RETURN v_merge_id;
END;
$$;

GRANT EXECUTE ON FUNCTION merge_stories(UUID, UUID, TEXT) TO anon;

-- ---------------------------------------------------------------------
-- unmerge_story — restore the logged membership
-- ---------------------------------------------------------------------
-- Only articles STILL in the target are moved back — later manual moves are
-- never clobbered.
CREATE OR REPLACE FUNCTION unmerge_story(p_merge_id UUID)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY INVOKER
AS $$
DECLARE
    v_merge story_merges%ROWTYPE;
BEGIN
    SELECT * INTO v_merge FROM story_merges WHERE id = p_merge_id;
    IF NOT FOUND OR v_merge.undone THEN
        RETURN FALSE;
    END IF;

    UPDATE articles
       SET story_id = v_merge.source_story_id
     WHERE id = ANY(v_merge.article_ids)
       AND story_id = v_merge.target_story_id;

    UPDATE stories
       SET status = 'active', merged_into = NULL, updated_at = NOW()
     WHERE id = v_merge.source_story_id;

    PERFORM refresh_story_stats(v_merge.source_story_id);
    PERFORM refresh_story_stats(v_merge.target_story_id);

    UPDATE story_merges
       SET undone = TRUE, undone_at = NOW()
     WHERE id = p_merge_id;
    RETURN TRUE;
END;
$$;

GRANT EXECUTE ON FUNCTION unmerge_story(UUID) TO anon;

-- ---------------------------------------------------------------------
-- detach_article_from_story — manual repair: drop a wrong member
-- ---------------------------------------------------------------------
-- The article returns to the assignment backlog (story_id NULL) and will be
-- re-matched on the next pass; the story's stats are recomputed.
CREATE OR REPLACE FUNCTION detach_article_from_story(p_article_id UUID)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY INVOKER
AS $$
DECLARE
    v_old_story UUID;
BEGIN
    SELECT story_id INTO v_old_story FROM articles WHERE id = p_article_id;
    IF NOT FOUND OR v_old_story IS NULL THEN
        RETURN FALSE;
    END IF;

    UPDATE articles SET story_id = NULL WHERE id = p_article_id;
    PERFORM refresh_story_stats(v_old_story);
    RETURN TRUE;
END;
$$;

GRANT EXECUTE ON FUNCTION detach_article_from_story(UUID) TO anon;

-- ---------------------------------------------------------------------
-- get_story_articles — members with explainability (cosine to centroid)
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION get_story_articles(p_story_id UUID)
RETURNS TABLE (
    article_id UUID,
    title TEXT,
    source_name TEXT,
    theme_name TEXT,
    link TEXT,
    run_date DATE,
    published_at TIMESTAMPTZ,
    similarity FLOAT
)
LANGUAGE sql
STABLE
AS $$
    SELECT a.id,
           a.title,
           a.source_name,
           a.theme_name,
           a.link,
           COALESCE(tr.run_date, a.created_at::date) AS run_date,
           a.published_at,
           1 - (e.embedding <=> s.centroid::vector(768)) AS similarity
    FROM articles a
    JOIN stories s ON s.id = p_story_id
    LEFT JOIN article_embeddings e ON e.article_id = a.id
    LEFT JOIN trend_runs tr ON a.run_id = tr.id
    WHERE a.story_id = p_story_id
    ORDER BY COALESCE(tr.run_date, a.created_at::date) DESC, a.created_at DESC;
$$;

GRANT EXECUTE ON FUNCTION get_story_articles(UUID) TO anon;

-- ---------------------------------------------------------------------
-- get_story_window_articles — the recluster input window
-- ---------------------------------------------------------------------
-- Assigned AND unassigned articles with embeddings since p_since; the
-- recluster maps HDBSCAN clusters onto existing stories by member overlap.
CREATE OR REPLACE FUNCTION get_story_window_articles(
    p_since DATE,
    p_limit INT DEFAULT 5000
)
RETURNS TABLE (
    article_id UUID,
    story_id UUID,
    run_date DATE,
    title TEXT,
    source_name TEXT,
    theme_name TEXT,
    embedding vector(768)
)
LANGUAGE sql
STABLE
AS $$
    SELECT a.id,
           a.story_id,
           COALESCE(tr.run_date, a.created_at::date) AS run_date,
           a.title,
           a.source_name,
           a.theme_name,
           e.embedding
    FROM articles a
    JOIN article_embeddings e ON e.article_id = a.id
    LEFT JOIN trend_runs tr ON a.run_id = tr.id
    WHERE COALESCE(tr.run_date, a.created_at::date) >= p_since
    ORDER BY COALESCE(tr.run_date, a.created_at::date) ASC, a.id ASC
    LIMIT GREATEST(p_limit, 1);
$$;

GRANT EXECUTE ON FUNCTION get_story_window_articles(DATE, INT) TO anon;

-- ---------------------------------------------------------------------
-- v_story_backlog — gate + health numbers in one cheap read
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_story_backlog
WITH (security_invoker = true) AS
SELECT
    (SELECT COUNT(*) FROM stories)::BIGINT                              AS total_stories,
    (SELECT COUNT(*) FROM stories WHERE status = 'active')::BIGINT      AS active_stories,
    (SELECT COUNT(*) FROM stories WHERE status = 'merged')::BIGINT      AS merged_stories,
    (SELECT COUNT(*) FROM articles WHERE story_id IS NOT NULL)::BIGINT  AS assigned_articles,
    (SELECT COUNT(*) FROM articles a
       JOIN article_embeddings e ON e.article_id = a.id
      WHERE a.story_id IS NULL)::BIGINT                                 AS unassigned_articles,
    (SELECT COUNT(*) FROM stories
      WHERE status = 'active' AND source_count >= 2)::BIGINT            AS corroborated_stories,
    (SELECT ROUND(AVG(article_count), 2) FROM stories
      WHERE status = 'active' AND article_count > 0)                    AS avg_articles_per_story;

GRANT SELECT ON v_story_backlog TO anon;

-- Verify
SELECT * FROM v_story_backlog;

-- Rollback (destructive — only with a verified backup):
--   ALTER TABLE articles DROP COLUMN IF EXISTS story_id;
--   DROP TABLE IF EXISTS story_merges;
--   DROP TABLE IF EXISTS stories;