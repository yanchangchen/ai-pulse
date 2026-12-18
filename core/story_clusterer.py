"""Story clustering (Phase 12.1 — news structure).

Turns the article stream into stories: groups of articles reporting the same
news event, built on the EXISTING article-level teaser embeddings
(``article_embeddings`` — one comparable 768-dim Cloudflare BGE space).
Stories are a grouping layer, never a replacement for evidence: the article
stays the citation unit.

Two assignment paths, one schema (migration 25_stories.sql):

* **Incremental** (``assign_unassigned_articles``) — each unassigned article,
  in chronological order, joins the nearest active story centroid within a
  ±72h run_date window when cosine >= ``story_match_threshold`` (0.78), else
  founds a new story.  All matching/attaching happens in SQL RPCs so the
  centroid recomputation (AVG of member embeddings) is exact and atomic.
* **Nightly recluster** (``recluster_stories``) — HDBSCAN over a recent
  window proposes MERGES only, with stable id mapping by member overlap
  (union-find over co-clustered stories; dominant story keeps its id).
  Every merge is logged in ``story_merges`` and reversible via
  ``unmerge_story`` — wrong merges are worse than no merges, so the manual
  unmerge path is a first-class part of the design.

Resumability is the database: ``articles.story_id IS NULL`` is the backlog
(``get_unassigned_articles``), so a re-run picks up where it stopped.
Everything here is best-effort: offline Supabase, a missing migration, or a
missing scikit-learn degrade to a skipped step, never a failed run.
"""
import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

RECLUSTER_STATE_KEY = "story_recluster_state"


def _get_manager(manager=None):
    """Injected manager or the singleton; None when unavailable."""
    if manager is not None:
        return manager if manager.is_available() else None
    try:
        from core.supabase_client import get_supabase_manager

        m = get_supabase_manager()
        return m if m and m.is_available() else None
    except Exception as e:
        logger.debug("Story clustering skipped (no Supabase manager): %s", e)
        return None


def assign_unassigned_articles(
    limit: Optional[int] = None,
    manager=None,
    progress=None,
    dry_run: bool = False,
) -> Dict:
    """Assign up to ``limit`` backlog articles to stories (chronological).

    Returns ``{"processed", "assigned", "created"}``.  Never raises: the kill
    switch, offline Supabase, and the pre-migration RPC all degrade to zeros.
    A match-RPC failure is indistinguishable from "no match" and founds a new
    story — the conservative direction (under-merging; the recluster and the
    manual merge tool close duplicates later).
    """
    from config.settings import get_story_settings

    settings = get_story_settings()
    if not settings.get("story_clustering_enabled", True):
        return {"processed": 0, "assigned": 0, "created": 0}
    manager = _get_manager(manager)
    if manager is None:
        return {"processed": 0, "assigned": 0, "created": 0}

    if limit is None:
        limit = int(settings.get("story_assign_limit", 300))
    threshold = float(settings.get("story_match_threshold", 0.78))
    window_hours = int(settings.get("story_match_window_hours", 72))

    rows = manager.get_unassigned_articles(limit=max(1, int(limit)))
    assigned = created = 0
    for i, row in enumerate(rows):
        article_id = row.get("article_id")
        if not article_id:
            continue
        match = manager.match_story_for_article(
            row.get("embedding") or [],
            row.get("run_date") or "",
            window_hours=window_hours,
            min_similarity=threshold,
            source_name=row.get("source_name"),
            max_span_days=int(settings.get("story_max_span_days", 14)),
            max_per_source=int(settings.get("story_max_per_source", 10)),
        )
        if dry_run:
            if match:
                assigned += 1
            else:
                created += 1
            continue
        if match and match.get("story_id"):
            if manager.attach_article_to_story(match["story_id"], article_id):
                assigned += 1
        else:
            if manager.create_story_from_article(article_id):
                created += 1
        if progress and (i + 1) % 50 == 0:
            progress(f"[STORY] Assigned {i + 1}/{len(rows)} article(s)...")

    return {"processed": len(rows), "assigned": assigned, "created": created}


