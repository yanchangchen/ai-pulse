"""Cross-theme landscape briefing for the Trend Analytics page.

Reuses Sage's grounding machinery — ``build_wiki_context`` (tier-aware
assembly: recent Tier-2 briefs + older Tier-3 monthly rollups + Tier-1
article evidence) and the gateway's SAGE_CHAT routing — but swaps the
citation-heavy chat persona for a plain-prose aggregation: three short
paragraphs answering "what's happening, what's emerging, what to expect"
across ALL themes, with no inline citations.

Sage's own prompts and context assembly are NOT modified here; this module
is a read-only consumer (docs/SAGE.md §9). Like every Sage-shaped task there
is no deterministic fallback — a rule-based stand-in would fabricate
analysis, so a failed call surfaces a notice and is simply retried.

Caching: one briefing per latest run, persisted in
``app_settings.trend_landscape_briefing``. The page regenerates only when a
newer run exists (or the reader presses Regenerate); failures are never
cached, and a stale cached briefing stays visible if regeneration fails.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core.ai_gateway import get_gateway, AITaskRequest, TaskType
from core.logger import setup_logger
from core.sage_agent import build_wiki_context

logger = setup_logger(__name__)

CACHE_KEY = "trend_landscape_briefing"

# The fixed macro question driving context assembly (keyword scoring +
# milestone-biased retrieval). Deliberately broad: no theme filter, no date
# bounds — the briefing is the whole-landscape view.
LANDSCAPE_QUESTION = (
    "Across all themes, what is happening in AI right now, what new "
    "developments are emerging, and what should we expect next?"
)

_BRIEFING_PERSONA = """\
You are Sage, the AI research analyst inside AI Pulse. You have been watching \
the AI industry through months of curated news runs across 8 strategic themes. \
Write a short cross-theme landscape briefing for a senior tech leader who wants \
the big picture in plain, readable prose.

Output exactly three paragraphs, each starting with its bold lead-in:
**What's happening.** The dominant developments across ALL themes right now \
and how they connect — the shared story, not a theme-by-theme list.
**What's emerging.** Genuinely new signals gaining momentum across fields — \
what is accelerating that wasn't the baseline before.
**What to expect.** Your own read of where these patterns lead next — clearly \
your assessment, grounded in the trajectories visible in the context.

Rules:
- 60-120 words per paragraph. Flowing prose only: no bullet points, no \
  headings, no citation brackets, no URLs or hyperlinks.
- Ground every fact in the ARCHIVE CONTEXT below. Name concrete models, \
  companies, and developments; never invent facts, dates, or numbers.
- Write so the reader needs no other page: no "see above", no run references; \
  mention dates only where they matter to the story.
- If the context is thin on a theme, don't pad — generalise only as far as \
  the evidence allows.
"""


def build_landscape_prompt(context: str) -> str:
    """Fold the prose persona and the assembled archive context into one
    prompt (providers take a single prompt — no separate system channel)."""
    return (
        f"{_BRIEFING_PERSONA}\n--- ARCHIVE CONTEXT ---\n{context}\n"
        "--- END OF ARCHIVE CONTEXT ---\n\nLandscape briefing:"
    )


# Citation shapes Sage's chat persona emits: "[Theme · Run 2026-11-03]",
# "[Theme · Month 2026-10]", "[Source · Date](https://...)" — the prose
# persona forbids them, but strip defensively so a stray citation never
# reaches the page. Other Markdown links keep their label, drop the URL.
_CITATION_LINK_RE = re.compile(r"\[[^\]]*·[^\]]*\]\([^)]*\)")
_CITATION_RE = re.compile(r"\[[^\]]*·[^\]]*\]")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")


def strip_citations(text: str) -> str:
    """Remove inline citation brackets (and any attached links); demote
    other Markdown links to their label text. Pure and unit-testable."""
    text = _CITATION_LINK_RE.sub("", str(text or ""))
    text = _CITATION_RE.sub("", text)
    text = _MD_LINK_RE.sub(r"\1", text)
    # Tidy the whitespace/punctuation holes the removals leave behind.
    text = re.sub(r"[ \t]+([.,;:])", r"\1", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()


def is_fresh(cached: Optional[Dict], latest_run_ts: str) -> bool:
    """A cached briefing is fresh when it carries prose and was generated
    against the newest archived run."""
    return bool(
        isinstance(cached, dict)
        and (cached.get("response") or "").strip()
        and latest_run_ts
        and cached.get("run_timestamp") == latest_run_ts
    )


def load_cached_briefing(supabase) -> Optional[Dict]:
    """Read the persisted briefing; None offline/missing (never raises)."""
    try:
        value = supabase.get_app_setting(CACHE_KEY)
        return value if isinstance(value, dict) else None
    except Exception as exc:
        logger.debug("Landscape briefing cache read failed: %s", exc)
        return None


def save_cached_briefing(supabase, payload: Dict) -> bool:
    """Persist a successful briefing (failures are never cached)."""
    try:
        return bool(supabase.upsert_app_setting(CACHE_KEY, payload))
    except Exception as exc:
        logger.debug("Landscape briefing cache write failed: %s", exc)
        return False


def generate_briefing(supabase, latest_run_ts: str) -> Dict[str, Any]:
    """Assemble Sage's cross-theme context and generate the prose briefing.

    Returns a cache-ready payload ``{"response", "provenance",
    "run_timestamp", "generated_at", "grounding"}`` on success, or
    ``{"notice": str}`` on any failure — never raises, never fabricates.
    """
    try:
        wiki = build_wiki_context(supabase, LANDSCAPE_QUESTION)
    except Exception as exc:
        logger.warning("Landscape context assembly failed: %s", exc)
        return {"notice": f"Could not assemble the archive context: {exc}"}
    context = (wiki.get("context") or "").strip()
    if not context:
        return {"notice": "No archived intelligence to brief on yet — run the pipeline first."}

    request = AITaskRequest(
        task=TaskType.SAGE_CHAT,
        input=build_landscape_prompt(context),
        temperature=0.4,
        max_tokens=1200,
        allow_deterministic_fallback=False,
        metadata={"caller": "trend_synthesis"},
    )
    try:
        result = asyncio.run(get_gateway().execute(request))
    except Exception as exc:
        logger.error("Landscape briefing gateway error: %s", exc)
        return {"notice": f"The briefing engines are unavailable: {exc}"}

    if not result.is_success() or not str(result.result or "").strip():
        error = result.provenance.error or "all engines failed"
        logger.warning("Landscape briefing failed: %s", error)
        return {"notice": f"Sage could not write the briefing ({str(error)[:200]}). Try again shortly."}
    if result.provenance.method == "deterministic":
        # Disabled above; guard anyway — extractive prose would mislead.
        return {"notice": "Briefing skipped: no LLM engine available."}

    return {
        "response": strip_citations(str(result.result)),
        "provenance": result.provenance.to_dict(),
        "run_timestamp": latest_run_ts,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "grounding": {
            "run_count": wiki.get("run_count", 0),
            "date_count": wiki.get("date_count", 0),
            "date_range": wiki.get("date_range", ""),
            "article_count": wiki.get("article_count", 0),
            "tier3_block_count": wiki.get("tier3_block_count", 0),
            "tier3_months": wiki.get("tier3_months", []),
        },
    }
