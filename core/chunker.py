"""Passage chunks (Phase 10.2 — evidence depth).

``article_embeddings`` gives retrieval one 768-dim vector per ``title +
summary`` — the average meaning of a teaser.  This module slices
``articles.content_text`` into sentence-boundary passage chunks (400–800
tokens, ~12% overlap, capped per article) carrying a context prefix
(``title · source · date · theme · nearest heading``), stored in
``article_chunks`` with a ``halfvec(768)`` embedding per passage.

Layout mirrors Phase 10.1 deliberately:

* **Pure construction** — ``split_sentences`` / ``build_chunks`` /
  ``compose_chunk_embed_text`` do all text work with no I/O; they are the
  unit-test surface.
* **DB-driven drain** — ``chunk_unchunked_articles`` / ``backfill_chunks``
  read the resumable backlog through ``get_articles_for_chunk_backfill``
  (the ``NOT EXISTS`` on ``article_chunks`` is the checkpoint), so a re-run
  picks up exactly where the previous one stopped.
* **Best-effort** — chunking never raises into ingest.  The embedding pass
  lives in ``core/embedding.py`` (``embed_unembedded_chunks`` /
  ``backfill_chunk_embeddings`` / ``reembed_chunks``) and keeps the
  "embedding is advisory, never gate an ingest run" contract.

Token maths use the repo-standard ~3 chars/token heuristic.  One hard
constraint shapes the embed input: the live Cloudflare route caps *input* at
512 tokens **per text**, so each chunk embeds ``compose_chunk_embed_text`` —
the context prefix plus the head of the chunk, capped at
``chunk_embed_max_chars`` (~1,500 chars ≈ 500 tokens).  That string is
recomputed at embed/re-embed time and deliberately NOT stored (≈1.5KB/row
would break the 12-month storage gate).  The *full* chunk text is stored and
is what retrieval returns and citations highlight; only the vector sees the
head.  Phase 10.4's passage-recall gate is the check that head-truncation
costs no recall.

Storage policy (source tiering, decided at the 10.2 gate): news aggregators
in ``chunk_skip_sources`` never enter the chunk backlog — they keep their
article-level teaser vector; primary/engineering sources get passage depth.

Kill switch: ``CHUNKING_ENABLED=false`` stops chunking and the chunk-embed
pass together (``CHUNK_EMBEDDING_ENABLED=false`` pauses embedding only).
Retrieval stays article-level until Phase 10.3 flips it, so landing this
module is storage-only by design.
"""
import logging
import math
import re
import time
from typing import Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# Sentence-terminator characters (… counts as part of a terminator run).
_SENTENCE_TERMS = ".!?…"
_CLOSERS = "\"'’”"                    # quotes that may trail a terminator
_OPENERS = "\"'“‘([{"
_WS = " \t\r\n"
_MIN_SENTENCE_CHARS = 4  # short real sentences ("Third?", "Stop!") must split;
                         # fragments are handled by the abbrev/single-letter rules
# Lowercase trailing words that end with "." but do not end a sentence.
# Conservative on purpose: a missed split merges two sentences into one
# segment (harmless); a false split mangles a sentence.
_ABBREWS = {
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc", "al",
    "inc", "ltd", "co", "corp", "no", "nos", "fig", "figs", "approx",
    "dept", "est", "min", "max", "misc", "gov", "jan", "feb", "mar",
    "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
}


# ---------------------------------------------------------------------------
# Pure construction (no I/O)
# ---------------------------------------------------------------------------

def estimate_tokens(chars: int, chars_per_token: float = 3.0) -> int:
    """Repo-standard ~3 chars/token heuristic, min 1."""
    return max(1, math.ceil(chars / max(1.0, float(chars_per_token))))


