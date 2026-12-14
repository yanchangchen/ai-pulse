"""
Supabase DDL and helpers for the quality_evaluations table.

The canonical schema is in `supabase_schema.sql` (run that in the Supabase SQL
editor for new projects).  This module exposes the DDL as a constant so the
page can show it to users for copy-paste, and a small helper to fetch the
evaluation history once the table exists.
"""

import logging
from typing import Callable, List, Dict, Optional

logger = logging.getLogger(__name__)

QUALITY_EVALUATIONS_DDL = """
CREATE TABLE IF NOT EXISTS quality_evaluations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    generated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    lookback_days INT NOT NULL,
    runs_evaluated JSONB NOT NULL,
    threshold FLOAT NOT NULL,
    classifier_score FLOAT NOT NULL,
    faithfulness_score FLOAT NOT NULL,
    uniqueness_score FLOAT NOT NULL,
    grounding_score FLOAT DEFAULT 1.0,
    structural_compliance_score FLOAT DEFAULT 1.0,
    coverage_score FLOAT DEFAULT 1.0,
    temporal_coherence_score FLOAT DEFAULT 1.0,
    per_theme_classifier JSONB,
    recommendations JSONB,
    raw_metrics JSONB
);

CREATE INDEX IF NOT EXISTS idx_quality_evaluations_generated_at
    ON quality_evaluations (generated_at DESC);

ALTER TABLE quality_evaluations ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Public read access for quality_evaluations"
    ON quality_evaluations FOR SELECT
    USING (true);
"""

# DDL for the keyword_suggestions table that backs the new feature
# added in commit 965b112.  Run supabase/migrations/03_keywords.sql once to
# create it on existing projects.
KEYWORD_SUGGESTIONS_DDL = """
CREATE TABLE IF NOT EXISTS keyword_suggestions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    generated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    evaluation_id UUID REFERENCES quality_evaluations(id) ON DELETE SET NULL,
    kind VARCHAR(32) NOT NULL,           -- 'theme_keyword' | 'watchlist_term'
    theme_name VARCHAR(255),             -- NULL for watchlist
    term TEXT NOT NULL,
    suggested_weight INT,                -- 1..3 for theme_keyword, NULL for watchlist
    reason TEXT,
    frequency INT,                       -- raw count from visualiser
    status VARCHAR(32) NOT NULL DEFAULT 'pending',
    UNIQUE(evaluation_id, kind, theme_name, term)
);

CREATE INDEX IF NOT EXISTS idx_keyword_suggestions_status_generated
    ON keyword_suggestions (status, generated_at DESC);

ALTER TABLE keyword_suggestions ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Public read access for keyword_suggestions"
    ON keyword_suggestions FOR SELECT
    USING (true);
"""


def fetch_quality_evaluations(supabase, limit: int = 12) -> List[Dict]:
    """Fetch recent quality_evaluations rows, newest first.

    Returns an empty list if Supabase is unavailable or the table does not
    exist yet.  Never raises — callers should treat empty list as "no eval
    history yet".
    """
    if supabase is None or not supabase.is_available():
        return []
    try:
        response = supabase.client.table("quality_evaluations") \
            .select("*") \
            .order("generated_at", desc=True) \
            .limit(limit) \
            .execute()
        return response.data if response.data else []
    except Exception:
        return []


def insert_quality_evaluation(
    supabase, payload: Dict, on_error: Optional[Callable[[str], None]] = None
) -> Optional[Dict]:
    """Insert a new quality_evaluations row.  Returns the inserted record or
    None on failure (including the case where the table doesn't exist yet).

    Failures are logged at WARNING with the actual error (a bare ``None``
    return used to make a schema mismatch look identical to a network
    blip — that hid a missing-migration failure for weeks).  ``on_error``,
    if given, receives the error message so callers (the evaluation
    checkpoint's awaiting-db state) can surface it in the UI.
    """
    if supabase is None or not supabase.is_available():
        return None
    try:
        response = supabase.client.table("quality_evaluations") \
            .insert(payload) \
            .execute()
        if response.data:
            return response.data[0]
        return None
    except Exception as exc:
        logger.warning("quality_evaluations insert failed: %s", exc)
        if on_error is not None:
            try:
                on_error(str(exc))
            except Exception:  # noqa: BLE001 — never break the insert path
                pass
        return None


