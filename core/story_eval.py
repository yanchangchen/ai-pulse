"""Story-cluster evaluation (Phase 12.1 gate, repeated by 12.4).

The 12.1 step gate: **cluster precision/recall >= 0.85 on 100 hand-labelled
article pairs**.  This module generates the stratified pair sheet, exports a
BLIND labelling CSV (no predicted label / cosine / stratum visible), imports
the reader's labels, and computes the gate:

* precision = of the pairs the clustering puts in the SAME story, the share
  the reader confirms are the same news event (wrong merges);
* recall = of the pairs the reader says are the same event, the share the
  clustering actually grouped (missed merges).

Unlabelled pairs are excluded, never scored as zeros (house rule).  The
snapshot lands in ``app_settings.story_eval_latest`` and renders on Eval Sets
(``eval_sets/story_pairs_12_1.json`` is the git-tracked sheet).

Usage:
    python -m core.story_eval --generate        # build the 100-pair sheet
    python -m core.story_eval --export-csv      # blind labelling sheet
    python -m core.story_eval --import-csv data/story_pairs_scores.csv
    python -m core.story_eval --analyze         # precision/recall + gate
    python -m core.story_eval --stats           # cluster-count sanity report
"""
import argparse
import csv
import json
import logging
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SHEET_PATH = PROJECT_ROOT / "eval_sets" / "story_pairs_12_1.json"
CSV_PATH = PROJECT_ROOT / "data" / "story_pairs_scores.csv"
RESULTS_KEY = "story_eval_latest"
SET_ID = "story_pairs_12_1"

GATE_MIN_LABELLED = 100
GATE_TARGET = 0.85

# Stratified sampling plan (targets; short strata top up from the others).
STRATA_TARGETS = {
    "same_story": 30,        # predicted positive: two members of one story
    "borderline": 30,        # cross-story, cosine near the 0.78 threshold
    "same_source_neg": 20,   # same outlet, different stories (hard negatives)
    "random_neg": 20,        # different stories AND sources (easy negatives)
}
BORDERLINE_BAND = (0.70, 0.85)   # cosine window around the match threshold
BORDERLINE_MAX_DAY_GAP = 3


# ---------------------------------------------------------------------------
# Pure helpers (tested offline)
# ---------------------------------------------------------------------------

def compute_pair_metrics(items: List[Dict]) -> Dict:
    """Precision/recall over human-labelled pairs; unlabelled excluded.

    ``human_label``: True/False (same event or not); ``predicted_same``: the
    clustering's verdict.  Returns counts, rates (None when undefined), the
    per-stratum breakdown, and the gate verdict.
    """
    labelled = [it for it in items if isinstance(it.get("human_label"), bool)]
    tp = fp = fn = tn = 0
    per_stratum: Dict[str, Dict] = {}
    for it in labelled:
        pred = bool(it.get("predicted_same"))
        gold = bool(it["human_label"])
        bucket = per_stratum.setdefault(
            it.get("stratum", "unknown"),
            {"n": 0, "tp": 0, "fp": 0, "fn": 0, "tn": 0},
        )
        bucket["n"] += 1
        if pred and gold:
            tp += 1
            bucket["tp"] += 1
        elif pred and not gold:
            fp += 1
            bucket["fp"] += 1
        elif not pred and gold:
            fn += 1
            bucket["fn"] += 1
        else:
            tn += 1
            bucket["tn"] += 1

    precision = tp / (tp + fp) if (tp + fp) else None
    recall = tp / (tp + fn) if (tp + fn) else None
    n = len(labelled)
    gate_passed = (
        n >= GATE_MIN_LABELLED
        and precision is not None and precision >= GATE_TARGET
        and recall is not None and recall >= GATE_TARGET
    )
    return {
        "n_labelled": n,
        "n_total": len(items),
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "precision": precision,
        "recall": recall,
        "per_stratum": per_stratum,
        "gate_passed": bool(gate_passed),
        "gate_rule": (
            f">={GATE_MIN_LABELLED} labelled pairs; precision AND recall "
            f">={GATE_TARGET}"
        ),
    }


def _cosine(a: List[float], b: List[float]) -> float:
    num = sum(x * y for x, y in zip(a, b))
    da = sum(x * x for x in a) ** 0.5
    db = sum(y * y for y in b) ** 0.5
    if not da or not db:
        return 0.0
    return num / (da * db)