def split_sentences(text: str) -> List[Tuple[int, int]]:
    """Split ``text`` into (start, end) sentence spans on ORIGINAL offsets.

    Rules: a newline ends a sentence (both extractors emit one block per
    line); a run of ``.!?…`` plus optional closing quotes ends a sentence
    when followed by whitespace/EOS, the fragment before it is at least
    ``_MIN_SENTENCE_CHARS`` long, and its last word is not a known
    abbreviation, a single initial, or an initials acronym (``U.S.``).
    ``text[start:end]`` round-trips every span exactly.
    """
    n = len(text)
    spans: List[Tuple[int, int]] = []
    seg_start = 0

    def close(end: int) -> None:
        nonlocal seg_start
        while end > seg_start and text[end - 1] in _WS:
            end -= 1
        if end > seg_start:
            spans.append((seg_start, end))
        seg_start = end

    def skip_ws(pos: int) -> int:
        while pos < n and text[pos] in _WS:
            pos += 1
        return pos

    i = 0
    while i < n:
        ch = text[i]
        if ch == "\n":
            close(i)
            i = skip_ws(i)
            seg_start = max(seg_start, i)
            continue
        if ch in _SENTENCE_TERMS:
            j = i
            while j < n and text[j] in _SENTENCE_TERMS:
                j += 1
            k = j
            while k < n and text[k] in _CLOSERS:
                k += 1
            if k >= n or text[k] not in _WS:
                i = max(k, j, i + 1)          # decimal ("3.5"), embedded acronym
                continue
            last_word = re.search(r"([A-Za-z]+)[.!?…]*$", text[seg_start:j])
            lw = last_word.group(1).lower() if last_word else ""
            w = skip_ws(k)
            next_visible = text[w] if w < n else ""
            starts_new = (
                w >= n
                or next_visible.isupper()
                or next_visible.isdigit()
                or next_visible in _OPENERS
            )
            # A single-letter tail ("J.", "U.S.") or a known abbreviation
            # ends an initials/title, not a sentence; an empty lw (digit-end:
            # "v2.1.", "…42.") is a normal sentence ending.
            breakable = (
                j - seg_start >= _MIN_SENTENCE_CHARS
                and lw not in _ABBREWS
                and len(lw) != 1
                and starts_new
            )
            if breakable:
                close(k)
                i = skip_ws(k)
                seg_start = max(seg_start, i)
            else:
                i = k                         # mid-segment terminator: advance
            continue                          # scan position ONLY
        i += 1
    close(n)
    return spans


def build_article_prefix(article: Dict, max_chars: int = 300) -> str:
    """``title · source · date · theme`` with missing parts skipped."""
    date = str(article.get("published_at") or article.get("run_date") or "")[:10]
    parts = [
        (article.get("title") or "").strip(),
        (article.get("source_name") or "").strip(),
        date,
        (article.get("theme_name") or "").strip(),
    ]
    return " · ".join(p for p in parts if p)[:max_chars]


def compose_chunk_embed_text(prefix: str, text: str, max_chars: int = 1500) -> str:
    """The exact string embedded for a chunk (Cloudflare 512-token cap).

    Context prefix + the head of the chunk, total ≤ ``max_chars``.  Derived
    from stored columns at embed and re-embed time — deterministic given
    (prefix, text, settings), so no separate column is stored.
    """
    prefix = (prefix or "").strip()
    text = (text or "").strip()
    if prefix:
        budget = max(0, max_chars - len(prefix) - 1)
        out = f"{prefix}\n{text[:budget]}"
    else:
        out = text
    return out[:max_chars].strip()


def _is_heading(line: str) -> bool:
    """Conservative heading check for extracted plain text (one block/line).

    Short, sentence-final-punctuation-free, title-ish lines count as
    headings.  False positives only decorate a prefix; misses fall back to
    the article-level prefix — both are safe.
    """
    s = line.strip().rstrip(":")
    if not (3 <= len(s) <= 80):
        return False
    if s[-1] in ".!?,;":
        return False
    if not (s[0].isupper() or s[0].isdigit() or s[0] in _OPENERS):
        return False
    if s[0] in "-*•>":
        return False
    if "http" in s.lower() or "://" in s or "=" in s:
        return False
    words = s.split()
    if not 1 <= len(words) <= 12:
        return False
    if sum(1 for c in s if c.isalpha()) < 3:
        return False
    if s.isupper():
        return True
    titleish = sum(1 for w in words if w[:1].isupper())
    return titleish >= max(1, math.ceil(len(words) / 2))


def _heading_spans(text: str) -> List[Tuple[int, str]]:
    """(char_position, heading) for every heading-looking line."""
    heads: List[Tuple[int, str]] = []
    pos = 0
    for line in text.split("\n"):
        stripped = line.strip().rstrip(":")
        if stripped and _is_heading(stripped):
            heads.append((pos, stripped))
        pos += len(line) + 1
    return heads


def _chunk_prefix(
    article_prefix: str,
    heads: List[Tuple[int, str]],
    start: int,
    max_chars: int,
) -> str:
    """Article prefix extended with the nearest heading at/earlier than ``start``."""
    heading = ""
    for pos, h in heads:
        if pos <= start:
            heading = h
        else:
            break
    if heading:
        cand = f"{article_prefix} · {heading}" if article_prefix else heading
        if len(cand) <= max_chars:
            return cand
    return article_prefix[:max_chars]


def _word_boundary(content: str, start: int, target: int) -> int:
    """A split point ≤ ``target`` that does not cut a word, > ``start``."""
    target = min(target, len(content))
    cut = content.rfind(" ", start + 1, target + 1)
    return cut if cut > start else target