def backfill_stories(
    total_limit: int = 0,
    batch_size: int = 500,
    dry_run: bool = False,
    progress=None,
    manager=None,
) -> Dict:
    """Drain the assignment backlog until empty (or ``total_limit`` reached).

    Each pass assigns at most one batch then re-queries, so the loop
    terminates the moment the backlog is empty and a re-run resumes exactly
    where it stopped (the database is the checkpoint).
    """
    totals = {"processed": 0, "assigned": 0, "created": 0}
    while True:
        remaining = (total_limit - totals["processed"]) if total_limit else batch_size
        if remaining <= 0:
            break
        stats = assign_unassigned_articles(
            limit=min(batch_size, remaining),
            manager=manager,
            progress=progress,
            dry_run=dry_run,
        )
        if not stats.get("processed"):
            break
        for key in totals:
            totals[key] += stats.get(key, 0)
        if dry_run:
            # Dry runs never shrink the backlog — one batch is the sample.
            break
        if stats.get("assigned", 0) + stats.get("created", 0) == 0:
            # Reads work but no write landed (persistent RPC failure): stop
            # rather than spin; a re-run resumes from the same backlog.
            logger.warning(
                "Story backfill: no assignments landed this pass — stopping "
                "(re-run to resume)."
            )
            break
        if total_limit and totals["processed"] >= total_limit:
            break
    return totals


# ---------------------------------------------------------------------------
# Nightly recluster — HDBSCAN, merge-only, stable ids
# ---------------------------------------------------------------------------

def plan_recluster_merges(
    rows: List[Dict],
    labels: List[int],
    story_meta: Optional[Dict[str, Dict]] = None,
    max_span_days: int = 0,
) -> List[Dict]:
    """Pure merge planner: map HDBSCAN clusters onto existing stories.

    ``rows`` carry ``article_id`` / ``story_id`` (None = unassigned) /
    ``run_date``; ``labels`` is the parallel HDBSCAN output (-1 = noise).
    Stories whose members land in the same cluster are unioned; each union
    group with >= 2 stories yields merge plans into the **dominant** story
    (most window articles; tie -> earliest member run_date; tie -> id order,
    so the mapping is deterministic).  Noise points and unassigned articles
    never trigger a merge — the incremental pass owns assignment; the
    recluster only closes gaps it missed.

    ``story_meta`` (id -> {first_seen, last_seen}) + ``max_span_days`` > 0
    skip groups whose combined story span would exceed the event-lifecycle
    cap — the same anti-runaway guard the incremental matcher applies
    (migration 26).  0 / no metadata disables the guard.
    """
    if len(rows) != len(labels):
        raise ValueError("rows and labels must be parallel")

    # Union-find over story ids co-clustered by HDBSCAN.
    parent: Dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            # Deterministic root: lexicographically smaller id wins.
            if rb < ra:
                ra, rb = rb, ra
            parent[rb] = ra

    cluster_stories: Dict[int, set] = {}
    for row, label in zip(rows, labels):
        sid = row.get("story_id")
        if label is None or label < 0 or not sid:
            continue
        cluster_stories.setdefault(int(label), set()).add(str(sid))
    for sids in cluster_stories.values():
        sids = sorted(sids)
        for other in sids[1:]:
            union(sids[0], other)

    # Window membership counts + earliest run_date per story (dominance).
    counts: Dict[str, int] = {}
    earliest: Dict[str, str] = {}
    for row in rows:
        sid = row.get("story_id")
        if not sid:
            continue
        sid = str(sid)
        counts[sid] = counts.get(sid, 0) + 1
        rd = str(row.get("run_date") or "9999-12-31")
        if sid not in earliest or rd < earliest[sid]:
            earliest[sid] = rd

    groups: Dict[str, List[str]] = {}
    for sid in counts:
        groups.setdefault(find(sid), []).append(sid)

    def _span_ok(members: List[str]) -> bool:
        if not story_meta or max_span_days <= 0:
            return True
        try:
            firsts = [str(story_meta[m]["first_seen"])[:10] for m in members
                      if m in story_meta]
            lasts = [str(story_meta[m]["last_seen"])[:10] for m in members
                     if m in story_meta]
            if not firsts or not lasts:
                return True
            d0 = datetime.strptime(min(firsts), "%Y-%m-%d")
            d1 = datetime.strptime(max(lasts), "%Y-%m-%d")
            return (d1 - d0).days <= max_span_days
        except (ValueError, TypeError, KeyError):
            return True

    plans: List[Dict] = []
    for members in groups.values():
        if len(members) < 2 or not _span_ok(members):
            continue
        dominant = sorted(
            members,
            key=lambda s: (-counts.get(s, 0), earliest.get(s, "9999-12-31"), s),
        )[0]
        for sid in sorted(members):
            if sid == dominant:
                continue
            plans.append({
                "source": sid,
                "target": dominant,
                "origin": "recluster",
                "source_articles": counts.get(sid, 0),
                "target_articles": counts.get(dominant, 0),
            })
    plans.sort(key=lambda p: (p["target"], p["source"]))
    return plans