def build_pair_items(
    rows: List[Dict],
    seed: int = 121,
    targets: Optional[Dict[str, int]] = None,
) -> List[Dict]:
    """Stratified pair sampling over window articles (pure, deterministic).

    ``rows``: article_id / story_id / run_date / title / source_name /
    theme_name / embedding.  Pairs with identical titles are skipped
    (re-ingested copies would trivially inflate precision).  Short strata
    top up from the remaining candidate pool so the sheet stays at the
    planned size when the archive allows it.
    """
    rng = random.Random(seed)
    targets = dict(targets or STRATA_TARGETS)
    assigned = [r for r in rows if r.get("story_id")]
    by_story: Dict[str, List[Dict]] = {}
    for r in assigned:
        by_story.setdefault(str(r["story_id"]), []).append(r)

    # Normalised embedding matrix: cosine = dot product.  The cross-story
    # scans are O(n^2) pairs, so the similarity must be a numpy dot, not a
    # Python loop over 768 dims.
    import numpy as np

    X = np.asarray([r["embedding"] for r in assigned], dtype=np.float64)
    norms = np.linalg.norm(X, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    Xn = X / norms
    idx = {str(r["article_id"]): i for i, r in enumerate(assigned)}

    def cos_of(a: Dict, b: Dict) -> float:
        ia, ib = idx.get(str(a["article_id"])), idx.get(str(b["article_id"]))
        if ia is None or ib is None:
            return _cosine(a.get("embedding") or [], b.get("embedding") or [])
        return float(Xn[ia] @ Xn[ib])

    seen_pairs = set()
    items: List[Dict] = []

    def add(a: Dict, b: Dict, stratum: str, predicted: bool, cos: float) -> bool:
        key = frozenset((str(a["article_id"]), str(b["article_id"])))
        if len(key) < 2 or key in seen_pairs:
            return False
        if (a.get("title") or "").strip().lower() == (b.get("title") or "").strip().lower():
            return False
        seen_pairs.add(key)
        items.append({
            "question": "Do these two articles report the same news story/event?",
            "pair_id": f"p{len(items) + 1:03d}",
            "stratum": stratum,
            "predicted_same": predicted,
            "cosine": round(cos, 4),
            "article_a": _article_card(a),
            "article_b": _article_card(b),
            "human_label": None,
            "notes": "",
        })
        return True

    # 1. same_story — two members of one story (predicted positive).
    multi = [s for s in by_story.values() if len(s) >= 2]
    rng.shuffle(multi)
    for members in multi:
        if sum(1 for it in items if it["stratum"] == "same_story") >= targets["same_story"]:
            break
        a, b = rng.sample(members, 2)
        add(a, b, "same_story", True, cos_of(a, b))

    # 2. borderline — cross-story pairs near the threshold, close in time.
    # Date ordinals precomputed once; similarities via one numpy dot per row.
    def _ordinal(r: Dict) -> int:
        try:
            return datetime.strptime(str(r.get("run_date"))[:10], "%Y-%m-%d").toordinal()
        except (ValueError, TypeError):
            return 0

    ords = [_ordinal(r) for r in assigned]
    sids = [str(r["story_id"]) for r in assigned]
    cross: List = []
    for i in range(len(assigned)):
        sims = Xn[i + 1:] @ Xn[i]
        for off in np.nonzero(
            (sims >= BORDERLINE_BAND[0]) & (sims <= BORDERLINE_BAND[1])
        )[0]:
            j = i + 1 + int(off)
            if sids[i] == sids[j]:
                continue
            if abs(ords[i] - ords[j]) > BORDERLINE_MAX_DAY_GAP:
                continue
            cross.append((float(sims[off]), assigned[i], assigned[j]))
    rng.shuffle(cross)
    for cos, a, b in cross:
        if sum(1 for it in items if it["stratum"] == "borderline") >= targets["borderline"]:
            break
        add(a, b, "borderline", False, cos)

    # 3. same_source_neg — same outlet, different stories.
    by_source: Dict[str, List[Dict]] = {}
    for r in assigned:
        by_source.setdefault(str(r.get("source_name") or ""), []).append(r)
    src_candidates = []
    for members in by_source.values():
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                if str(a["story_id"]) != str(b["story_id"]):
                    src_candidates.append((a, b))
    rng.shuffle(src_candidates)
    for a, b in src_candidates:
        if sum(1 for it in items if it["stratum"] == "same_source_neg") >= targets["same_source_neg"]:
            break
        add(a, b, "same_source_neg", False, cos_of(a, b))

    # 4. random_neg — different stories AND sources.
    neg_candidates = []
    for i in range(len(assigned)):
        for j in range(i + 1, len(assigned)):
            a, b = assigned[i], assigned[j]
            if str(a["story_id"]) != str(b["story_id"]) and \
               str(a.get("source_name")) != str(b.get("source_name")):
                neg_candidates.append((a, b))
    rng.shuffle(neg_candidates)
    for a, b in neg_candidates:
        if sum(1 for it in items if it["stratum"] == "random_neg") >= targets["random_neg"]:
            break
        add(a, b, "random_neg", False, cos_of(a, b))

    # Top-up: fill any shortfall from unused candidates (keep the planned N).
    planned = sum(targets.values())
    if len(items) < planned:
        pool = [(a, b) for _, a, b in cross] + src_candidates + neg_candidates
        rng.shuffle(pool)
        for a, b in pool:
            if len(items) >= planned:
                break
            same = str(a["story_id"]) == str(b["story_id"])
            add(a, b, "top_up", same, cos_of(a, b))
    return items


def _article_card(row: Dict) -> Dict:
    return {
        "article_id": str(row.get("article_id")),
        "title": row.get("title") or "",
        "source_name": row.get("source_name") or "",
        "theme_name": row.get("theme_name") or "",
        "run_date": str(row.get("run_date") or ""),
        "link": row.get("link") or "",
        "summary_snippet": (row.get("summary") or "")[:400],
    }


# ---------------------------------------------------------------------------
# Sheet / CSV workflow
# ---------------------------------------------------------------------------

def load_sheet(path: Optional[Path] = None) -> Optional[Dict]:
    p = path or SHEET_PATH
    if not p.is_file():
        return None
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def save_sheet(sheet: Dict, path: Optional[Path] = None) -> None:
    p = path or SHEET_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(sheet, f, indent=2, ensure_ascii=False)


def generate_sheet(manager, window_days: int = 30, seed: int = 121) -> Dict:
    """Sample the stratified 100-pair sheet from the live archive."""
    since = (datetime.now(timezone.utc) - timedelta(days=window_days)).strftime("%Y-%m-%d")
    rows = manager.get_story_window_articles(since)
    if not rows:
        raise RuntimeError(
            "No window articles — apply migration 25_stories.sql and run "
            "python backfill_stories.py first."
        )
    # Summary snippets make the blind sheet labelable without opening links.
    ids = [str(r["article_id"]) for r in rows]
    snippets: Dict[str, str] = {}
    try:
        for i in range(0, len(ids), 200):
            resp = manager.client.table("articles").select("id, summary, link") \
                .in_("id", ids[i:i + 200]).execute()
            for r in resp.data or []:
                snippets[str(r["id"])] = r.get("summary") or ""
                if r.get("link"):
                    for row in rows:
                        if str(row["article_id"]) == str(r["id"]) and not row.get("link"):
                            row["link"] = r["link"]
    except Exception as e:
        logger.warning("Could not fetch summary snippets: %s", e)
    for r in rows:
        r["summary"] = snippets.get(str(r["article_id"]), "")

    items = build_pair_items(rows, seed=seed)
    sheet = {
        "id": SET_ID,
        "name": "Story pairs (12.1)",
        "description": (
            "100 stratified article pairs for the Phase 12.1 cluster gate: "
            "same-story 30 / borderline-cross-story 30 / same-source negatives 20 "
            "/ random negatives 20. The reader labels each pair blind "
            "(same news event: yes/no); precision and recall of the story "
            "assignment must both be >= 0.85."
        ),
        "kind": "clustering",
        "metric": "pair precision / recall",
        "created": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "runner": "python -m core.story_eval --analyze",
        "results_key": RESULTS_KEY,
        "sampling": {"seed": seed, "window_days": window_days,
                     "targets": STRATA_TARGETS},
        "questions": items,
    }
    save_sheet(sheet)
    return sheet


def export_csv(sheet: Dict, path: Optional[Path] = None) -> Path:
    """BLIND labelling CSV — no stratum / predicted label / cosine columns."""
    p = path or CSV_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "pair_id", "title_a", "source_a", "date_a", "snippet_a", "link_a",
            "title_b", "source_b", "date_b", "snippet_b", "link_b",
            "same_story (yes/no)",
        ])
        for it in sheet.get("questions", []):
            a, b = it["article_a"], it["article_b"]
            w.writerow([
                it["pair_id"],
                a["title"], a["source_name"], a["run_date"],
                a.get("summary_snippet", ""), a.get("link", ""),
                b["title"], b["source_name"], b["run_date"],
                b.get("summary_snippet", ""), b.get("link", ""),
                "",
            ])
    return p