def _split_oversize(
    segs: List[Tuple[int, int]],
    content: str,
    max_tokens: int,
    cpt: float,
) -> List[Tuple[int, int]]:
    """Hard-split segments alone exceeding ``max_tokens`` (at word bounds)."""
    out: List[Tuple[int, int]] = []
    for s, e in segs:
        while (e - s) / cpt > max_tokens:
            cut = _word_boundary(content, s, s + int(max_tokens * cpt))
            if cut <= s:
                cut = min(len(content), s + int(max_tokens * cpt))
            if cut <= s:
                break
            out.append((s, cut))
            s = cut
        if e > s:
            out.append((s, e))
    return out


def _overlap_tail(
    cur: List[Tuple[int, int]],
    ratio: float,
) -> List[Tuple[int, int]]:
    """Whole sentences (≈ ``ratio`` of the closed chunk's chars) carried from
    the tail of a closed chunk into the start of the next — the 10.2 overlap."""
    if not cur or ratio <= 0 or len(cur) < 2:
        # Never carry a single-span chunk: it is the whole chunk (typically a
        # hard-split oversize piece), so an overlap copy would re-emit it.
        return []
    want = (cur[-1][1] - cur[0][0]) * ratio
    tail: List[Tuple[int, int]] = []
    acc = 0
    for s, e in reversed(cur):
        span = e - s
        if tail and acc + span > want:
            break
        tail.insert(0, (s, e))
        acc += span
        if acc >= want:
            break
    return tail


def build_chunks(article: Dict, settings: Optional[Dict] = None) -> Dict:
    """Slice one article into passage-chunk records.  Pure; never raises.

    Returns ``{"chunks": [...], "truncated": bool}``.  Each record carries
    ``chunk_index, text, start_char, end_char, token_count,
    context_prefix`` — ready for ``article_chunks`` once the caller adds
    ``article_id``/``run_date``/``truncated``.
    """
    settings = settings or _settings()
    content = article.get("content_text") or ""
    if not content.strip():
        return {"chunks": [], "truncated": False}

    min_t = max(50, int(settings.get("chunk_min_tokens", 400)))
    max_t = max(min_t + 50, int(settings.get("chunk_max_tokens", 800)))
    overlap = min(0.4, max(0.0, float(settings.get("chunk_overlap_ratio", 0.12))))
    max_chunks = max(1, int(settings.get("chunk_max_per_article", 20)))
    cpt = max(1.0, float(settings.get("chunk_chars_per_token", 3.0)))
    prefix_max = int(settings.get("chunk_context_prefix_max_chars", 300))

    article_prefix = build_article_prefix(article, prefix_max)
    heads = _heading_spans(content)
    segs = _split_oversize(split_sentences(content), content, max_t, cpt)

    groups: List[Tuple[int, int]] = []
    cur: List[Tuple[int, int]] = []

    def flush() -> None:
        nonlocal cur
        if cur:
            groups.append((cur[0][0], cur[-1][1]))
            cur = _overlap_tail(cur, overlap)

    truncated = False
    for s, e in segs:
        if len(groups) >= max_chunks:
            truncated = True
            cur = []
            break
        if cur and (e - cur[0][0]) / cpt > max_t:
            flush()
            # The carried-over tail can itself be a large hard-split piece;
            # drop its oldest sentences until the new segment fits, or the
            # next chunk would start already over the cap (found in the
            # 2026-12 drain: 19 rows at up to 1,147 tokens / cap 800).
            while cur and (e - cur[0][0]) / cpt > max_t:
                cur.pop(0)
        cur.append((s, e))
    if not truncated:
        if cur and len(groups) < max_chunks:
            groups.append((cur[0][0], cur[-1][1]))
        elif cur:
            truncated = True

    # Fold a small tail chunk into its predecessor when they still fit.
    if len(groups) >= 2:
        (a0, a1), (b0, b1) = groups[-2], groups[-1]
        if (b1 - a0) / cpt <= max_t:
            groups[-2] = (a0, b1)
            groups.pop()

    # Unconditional invariant: no chunk may exceed max_tokens.  Word-boundary
    # cuts keep the exact-slice property, so this cannot corrupt citations.
    enforced: List[Tuple[int, int]] = []
    for a0, a1 in groups:
        enforced.extend(_split_oversize([(a0, a1)], content, max_t, cpt))
    groups = enforced

    records: List[Dict] = []
    for g0, g1 in groups:
        start = g0
        while start < g1 and content[start] in _WS:
            start += 1
        end = g1
        while end > start and content[end - 1] in _WS:
            end -= 1
        body = content[start:end]
        if not body:
            continue
        prefix = _chunk_prefix(article_prefix, heads, start, prefix_max)
        records.append({
            "chunk_index": len(records),
            "text": body,
            "start_char": start,
            "end_char": end,
            "token_count": estimate_tokens(end - start, cpt),
            "context_prefix": prefix,
        })
    return {"chunks": records, "truncated": truncated}