def filter_plans_by_source_cap(
    plans: List[Dict], source_pairs: List[Dict], cap: int
) -> List[Dict]:
    """Drop merge plans whose combined per-source membership exceeds ``cap``.

    ``source_pairs``: (story_id, source_name) rows for the candidate stories'
    members.  Stories are disjoint, so per-source counts add exactly.  The
    incremental matcher enforces the cap at join time; this closes the merge
    side (two stories each under the cap can combine over it — the first
    repair round produced a 14-articles-from-one-source story this way).
    ``cap`` <= 0 disables the guard.
    """
    if cap <= 0 or not plans:
        return plans
    counts: Dict[str, Dict[str, int]] = {}
    for row in source_pairs:
        sid = str(row.get("story_id"))
        src = str(row.get("source_name") or "")
        counts.setdefault(sid, {})
        counts[sid][src] = counts[sid].get(src, 0) + 1
    kept = []
    for plan in plans:
        src_counts = counts.get(plan["source"], {})
        tgt_counts = counts.get(plan["target"], {})
        combined_max = max(
            (src_counts.get(s, 0) + tgt_counts.get(s, 0)
             for s in set(src_counts) | set(tgt_counts)),
            default=0,
        )
        if combined_max <= cap:
            kept.append(plan)
    return kept


