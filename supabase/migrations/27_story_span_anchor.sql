-- Phase 12.1 fix loop, part 2 — anchor the story span cap at founding.
--
-- refresh_story_stats recomputed first_seen from members, so an article
-- joining via the ±72h ingest tolerance with an EARLIER run_date moved
-- first_seen backward — and the matcher's span guard (story age <= 14d at
-- the incoming run_date) anchors on first_seen.  Each backward join reset
-- the age budget: a slow ratchet that let one story reach a 17-day span.
--
-- Fix: first_seen is the FOUNDING date and never moves earlier.  With the
-- matcher guard (run_date <= first_seen + max_span_days), last_seen can then
-- never exceed first_seen + max_span_days, so story spans are hard-bounded.
-- Detaching the earliest member keeps the founding date (conservative).
-- Merges keep the target's founding date; the recluster planner's span guard
-- (core/story_clusterer.py) checks the combined span before merging.
--
-- Apply once against the project (idempotent):
--   SQL editor  /  supabase db push

CREATE OR REPLACE FUNCTION refresh_story_stats(p_story_id UUID)
RETURNS VOID
LANGUAGE plpgsql
SECURITY INVOKER
AS $$
BEGIN
    UPDATE stories s SET
        article_count = sub.n,
        source_count  = sub.src,
        -- first_seen anchored at founding (see header) — never recomputed.
        last_seen     = GREATEST(s.last_seen, COALESCE(sub.last_d, s.last_seen)),
        centroid      = COALESCE(sub.centroid, s.centroid),
        updated_at    = NOW()
    FROM (
        SELECT COUNT(*)                          AS n,
               COUNT(DISTINCT a.source_name)     AS src,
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

-- Existing violators (e.g. the 17-day ratcheted story) are handled by
-- `python backfill_stories.py --repair`: dissolve -> guarded re-drain.