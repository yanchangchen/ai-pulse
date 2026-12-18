"""Manual backfill of story clusters (Phase 12.1 — news structure).

Drains the assignment backlog ``core/story_clusterer.py`` keeps resumable in
the database: articles WITH an embedding but no ``story_id``
(``get_unassigned_articles``, oldest run_date first — chronological order is
required by the ±72h matching window).  Re-running always resumes; nothing
here keeps a cursor.  Mirrors ``backfill_chunks.py`` in structure.

Usage:
    python backfill_stories.py                    # assign until drained
    python backfill_stories.py --limit 500        # at most 500 articles
    python backfill_stories.py --dry-run          # match only, write nothing
    python backfill_stories.py --repair           # dissolve guard-violating
                                                  # stories, then re-drain + recluster
    python backfill_stories.py --recluster        # HDBSCAN merge pass only
    python backfill_stories.py --recluster --dry-run   # show merge plans
    python backfill_stories.py --window-days 30   # recluster window
    python backfill_stories.py --stats            # backlog/cluster health
    python backfill_stories.py --verbose

Requires ``supabase/migrations/25_stories.sql`` to be applied; without it the
run reports zeros and exits cleanly.  The recluster additionally needs
``scikit-learn`` (HDBSCAN); without it the merge pass skips with a notice.
"""
import argparse
import json

from core.logger import setup_logger

logger = setup_logger(__name__)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Backfill story clusters into Supabase (Phase 12.1)."
    )
    parser.add_argument(
        "--limit", type=int, default=0,
        help="max ARTICLES to assign (0 = drain the whole backlog)",
    )
    parser.add_argument(
        "--batch-size", type=int, default=500,
        help="articles per assignment pass (default 500)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="match articles / plan merges but write nothing",
    )
    parser.add_argument(
        "--repair", action="store_true",
        help="dissolve stories violating the event-boundary guards "
             "(span/size/per-source), then re-drain the backlog and recluster",
    )
    parser.add_argument(
        "--recluster", action="store_true",
        help="skip assignment; run the HDBSCAN merge pass only",
    )
    parser.add_argument(
        "--window-days", type=int, default=0,
        help="recluster window in days (0 = story_recluster_window_days setting)",
    )
    parser.add_argument(
        "--stats", action="store_true",
        help="print v_story_backlog health numbers and exit",
    )
    parser.add_argument("--verbose", action="store_true", help="debug logging")
    args = parser.parse_args()

    if args.verbose:
        import logging
        logging.getLogger().setLevel(logging.DEBUG)

    from core.supabase_client import get_supabase_manager

    manager = get_supabase_manager()
    if not manager.is_available():
        print("Supabase unavailable — nothing to do.")
        return 1

    if args.stats:
        stats = manager.get_story_backlog_stats()
        if not stats:
            print("No story stats (migration 25_stories.sql not applied?).")
            return 1
        print(json.dumps(stats, indent=2, default=str))
        return 0

    from core.story_clusterer import (
        backfill_stories,
        recluster_stories,
        repair_runaway_stories,
    )

    if args.repair:
        print("Repairing runaway stories (span/size/per-source guards)...")
        rep = repair_runaway_stories(manager=manager, dry_run=args.dry_run)
        print(json.dumps(rep, indent=2, default=str))

    if not args.recluster:
        print("Assigning backlog articles to stories (chronological)...")
        totals = backfill_stories(
            total_limit=args.limit,
            batch_size=args.batch_size,
            dry_run=args.dry_run,
            progress=lambda msg: print(msg, flush=True),
            manager=manager,
        )
        verb = "would assign" if args.dry_run else "assigned"
        print(
            f"Done: {totals['processed']} article(s) processed — "
            f"{totals['assigned']} {verb} to existing stories, "
            f"{totals['created']} new stories."
        )

    if args.recluster or args.repair or not args.limit:
        # A full drain (and every repair) also runs the merge pass (the
        # nightly job's manual equivalent); --limit runs stay assignment-only
        # unless --recluster.
        print("Running HDBSCAN recluster (merge-only, reversible)...")
        result = recluster_stories(
            window_days=args.window_days or None,
            manager=manager,
            dry_run=args.dry_run,
            progress=lambda msg: print(msg, flush=True),
        )
        if result.get("skipped"):
            print(f"Recluster skipped: {result['skipped']}")
        else:
            print(
                f"Recluster: {result['articles']} articles, "
                f"{result['clusters']} clusters, {result['noise']} noise; "
                f"{result['planned']} merge(s) planned, "
                f"{result['applied']} applied."
            )
            if args.dry_run and result.get("plans"):
                for plan in result["plans"]:
                    print(
                        f"  PLAN {plan['source']} -> {plan['target']} "
                        f"({plan['source_articles']} + {plan['target_articles']} articles)"
                    )

    final = manager.get_story_backlog_stats()
    if final:
        print(json.dumps(final, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())