def has_evaluation_this_iso_week(supabase) -> bool:
    """Return True if any quality_evaluations row exists with generated_at in
    the current ISO calendar week.  Used by the WeeklyEvaluator to avoid
    double-firing.
    """
    if supabase is None or not supabase.is_available():
        return False
    try:
        from datetime import datetime, timezone, timedelta

        # Compute start of current ISO week (Monday 00:00 UTC)
        now = datetime.now(timezone.utc)
        iso_weekday = now.isocalendar().weekday  # 1..7, Mon=1
        week_start = (now - timedelta(days=iso_weekday - 1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        response = supabase.client.table("quality_evaluations") \
            .select("id") \
            .gte("generated_at", week_start.isoformat()) \
            .limit(1) \
            .execute()
        return bool(response.data)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# keyword_suggestions table
# ---------------------------------------------------------------------------


def insert_keyword_suggestions(
    supabase,
    suggestions: List[Dict],
    evaluation_id: Optional[str] = None,
) -> List[Dict]:
    """Bulk-insert keyword suggestions.  Returns the inserted records or
    an empty list on failure (including when the table does not exist yet).

    Each suggestion is a dict with at least ``kind`` and ``term``.  Optional
    fields: ``theme_name``, ``suggested_weight`` (1..3), ``reason``,
    ``frequency``.  The caller is expected to have already deduped against
    existing theme keywords / watchlist terms.
    """
    if supabase is None or not supabase.is_available():
        return []
    if not suggestions:
        return []
    rows = []
    for s in suggestions:
        row = {
            "kind": s.get("kind", "theme_keyword"),
            "theme_name": s.get("theme_name"),
            "term": s.get("term", "").strip(),
            "suggested_weight": s.get("suggested_weight"),
            "reason": s.get("reason"),
            "frequency": s.get("frequency"),
            "status": s.get("status", "pending"),
        }
        if not row["term"]:
            continue
        if evaluation_id:
            row["evaluation_id"] = evaluation_id
        rows.append(row)
    if not rows:
        return []
    try:
        response = supabase.client.table("keyword_suggestions") \
            .insert(rows) \
            .execute()
        return response.data if response.data else []
    except Exception as exc:
        logger.warning("keyword_suggestions insert failed: %s", exc)
        return []


def update_keyword_suggestion_status(
    supabase, ids: List[str], status: str
) -> int:
    """Update the status ('applied' / 'dismissed' / 'pending') of the given
    keyword_suggestion rows.  Returns the number of rows updated; 0 on
    failure (never raises).
    """
    if not ids or supabase is None or not supabase.is_available():
        return 0
    try:
        response = supabase.client.table("keyword_suggestions") \
            .update({"status": status}) \
            .in_("id", ids) \
            .execute()
        return len(response.data or [])
    except Exception as exc:
        logger.warning("keyword_suggestions status update failed: %s", exc)
        return 0


def fetch_recent_keyword_suggestions(supabase, limit: int = 50) -> List[Dict]:
    """Fetch recent keyword_suggestions rows, newest first.  Returns an
    empty list if Supabase is unavailable or the table doesn't exist yet.
    """
    if supabase is None or not supabase.is_available():
        return []
    try:
        response = supabase.client.table("keyword_suggestions") \
            .select("*") \
            .order("generated_at", desc=True) \
            .limit(limit) \
            .execute()
        return response.data if response.data else []
    except Exception:
        return []


def fetch_keyword_suggestions_by_status(
    supabase,
    statuses: List[str],
    limit: int = 1000,
) -> List[Dict]:
    """Fetch keyword_suggestions rows with one of the given statuses,
    newest first.  Returns an empty list if Supabase is unavailable or the
    query fails (never raises).  Used for insert-time dedupe — the default
    limit of 1000 rides the (status, generated_at) index and is far larger
    than fetch_recent's UI-oriented 50.
    """
    if supabase is None or not supabase.is_available():
        return []
    if not statuses:
        return []
    try:
        response = supabase.client.table("keyword_suggestions") \
            .select("kind, theme_name, term, status") \
            .in_("status", statuses) \
            .order("generated_at", desc=True) \
            .limit(limit) \
            .execute()
        return response.data if response.data else []
    except Exception:
        return []


def update_keyword_suggestion_status_by_terms(
    supabase,
    terms: List[str],
    status: str,
    kind: str = "watchlist_term",
) -> int:
    """Update the status of keyword_suggestions rows matching the given
    kind and terms (exact, case-sensitive — callers pass terms verbatim
    from the same evaluation's rows).  Returns the number of rows updated;
    0 on failure (never raises).  Serves the fresh-result panel, which has
    DB rows but no row ids to hand.
    """
    if not terms or supabase is None or not supabase.is_available():
        return 0
    try:
        response = supabase.client.table("keyword_suggestions") \
            .update({"status": status}) \
            .eq("kind", kind) \
            .in_("term", terms) \
            .execute()
        return len(response.data or [])
    except Exception as exc:
        logger.warning("keyword_suggestions status-by-terms update failed: %s", exc)
        return 0


def filter_keyword_rows_for_insert(
    supabase,
    rows: List[Dict],
    active_rows: Optional[List[Dict]] = None,
) -> List[Dict]:
    """Dedupe keyword_suggestion rows before they are inserted.

    Drops a PENDING row when:
      - its term is already a keyword of ANY theme (case-insensitive;
        the themes dict is base + overlay merged), or
      - it is a watchlist_term with a non-dismissed row already in the
        keyword_suggestions table, or
      - it is a theme_keyword with an existing (theme_name, term) row, or
      - it duplicates another row in the incoming batch (same rule per kind).

    Rows with another status (e.g. the classifier's ``auto_applied`` audit
    records, whose terms are by definition already in THEMES) pass through
    untouched.

    When ``active_rows`` is None the table is fetched via
    fetch_keyword_suggestions_by_status(); a failed fetch is treated as
    "no DB info" so only theme-keyword filtering applies (never raises —
    safe even with mock supabase clients).
    """
    if not rows:
        return []
    try:
        from config.themes import get_all_keywords
        theme_kw = get_all_keywords()
    except Exception:
        theme_kw = set()

    if active_rows is None:
        try:
            active_rows = fetch_keyword_suggestions_by_status(
                supabase, ["pending", "applied", "auto_applied"]
            )
            active_watch = {
                (r.get("term") or "").strip().lower()
                for r in (active_rows or [])
                if r.get("kind") == "watchlist_term"
            }
            active_theme = {
                (r.get("theme_name"), (r.get("term") or "").strip().lower())
                for r in (active_rows or [])
                if r.get("kind") == "theme_keyword"
            }
        except Exception:
            # Unusable DB response (including mock clients) — treat as no
            # DB info; only theme-keyword filtering applies.
            active_watch = set()
            active_theme = set()
    else:
        active_watch = {
            (r.get("term") or "").strip().lower()
            for r in (active_rows or [])
            if r.get("kind") == "watchlist_term"
        }
        active_theme = {
            (r.get("theme_name"), (r.get("term") or "").strip().lower())
            for r in (active_rows or [])
            if r.get("kind") == "theme_keyword"
        }

    out: List[Dict] = []
    seen_watch: set = set()
    seen_theme: set = set()
    for row in rows:
        if row.get("status", "pending") != "pending":
            # Audit records (auto_applied) — not suggestions; pass through.
            out.append(row)
            continue
        term = (row.get("term") or "").strip()
        term_lower = term.lower()
        if not term_lower or term_lower in theme_kw:
            continue
        kind = row.get("kind", "theme_keyword")
        if kind == "watchlist_term":
            if term_lower in active_watch or term_lower in seen_watch:
                continue
            seen_watch.add(term_lower)
        else:
            key = (row.get("theme_name"), term_lower)
            if key in active_theme or key in seen_theme:
                continue
            seen_theme.add(key)
        out.append(row)
    return out
