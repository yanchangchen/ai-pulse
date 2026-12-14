"""Manual backfill of passage chunks (Phase 10.2 — evidence depth).

Drains the two backlog queues ``core/chunker.py`` + Phase 10.2 embeddings
keep resumable in the database: articles with full text but no chunks
(``get_articles_for_chunk_backfill``), then chunks without vectors
(``get_unembedded_chunks``).  Re-running always resumes; nothing here keeps
a cursor.  Mirrors ``backfill_content.py`` in structure and politeness.

Usage:
    python backfill_chunks.py                    # chunk + embed until drained
    python backfill_chunks.py --limit 25         # chunk at most 25 articles
    python backfill_chunks.py --dry-run          # build chunks, write nothing
    python backfill_chunks.py --chunk-only       # skip the embedding pass
    python backfill_chunks.py --embed-only       # only fill missing vectors
    python backfill_chunks.py --reembed          # rewrite every chunk vector
                                                 # with the routed model
    python backfill_chunks.py --source "Anthropic Engineering"
    python backfill_chunks.py --verbose

Requires ``supabase/migrations/23_article_chunks.sql`` to be applied; without it
the run reports zeros and exits cleanly.  Only ``content_status='full'``
articles are chunked — teaser-only rows keep their article-level vector.
"""
import argparse
import time

from core.logger import setup_logger

logger = setup_logger(__name__)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Backfill passage chunks + embeddings into Supabase (Phase 10.2)."
    )
    parser.add_argument(
        "--limit", type=int, default=0,
        help="max ARTICLES to chunk (0 = drain the whole unchunked backlog)",
    )
    parser.add_argument(
        "--embed-limit", type=int, default=0,
        help="max CHUNKS to embed (0 = drain the whole unembedded backlog)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="build chunks but do not write (chunk phase only)",
    )
    parser.add_argument(
        "--chunk-only", action="store_true",
        help="skip the embedding pass",
    )
    parser.add_argument(
        "--embed-only", action="store_true",
        help="skip chunking, only fill missing chunk vectors",
    )
    parser.add_argument(
        "--reembed", action="store_true",
        help="embedding pass rewrites EVERY chunk vector with the routed "
             "model (provider migration), skipping already-target rows",
    )
    parser.add_argument(
        "--source", default=None,
        help="only articles from this exact source_name",
    )
    parser.add_argument(
        "--include-all-sources", action="store_true",
        help="ignore the CHUNK_SKIP_SOURCES tiering policy (breaks the "
             "storage gate — deliberate use only)",
    )
    parser.add_argument(
        "--sleep", type=float, default=None,
        help="seconds between backlog pages/batches",
    )
    parser.add_argument(
        "--verbose", action="store_true",
        help="print one line per article",
    )
    args = parser.parse_args()

    from core.chunker import backfill_chunks
    from core.embedding import backfill_chunk_embeddings, reembed_chunks
    from core.supabase_client import get_supabase_manager

    started = time.time()
    progress = (lambda msg: print(msg, flush=True)) if args.verbose else None

    chunk_summary = {"articles": 0, "chunks": 0, "truncated": 0}
    if not args.embed_only:
        chunk_summary = backfill_chunks(
            total_limit=args.limit,
            dry_run=args.dry_run,
            source_filter=args.source,
            skip_sources=[] if args.include_all_sources else None,
            between_pages_sleep=args.sleep,
            progress=progress,
        )
        verb = "would chunk" if args.dry_run else "chunked"
        print(
            f"Chunking complete: {verb} {chunk_summary['articles']} article(s) "
            f"into {chunk_summary['chunks']} passage chunk(s) "
            f"({chunk_summary['truncated']} tail-truncated)"
        )

    embedded = 0
    if not args.chunk_only and not args.dry_run:
        if args.reembed:
            embedded = reembed_chunks(
                total_limit=args.embed_limit, between_batches_sleep=args.sleep
            )
            print(f"Chunk re-embed complete: {embedded} chunk vector(s) rewritten")
        else:
            embedded = backfill_chunk_embeddings(
                total_limit=args.embed_limit, between_batches_sleep=args.sleep
            )
            print(f"Chunk embedding complete: {embedded} chunk(s) embedded")

    print(f"Total time: {time.time() - started:.1f}s")
    try:
        manager = get_supabase_manager()
        stats = manager.get_chunk_backlog_stats() if manager else {}
        if stats:
            print(
                "Backlog: "
                + " · ".join(
                    f"{k}={v}" for k, v in sorted(stats.items())
                )
            )
    except Exception as e:
        logger.debug("Chunk backlog stats unavailable: %s", e)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