def import_csv(sheet: Dict, path: Optional[Path] = None) -> int:
    """Import reader labels (yes/no/1/0/same/different); returns rows set."""
    p = path or CSV_PATH
    by_id = {it["pair_id"]: it for it in sheet.get("questions", [])}
    updated = 0
    with open(p, "r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            it = by_id.get((row.get("pair_id") or "").strip())
            if it is None:
                continue
            raw = (row.get("same_story (yes/no)") or "").strip().lower()
            if raw in ("yes", "y", "1", "same", "true"):
                it["human_label"] = True
            elif raw in ("no", "n", "0", "different", "false"):
                it["human_label"] = False
            else:
                continue
            it["reader_labeled_at"] = datetime.now(timezone.utc).isoformat()
            updated += 1
    save_sheet(sheet)
    return updated


def analyze(sheet: Dict, snapshot: bool = True) -> Dict:
    metrics = compute_pair_metrics(sheet.get("questions", []))
    metrics["set_id"] = SET_ID
    metrics["ran_at"] = datetime.now(timezone.utc).isoformat()
    metrics["per_pair"] = [
        {
            "pair_id": it["pair_id"],
            "stratum": it.get("stratum"),
            "predicted_same": bool(it.get("predicted_same")),
            "human_label": it.get("human_label"),
            "cosine": it.get("cosine"),
        }
        for it in sheet.get("questions", [])
        if isinstance(it.get("human_label"), bool)
    ]
    if snapshot:
        try:
            from core.supabase_client import get_supabase_manager

            manager = get_supabase_manager()
            if manager and manager.is_available():
                manager.upsert_app_setting(RESULTS_KEY, metrics)
        except Exception as e:
            logger.warning("Could not snapshot story eval: %s", e)
    return metrics


def cluster_stats(manager) -> Dict:
    """Cluster-count sanity report (the gate's manual-count companion)."""
    stats = manager.get_story_backlog_stats() or {}
    stories = manager.get_stories(status="active", limit=1000)
    sizes = [int(s.get("article_count") or 0) for s in stories]
    dist: Dict[str, int] = {}
    for n in sizes:
        key = "1" if n == 1 else "2" if n == 2 else "3-5" if n <= 5 else "6-10" if n <= 10 else "11+"
        dist[key] = dist.get(key, 0) + 1
    top = sorted(stories, key=lambda s: -(s.get("source_count") or 0))[:10]
    return {
        "backlog": stats,
        "active_story_size_distribution": dist,
        "top_corroborated": [
            {
                "title": s.get("canonical_title"),
                "articles": s.get("article_count"),
                "sources": s.get("source_count"),
                "first_seen": s.get("first_seen"),
                "last_seen": s.get("last_seen"),
            }
            for s in top
        ],
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 12.1 story-cluster eval.")
    parser.add_argument("--generate", action="store_true",
                        help="sample the 100-pair sheet from the live archive")
    parser.add_argument("--window-days", type=int, default=30,
                        help="sampling window for --generate (default 30)")
    parser.add_argument("--seed", type=int, default=121)
    parser.add_argument("--export-csv", action="store_true",
                        help="write the blind labelling CSV")
    parser.add_argument("--import-csv", metavar="PATH", nargs="?", const=str(CSV_PATH),
                        help="import reader labels from the CSV")
    parser.add_argument("--analyze", action="store_true",
                        help="compute precision/recall + gate, snapshot")
    parser.add_argument("--stats", action="store_true",
                        help="cluster-count sanity report")
    args = parser.parse_args()

    from core.supabase_client import get_supabase_manager

    manager = get_supabase_manager()

    if args.generate:
        if not manager.is_available():
            print("Supabase unavailable — cannot generate.")
            return 1
        sheet = generate_sheet(manager, window_days=args.window_days, seed=args.seed)
        counts: Dict[str, int] = {}
        for it in sheet["questions"]:
            counts[it["stratum"]] = counts.get(it["stratum"], 0) + 1
        print(f"Wrote {SHEET_PATH} — {len(sheet['questions'])} pairs: {counts}")
        print("Next: python -m core.story_eval --export-csv, label blind, --import-csv, --analyze")
        return 0

    if args.stats:
        if not manager.is_available():
            print("Supabase unavailable.")
            return 1
        print(json.dumps(cluster_stats(manager), indent=2, default=str))
        return 0

    sheet = load_sheet()
    if sheet is None:
        print(f"No sheet at {SHEET_PATH} — run --generate first.")
        return 1

    if args.export_csv:
        p = export_csv(sheet)
        print(f"Wrote blind labelling CSV: {p}")
        print("Fill the 'same_story (yes/no)' column, then --import-csv.")
        return 0

    if args.import_csv:
        n = import_csv(sheet, Path(args.import_csv))
        print(f"Imported {n} reader label(s) into {SHEET_PATH}")
        return 0

    if args.analyze:
        m = analyze(sheet)
        print(json.dumps({k: v for k, v in m.items() if k != "per_pair"},
                         indent=2, default=str))
        verdict = "PASSED" if m["gate_passed"] else "NOT PASSED"
        print(f"GATE: {verdict} ({m['gate_rule']}; labelled {m['n_labelled']}/{m['n_total']})")
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())