# ---------------------------------------------------------------------------
# Database-backed backfill (mirrors core/content_extractor.py)
# ---------------------------------------------------------------------------

def _settings() -> Dict:
    from config.settings import get_chunk_settings

    return get_chunk_settings()


def _resolve_manager(manager):
    if manager is not None:
        return manager
    try:
        from core.supabase_client import get_supabase_manager

        m = get_supabase_manager()
        if m and m.is_available():
            return m
    except Exception as exc:
        logger.debug("Chunk backfill skipped (no Supabase manager): %s", exc)
    return None


def _resolve_skip_sources(settings: Dict, override: Optional[List[str]]) -> List[str]:
    """Tiering policy list; ``[]`` disables skipping, ``None`` reads settings.

    Settings accept a list (custom_settings.json) or comma-separated string
    (env/secrets); both are normalised here.
    """
    if override is not None:
        return [str(s).strip() for s in override if str(s).strip()]
    raw = settings.get("chunk_skip_sources") or []
    if isinstance(raw, str):
        raw = raw.split(",")
    return [str(s).strip() for s in raw if str(s).strip()]


def chunk_unchunked_articles(
    limit: int = 25,
    dry_run: bool = False,
    manager=None,
    source_filter: Optional[str] = None,
    skip_sources: Optional[List[str]] = None,
    progress: Optional[Callable[[str], None]] = None,
) -> Dict[str, int]:
    """Chunk up to ``limit`` full-text articles that have no chunks yet.

    Returns a ``{articles, chunks, truncated, ...}`` summary; never raises.
    A failed page write leaves the article in the backlog (the NOT EXISTS
    join is the checkpoint), so the next run retries it.  ``skip_sources``
    None → the ``chunk_skip_sources`` storage policy applies; ``[]`` forces
    all sources in.
    """
    settings = _settings()
    if not settings.get("chunking_enabled", True):
        return {"articles": 0, "chunks": 0, "truncated": 0, "disabled": 1}
    manager = _resolve_manager(manager)
    if manager is None:
        return {"articles": 0, "chunks": 0, "truncated": 0, "supabase_unavailable": 1}

    rows = manager.get_articles_for_chunk_backfill(
        limit=max(1, int(limit)),
        source_filter=source_filter,
        skip_sources=_resolve_skip_sources(settings, skip_sources) or None,
    ) or []
    articles = chunks = truncated_articles = 0
    for row in rows:
        article_id = str(row.get("article_id") or "")
        if not article_id:
            continue
        built = build_chunks(row, settings)
        recs = built["chunks"]
        if not recs:
            continue
        run_date = str(row.get("run_date") or "") or time.strftime("%Y-%m-%d")
        for r in recs:
            r["article_id"] = article_id
            r["run_date"] = run_date
            r["truncated"] = built["truncated"]
        articles += 1
        chunks += len(recs)
        if built["truncated"]:
            truncated_articles += 1
        if progress:
            progress(
                f"[CHUNK] {article_id[:8]} -> {len(recs)} chunk(s)"
                + (" (tail truncated)" if built["truncated"] else "")
            )
        if not dry_run and not manager.insert_article_chunks(recs):
            articles -= 1
            chunks -= len(recs)
            if built["truncated"]:
                truncated_articles -= 1
    return {"articles": articles, "chunks": chunks, "truncated": truncated_articles}


def backfill_chunks(
    total_limit: int = 0,
    dry_run: bool = False,
    source_filter: Optional[str] = None,
    skip_sources: Optional[List[str]] = None,
    between_pages_sleep: Optional[float] = None,
    manager=None,
    progress: Optional[Callable[[str], None]] = None,
) -> Dict[str, int]:
    """Drain the chunk backlog. ``total_limit`` 0 means "until empty".

    Dry runs cover exactly one page (rows never mutate, so a second page is
    the same answer).  A page that writes nothing stops the loop rather than
    spinning.
    """
    settings = _settings()
    page_size = max(1, int(settings.get("chunk_backfill_limit", 25)))
    counts = {"articles": 0, "chunks": 0, "truncated": 0}
    total = 0
    while True:
        remaining = (total_limit - total) if total_limit else page_size
        if remaining <= 0:
            break
        res = chunk_unchunked_articles(
            limit=min(page_size, remaining),
            dry_run=dry_run,
            manager=manager,
            source_filter=source_filter,
            skip_sources=skip_sources,
            progress=progress,
        )
        for k in counts:
            counts[k] += res.get(k, 0)
        if dry_run or res.get("disabled") or res.get("supabase_unavailable"):
            break
        total += res["articles"]
        if res["articles"] == 0:
            break
        if total_limit and total >= total_limit:
            break
        if between_pages_sleep:
            time.sleep(between_pages_sleep)
    return counts
