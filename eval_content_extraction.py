"""Phase 10.1 spike — measure full-text extraction success by source.

Samples recent articles (from Supabase when available, otherwise by fetching
the configured feeds), runs the exact ``extract_article`` path the backfill
will use, and reports per-source extraction yield.  This is a **read-only**
diagnostic: it never writes to the database.

Usage:
    python eval_content_extraction.py                 # 50 recent articles
    python eval_content_extraction.py --limit 30
    python eval_content_extraction.py --from-feeds
    python eval_content_extraction.py --source "Anthropic Engineering"
    python eval_content_extraction.py --json

The Phase 10.1 gate on a 200-article sample is: extraction success >= 80%,
failure <= 10%, median extracted chars >= 1,500 for blogs/news, p95 fetch
<= 3s, and zero robots violations.  Run this on a stratified sample and
record the verdict with the phase notes.
"""
import argparse
import json
import statistics
import time
from collections import defaultdict
from typing import Dict, List

from core.logger import setup_logger

logger = setup_logger(__name__)


def _sample_from_db(limit: int, source: str = None) -> List[Dict]:
    try:
        from core.supabase_client import get_supabase_manager

        manager = get_supabase_manager()
        if not manager or not manager.is_available():
            return []
        query = manager.client.table("articles").select(
            "id,link,summary,source_name,published_at"
        )
        if source:
            query = query.eq("source_name", source)
        response = query.order("created_at", desc=True).limit(max(limit * 3, limit)).execute()
        rows = response.data or []
        return [
            {
                "link": r.get("link") or "",
                "summary": r.get("summary") or "",
                "source_name": r.get("source_name") or "Unknown",
            }
            for r in rows
        ]
    except Exception as exc:
        logger.warning("DB sampling unavailable: %s", exc)
        return []


def _sample_from_feeds(limit: int, source: str = None) -> List[Dict]:
    from core.fetcher import fetch_all_news

    articles = fetch_all_news() or []
    if source:
        articles = [a for a in articles if a.get("source_name") == source]
    return [
        {
            "link": a.get("link") or "",
            "summary": a.get("summary") or "",
            "source_name": a.get("source_name") or "Unknown",
        }
        for a in articles
    ]


def _dedupe(rows: List[Dict], limit: int) -> List[Dict]:
    seen = set()
    out = []
    for row in rows:
        link = (row.get("link") or "").strip()
        if not link or link in seen:
            continue
        seen.add(link)
        out.append(row)
        if len(out) >= limit:
            break
    return out


def _p95(values: List[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
    return ordered[idx]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Measure full-text extraction success by source (Phase 10.1 spike)."
    )
    parser.add_argument("--limit", type=int, default=50, help="articles to sample")
    parser.add_argument("--source", default=None, help="restrict to one source_name")
    parser.add_argument(
        "--from-feeds", action="store_true",
        help="sample by fetching the configured feeds instead of Supabase",
    )
    parser.add_argument(
        "--from-db", action="store_true",
        help="sample only from Supabase (fail if unavailable)",
    )
    parser.add_argument("--json", action="store_true", help="emit the raw JSON summary")
    args = parser.parse_args()

    started = time.time()
    rows: List[Dict] = []
    if not args.from_feeds:
        rows = _sample_from_db(args.limit, args.source)
    if not rows and not args.from_db:
        print("No DB sample available; fetching configured feeds instead…", flush=True)
        rows = _sample_from_feeds(args.limit, args.source)
    rows = _dedupe(rows, args.limit)
    if not rows:
        print("No sample rows found. Check Supabase credentials or feed connectivity.")
        return 1

    from core.content_extractor import extract_article

    stats: Dict[str, Dict] = defaultdict(lambda: {
        "n": 0, "full": 0, "summary_only": 0, "failed": 0, "skipped": 0,
        "chars": [], "ms": [], "errors": defaultdict(int),
    })
    for i, row in enumerate(rows, 1):
        result = extract_article(row["link"], row["summary"])
        src = row["source_name"]
        bucket = stats[src]
        bucket["n"] += 1
        bucket[result["status"]] = bucket.get(result["status"], 0) + 1
        if result["status"] == "full":
            bucket["chars"].append(len(result["content_text"]))
        bucket["ms"].append(result["elapsed_ms"] or 0.0)
        if result["content_error"]:
            bucket["errors"][result["content_error"].split(":")[0]] += 1
        print(
            f"  [{i}/{len(rows)}] {result['status']:<12} "
            f"{len(result['content_text']):>7} chars  "
            f"{result['elapsed_ms']:>6.0f} ms  {src}  {row['link'][:80]}",
            flush=True,
        )

    total = {"n": 0, "full": 0, "summary_only": 0, "failed": 0, "skipped": 0,
             "chars": [], "ms": []}
    for bucket in stats.values():
        for key in ("n", "full", "summary_only", "failed", "skipped"):
            total[key] += bucket.get(key, 0)
        total["chars"].extend(bucket["chars"])
        total["ms"].extend(bucket["ms"])

    print("\nPer-source extraction yield")
    header = (
        f"{'Source':<34} {'n':>4} {'full':>5} {'summ':>5} {'fail':>5} "
        f"{'skip':>5} {'full%':>6} {'med chars':>10} {'p95 ms':>8}"
    )
    print(header)
    print("-" * len(header))
    for src, b in sorted(stats.items(), key=lambda kv: -kv[1]["n"]):
        full = b.get("full", 0)
        full_rate = (100.0 * full / b["n"]) if b["n"] else 0.0
        med = statistics.median(b["chars"]) if b["chars"] else 0
        print(
            f"{src[:34]:<34} {b['n']:>4} {full:>5} {b.get('summary_only',0):>5} "
            f"{b.get('failed',0):>5} {b.get('skipped',0):>5} {full_rate:>5.0f}% "
            f"{med:>10.0f} {_p95(b['ms']):>8.0f}"
        )

    n = total["n"] or 1
    overall = {
        "articles": total["n"],
        "full": total["full"],
        "summary_only": total["summary_only"],
        "failed": total["failed"],
        "skipped": total["skipped"],
        "full_rate_pct": round(100.0 * total["full"] / n, 1),
        "fail_rate_pct": round(100.0 * total["failed"] / n, 1),
        "median_full_chars": int(statistics.median(total["chars"])) if total["chars"] else 0,
        "p95_fetch_ms": int(_p95(total["ms"])),
        "elapsed_s": round(time.time() - started, 1),
    }
    print(
        f"\nOverall: {overall['full']}/{overall['articles']} full "
        f"({overall['full_rate_pct']}%), {overall['failed']} failed, "
        f"{overall['skipped']} skipped, median {overall['median_full_chars']} chars, "
        f"p95 {overall['p95_fetch_ms']} ms, {overall['elapsed_s']}s"
    )
    print(
        "Gate (Phase 10.1): full >= 80%, failed <= 10%, median >= 1500 chars, "
        "p95 <= 3000 ms, zero robots violations."
    )
    if args.json:
        print(json.dumps(overall, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())