def _fit_hdbscan(vectors, min_cluster_size: int, min_samples: int):
    """Lazy sklearn import so the module works without the dependency.

    Vectors are L2-normalised and clustered with cosine distance (brute
    path — sklearn HDBSCAN supports any pairwise metric there).  Returns
    integer labels (-1 = noise) or None when sklearn is unavailable.
    """
    try:
        import numpy as np
        from sklearn.cluster import HDBSCAN
    except ImportError as e:
        logger.warning("HDBSCAN recluster skipped (dependency missing): %s", e)
        return None
    X = np.asarray(vectors, dtype=np.float64)
    norms = np.linalg.norm(X, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    X = X / norms
    clusterer = HDBSCAN(
        min_cluster_size=max(2, int(min_cluster_size)),
        min_samples=max(1, int(min_samples)),
        metric="cosine",
        algorithm="brute",
        copy=True,
    )
    return clusterer.fit_predict(X)


def recluster_stories(
    window_days: Optional[int] = None,
    manager=None,
    dry_run: bool = False,
    progress=None,
) -> Dict:
    """HDBSCAN recluster over the recent window; apply merge-only plans.

    Returns stats incl. ``planned`` / ``applied`` / ``merge_ids``; a skipped
    run carries a ``skipped`` reason.  Never raises.
    """
    from config.settings import get_story_settings

    settings = get_story_settings()
    result: Dict = {"articles": 0, "clusters": 0, "noise": 0,
                    "planned": 0, "applied": 0, "merge_ids": [], "plans": []}
    if not settings.get("story_clustering_enabled", True) or not settings.get(
        "story_recluster_enabled", True
    ):
        result["skipped"] = "disabled"
        return result
    manager = _get_manager(manager)
    if manager is None:
        result["skipped"] = "supabase_unavailable"
        return result

    if window_days is None:
        window_days = int(settings.get("story_recluster_window_days", 14))
    since = (datetime.now(timezone.utc) - timedelta(days=max(1, window_days))).strftime("%Y-%m-%d")
    rows = manager.get_story_window_articles(since)
    result["articles"] = len(rows)
    if len(rows) < 2:
        result["skipped"] = "too_few_articles"
        return result

    labels = _fit_hdbscan(
        [r["embedding"] for r in rows],
        min_cluster_size=int(settings.get("story_recluster_min_cluster_size", 2)),
        min_samples=int(settings.get("story_recluster_min_samples", 2)),
    )
    if labels is None:
        result["skipped"] = "scikit_learn_missing"
        return result
    labels = [int(x) for x in labels]
    result["clusters"] = len({x for x in labels if x >= 0})
    result["noise"] = sum(1 for x in labels if x < 0)

    # Story metadata for the merge span guard (paginate the active set).
    story_meta: Dict[str, Dict] = {}
    offset = 0
    while True:
        page = manager.get_stories(status="active", limit=1000, offset=offset)
        if not page:
            break
        for s in page:
            story_meta[str(s["id"])] = s
        if len(page) < 1000:
            break
        offset += 1000

    plans = plan_recluster_merges(
        rows, labels,
        story_meta=story_meta,
        max_span_days=int(settings.get("story_max_span_days", 14)),
    )
    per_source_cap = int(settings.get("story_max_per_source", 10))
    if plans and per_source_cap > 0:
        candidate_ids = sorted(
            {p["source"] for p in plans} | {p["target"] for p in plans}
        )
        pairs = manager.get_story_source_pairs(candidate_ids)
        plans = filter_plans_by_source_cap(plans, pairs, per_source_cap)
    result["plans"] = plans
    result["planned"] = len(plans)
    if dry_run or not plans:
        return result

    if progress:
        progress(f"[STORY] Recluster: applying {len(plans)} merge(s)...")
    for plan in plans:
        merge_id = manager.merge_stories(
            plan["source"], plan["target"], origin="recluster"
        )
        if merge_id:
            result["applied"] += 1
            result["merge_ids"].append(merge_id)
    logger.info(
        "Story recluster: %d articles, %d clusters, %d merges applied",
        result["articles"], result["clusters"], result["applied"],
    )
    return result


def repair_runaway_stories(manager=None, dry_run: bool = False) -> Dict:
    """Dissolve guard-violating stories back into the assignment backlog.

    The 2026-12-18 fix loop: the first backfill let daily newsletters chain
    into centroid-drift black holes (1,123 articles / 35 sources / 4.5 months
    in one "story").  Repair order matters:

    1. Undo live merges touching a violator (dissolve refuses live merge
       targets; unmerging also restores the original membership so the
       violator set can shrink).
    2. Recompute the violator set on the restored membership.
    3. Dissolve each violator — members return to the backlog and the
       chronological re-drain regroups them under the guarded matcher.

    Never raises; returns counts.  Run ``backfill_stories.py`` afterwards.
    """
    from config.settings import get_story_settings

    settings = get_story_settings()
    result = {"violators": 0, "unmerged": 0, "dissolved": 0, "refused": 0,
              "articles_returned": 0}
    manager = _get_manager(manager)
    if manager is None:
        result["skipped"] = "supabase_unavailable"
        return result

    span = int(settings.get("story_max_span_days", 14))
    size = int(settings.get("story_max_articles", 100))
    per_source = int(settings.get("story_max_per_source", 10))

    violators = manager.get_story_violators(span, size, per_source)
    ids = {str(v["story_id"]) for v in violators}
    result["violators"] = len(violators)
    if not violators:
        return result

    merges = manager.get_story_merges(include_undone=False, limit=1000)
    for mg in merges:
        if str(mg.get("source_story_id")) in ids or str(mg.get("target_story_id")) in ids:
            if not dry_run and manager.unmerge_story(mg["id"]):
                result["unmerged"] += 1

    if not dry_run:
        violators = manager.get_story_violators(span, size, per_source)
        result["violators"] = len(violators)
    for v in violators:
        result["articles_returned"] += int(v.get("article_count") or 0)
        if dry_run:
            continue
        if manager.dissolve_story(str(v["story_id"])):
            result["dissolved"] += 1
        else:
            result["refused"] += 1
    logger.info(
        "Story repair: %d violators, %d unmerged, %d dissolved (%d articles returned)",
        result["violators"], result["unmerged"], result["dissolved"],
        result["articles_returned"],
    )
    return result


def recluster_if_due(manager=None, progress=None) -> Dict:
    """Pipeline-hook wrapper: run the recluster at most once per interval.

    State lives in ``app_settings.story_recluster_state`` (same due-check
    pattern as the monthly rollups).  Never raises; a skipped run returns
    ``{"skipped": reason}`` and does not stamp the state.
    """
    from config.settings import get_story_settings

    settings = get_story_settings()
    if not settings.get("story_clustering_enabled", True) or not settings.get(
        "story_recluster_enabled", True
    ):
        return {"skipped": "disabled"}
    manager = _get_manager(manager)
    if manager is None:
        return {"skipped": "supabase_unavailable"}

    interval_h = float(settings.get("story_recluster_interval_hours", 24))
    state = manager.get_app_setting(RECLUSTER_STATE_KEY) or {}
    last = state.get("last_run_at")
    if last:
        try:
            last_dt = datetime.fromisoformat(str(last))
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            elapsed_h = (datetime.now(timezone.utc) - last_dt).total_seconds() / 3600
            if elapsed_h < interval_h:
                return {"skipped": "not_due"}
        except (ValueError, TypeError):
            pass  # unparseable stamp -> treat as due

    result = recluster_stories(manager=manager, progress=progress)
    if not result.get("skipped"):
        try:
            manager.upsert_app_setting(RECLUSTER_STATE_KEY, {
                "last_run_at": datetime.now(timezone.utc).isoformat(),
                "last_result": {k: v for k, v in result.items() if k != "plans"},
            })
        except Exception as e:
            logger.warning("Could not persist recluster state: %s", e)
    return result