"""Manual backfill of full article text (Phase 10.1 — evidence depth).

Drains the ``articles.content_status = 'pending'`` backlog by running the same
``extract_unfetched_articles`` / ``backfill_content`` loop the ingest step uses,
so there is one code path and both stay in sync.  Resumability is the database:
each successful update removes the row from the next RPC result, so re-running
resumes exactly where the previous run stopped.

Usage:
    python backfill_content.py                 # drain the whole pending backlog
    python backfill_content.py --limit 25      # attempt at most 25 articles
    python backfill_content.py --dry-run       # inspect without writing
    python backfill_content.py --source "Anthropic Engineering"
    python backfill_content.py --include-failed --limit 40
    python backfill_content.py --sleep 2 --verbose

Requires the Phase 10.1 migration (``supabase/migrations/22_article_content.sql``)
to write anything; without it the run reports 0 and exits cleanly.  Extraction
is polite by default: per-host delay, robots.txt checks, and a capped download.
"""
import argparse
import time

from core.logger import setup_logger

logger = setup_logger(__name__)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Backfill full article text into Supabase (Phase 10.1)."
    )
    parser.add_argument(
        "--limit", type=int, default=0,
        help="max articles to attempt (0 = drain the whole pending backlog)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="fetch and extract a page, but do not write results",
    )
    parser.add_argument(
        "--sleep", type=float, default=None,
        help="seconds between backlog pages (per-host delay still applies)",
    )
    parser.add_argument(
        "--source", default=None,
        help="only articles from this exact source_name",
    )
    parser.add_argument(
        "--include-failed", action="store_true",
        help="retry failed rows below the attempt cap",
    )
    parser.add_argument(
        "--verbose", action="store_true",
        help="print one line per article",
    )
    args = parser.parse_args()

    from core.content_extractor import backfill_content

    started = time.time()
    progress = (lambda msg: print(msg, flush=True)) if args.verbose else None
    result = backfill_content(
        total_limit=args.limit,
        dry_run=args.dry_run,
        between_pages_sleep=args.sleep,
        source_filter=args.source,
        include_failed=args.include_failed,
        progress=progress,
    )
    elapsed = time.time() - started

    processed = int(result.get("processed", 0))
    verb = "would attempt" if args.dry_run else "attempted"
    print(f"Content backfill complete: {verb} {processed} article(s) in {elapsed:.1f}s")
    statuses = {k: v for k, v in result.items() if k != "processed"}
    if statuses:
        print("  " + " · ".join(f"{k}: {v}" for k, v in sorted(statuses.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())