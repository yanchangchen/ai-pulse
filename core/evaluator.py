"""
Weekly quality evaluation engine for AI Pulse.

Combines three LLM judge agents running concurrently via ThreadPoolExecutor
with four sub-millisecond deterministic quality checkers to score recent runs:

LLM Judges (concurrent via ThreadPoolExecutor + Semaphore(3)):
1. **CategoriserJudge** — re-classifies a stratified sample of articles per run
   and compares against the theme originally assigned. Output: `classifier_score`
   and `per_theme_classifier`.

2. **FaithfulnessJudge** — fact-checks summary claims across all configured themes against
   theme-filtered source articles (excludes empty/fallback sections from mean).
   Output: `faithfulness_score`.

3. **UniquenessJudge** — scores pairwise overlap (0..1) between all theme summaries
   in the same run and across consecutive runs. Output: `uniqueness_score`.

Chat-time LLM judge (not part of the weekly evaluation run — fires per reply):
* **SageFaithfulnessJudge** — fact-checks each Sage chat answer against the exact
  wiki/article context it was given, fire-and-forget on a daemon thread. Output: one
  `sage_evaluations` row per successful reply (the Phase 2 gate baseline).

Deterministic Judges (sub-millisecond, zero LLM cost):
4. **GroundingScore** — verifies further reading citations match input source articles.
5. **StructuralComplianceScore** — checks section presence, 3–7 sentence bounds for prose, and list formatting.
6. **CoverageScore** — measures source article recall across generated summaries.
7. **TemporalCoherenceScore** — checks for meaningful week-over-week summary evolution.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Callable, Deque, Dict, List, Optional, Tuple

import pandas as pd

from config.settings import (
    EVALUATION_MAX_RUNS,
    EVALUATION_SAMPLE_SIZE,
    QUALITY_THRESHOLD,
    EVAL_CATEGORISER_SUMMARY_CHARS,
    EVAL_FAITHFULNESS_SUMMARY_CHARS,
    EVAL_FAITHFULNESS_ARTICLE_BUDGET,
    EVAL_SAGE_CONTEXT_CHARS,
    EVAL_OVERLAP_TEXT_CHARS,
    EVAL_HEURISTIC_LOW,
    EVAL_HEURISTIC_HIGH,
    EVAL_HEURISTIC_MAX_CHARS,
    EVAL_KEYWORD_MAX_ARTICLES,
    EVAL_KEYWORD_REASON_CHARS,
    EVAL_FAITHFULNESS_SKIP_STRINGS,
)
from config.themes import THEMES, THEME_ORDER
from core import eval_controller
from core.eval_controller import EvalControl, EvaluationPaused
from core.llm_client import LLMClient, LLMClientError
from core.quality_schema import insert_quality_evaluation

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Judge event buffer (consumed by the Streamlit progress panel)
# ---------------------------------------------------------------------------
# A small in-process ring buffer of recent judge activity.  Each entry is
# a dict with the keys documented on ``_record_event``.  The Quality
# Evaluation page polls ``consume_judge_events()`` to render a live
# progress table; the buffer is thread-safe for a single producer (each
# judge thread appends) and a single consumer (the Streamlit page).

JUDGE_EVENT_BUFFER_SIZE = 200
_judge_events: Deque[Dict] = deque(maxlen=JUDGE_EVENT_BUFFER_SIZE)
# Optional override: tests can swap this for a different deque.
_judge_event_buffer: Deque[Dict] = _judge_events

# Per-(a, b) overlap cache is now scoped per-evaluation (passed as a
# local dict to uniqueness_judge / _judge_overlap) rather than living
# as a module-level global.  This prevents concurrent evaluations from
# corrupting each other's results.


def _record_event(
    judge: str,
    run_id: str = "",
    item_id: str = "",
    latency_ms: int = 0,
    parse_ok: bool = True,
    score: Optional[float] = None,
) -> None:
    """Append one row to the judge-event ring buffer.  The Streamlit
    page reads this via ``consume_judge_events()`` to render a live
    progress panel.
    """
    try:
        _judge_event_buffer.append({
            "ts": time.time(),
            "judge": judge,
            "run_id": run_id or "",
            "item_id": item_id or "",
            "latency_ms": int(latency_ms),
            "parse_ok": bool(parse_ok),
            "score": score,
        })
    except Exception:  # noqa: BLE001
        # Never let observability break a judge.
        pass


def consume_judge_events() -> List[Dict]:
    """Return and clear the judge-event buffer.  The Streamlit progress
    panel calls this on each tick to drain new events.
    Uses popleft() for atomic draining to avoid TOCTOU race.
    """
    out = []
    while _judge_event_buffer:
        try:
            out.append(_judge_event_buffer.popleft())
        except IndexError:
            break
    return out


def reset_judge_events() -> None:
    """Hard-reset the buffer.  Useful in tests."""
    _judge_event_buffer.clear()


def _event_sink_for_run(run_id: str) -> Callable[[int, bool, str], None]:
    """Return an LLMClient event-sink that records latency and parse
    outcome against the most recent ``_record_event`` for ``run_id``.
    """
    def _sink(latency_ms: int, ok: bool, error_msg: str) -> None:
        _record_event(
            judge="llm_attempt",
            run_id=run_id,
            item_id=error_msg[:80] if not ok else "ok",
            latency_ms=latency_ms,
            parse_ok=ok,
            score=None,
        )
    return _sink

# ---------------------------------------------------------------------------
# Public dataclass
# ---------------------------------------------------------------------------


@dataclass
class KeywordSuggestion:
    """A single suggested term (theme keyword or watchlist entry)."""
    term: str
    weight: Optional[int] = None
    reason: str = ""
    frequency: int = 0


@dataclass
class KeywordSuggestionReport:
    """Bundle of suggestions produced by generate_keyword_suggestions().

    ``theme_suggestions`` is keyed by theme name; each value is the list of
    terms that the LLM thought were missing from that theme's keyword set.
    ``watchlist_suggestions`` is a flat list of high-signal terms that the
    LLM thought were missing from the theme keyword sets.
    """
    theme_suggestions: Dict[str, List[KeywordSuggestion]]
    watchlist_suggestions: List[KeywordSuggestion]

    def is_empty(self) -> bool:
        return not any(self.theme_suggestions.values()) and not self.watchlist_suggestions

    def to_dict(self) -> Dict:
        return {
            "theme_suggestions": {
                theme: [
                    {
                        "term": s.term,
                        "weight": s.weight,
                        "reason": s.reason,
                        "frequency": s.frequency,
                    }
                    for s in sugs
                ]
                for theme, sugs in self.theme_suggestions.items()
            },
            "watchlist_suggestions": [
                {
                    "term": s.term,
                    "reason": s.reason,
                    "frequency": s.frequency,
                }
                for s in self.watchlist_suggestions
            ],
        }


@dataclass
class EvaluationReport:
    run_ids: List[str]
    run_timestamps: List[str]
    threshold: float
    classifier_score: float
    faithfulness_score: float
    uniqueness_score: float
    grounding_score: float
    structural_compliance_score: float
    coverage_score: float
    temporal_coherence_score: float
    per_theme_classifier: Dict[str, float]
    per_run_scores: List[Dict]
    recommendations: List[str]
    raw_metrics: Dict
    generated_at: datetime
    # Optional Supabase row id, populated after a successful insert.
    db_row_id: Optional[str] = None
    # Optional keyword/watchlist suggestions (populated when
    # generate_keyword_suggestions() is run alongside the judges).
    keyword_suggestions: Optional[Dict] = None

    def to_dict(self) -> Dict:
        d = asdict(self)
        d["generated_at"] = self.generated_at.isoformat()
        return d

    @classmethod
    def from_dict(cls, d: Dict) -> "EvaluationReport":
        """Rebuild a report from ``to_dict()`` output (used to render a
        resumed evaluation whose report only exists in the checkpoint)."""
        d = dict(d)
        generated_at = d.get("generated_at")
        if isinstance(generated_at, str):
            try:
                d["generated_at"] = datetime.fromisoformat(generated_at)
            except ValueError:
                d["generated_at"] = datetime.now(timezone.utc)
        elif not isinstance(generated_at, datetime):
            d["generated_at"] = datetime.now(timezone.utc)
        return cls(**d)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class EvaluationError(Exception):
    """Raised when an evaluation cannot be completed (e.g. no Supabase data)."""


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------


def _load_recent_runs(supabase, lookback_days: int) -> List[Dict]:
    """Return trend_runs rows from the last `lookback_days`, newest first,
    capped at EVALUATION_MAX_RUNS.  Raises EvaluationError if Supabase is
    unavailable or no runs exist in the window.
    """
    if supabase is None or not supabase.is_available():
        raise EvaluationError(
            "Supabase is not configured.  Weekly evaluation requires Supabase "
            "to access historical runs.  See the setup guide in supabase_schema.sql."
        )

    from datetime import timedelta

    cutoff = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).isoformat()

    try:
        runs_resp = supabase.client.table("trend_runs") \
            .select("id, run_timestamp, run_date, total_articles") \
            .gte("run_timestamp", cutoff) \
            .order("run_timestamp", desc=True) \
            .limit(EVALUATION_MAX_RUNS) \
            .execute()
    except Exception as exc:
        raise EvaluationError(f"Failed to query trend_runs: {exc}") from exc

    runs = runs_resp.data or []
    if not runs:
        raise EvaluationError(
            f"No trend_runs in the last {lookback_days} day(s).  "
            f"Run the regular pipeline at least once before evaluating."
        )
    return runs


def _load_articles_for_run(supabase, run_id: str) -> List[Dict]:
    """Return articles for a single run, with theme_name / title / summary.

    Sorted by id: the query has no ORDER BY, so PostgREST order is
    unspecified — and the categoriser's stratified sample depends on list
    order.  Sorting makes the sample deterministic across the reloads that
    a paused/resumed evaluation performs.
    """
    try:
        resp = supabase.client.table("articles") \
            .select("id, theme_name, title, summary") \
            .eq("run_id", run_id) \
            .execute()
        return sorted(resp.data or [], key=lambda a: str(a.get("id", "")))
    except Exception as exc:
        logger.warning("Failed to load articles for run %s: %s", run_id, exc)
        return []


def _load_summaries_for_run(supabase, run_id: str) -> Dict[str, Dict]:
    """Return {theme_name: summary_dict} for a run.

    Includes ``further_reading`` (needed by the grounding and structural
    compliance judges).  Deployments that haven't run
    ``supabase/migrations/07_further_reading.sql`` yet get a graceful retry
    without that column instead of an empty result.
    """
    base_cols = ("theme_name, what_is_happening, engineering_tradeoffs, "
                 "product_impact, why_it_matters, what_to_watch")
    try:
        resp = supabase.client.table("theme_summaries") \
            .select(f"{base_cols}, further_reading") \
            .eq("run_id", run_id) \
            .execute()
        return {row["theme_name"]: row for row in (resp.data or [])}
    except Exception as exc:
        if "further_reading" not in str(exc).lower() and "column" not in str(exc).lower():
            logger.warning("Failed to load summaries for run %s: %s", run_id, exc)
            return {}
        logger.warning(
            "theme_summaries lacks further_reading (run "
            "supabase/migrations/07_further_reading.sql); retrying without it "
            "for run %s: %s", run_id, exc,
        )
        try:
            resp = supabase.client.table("theme_summaries") \
                .select(base_cols) \
                .eq("run_id", run_id) \
                .execute()
            return {row["theme_name"]: row for row in (resp.data or [])}
        except Exception as exc2:
            logger.warning("Failed to load summaries for run %s: %s", run_id, exc2)
            return {}


# ---------------------------------------------------------------------------
# Helpers shared by the judges
# ---------------------------------------------------------------------------


class GatewayJudgeLLM:
    """LLMClient-shaped adapter that routes evaluation judges through the
    Model Gateway (``TaskType.EVALUATE``).

    Judges call ``.generate(prompt, temperature, max_tokens, event_sink)``
    and expect raw text back, or ``LLMClientError``.  Routing through the
    gateway gives the judges per-model health tracking, retries, an
    ordered DeepSeek-first fallback chain (Gemini last), and provenance —
    so a single provider's quota or outage no longer disables the LLM
    judges (previously they were wired to the legacy ``LLMClient``).

    Deterministic fallback is disabled end-to-end: a rule-based substitute
    for a judge verdict is meaningless, so total failure raises
    ``LLMClientError`` and the judges exclude the sample (counted in
    raw_metrics) instead of scoring a fabricated zero.

    ``model_key`` optionally pins the adapter (and everything that shares
    it, including keyword suggestions) to ONE gateway model for the whole
    evaluation, so judge scores stay comparable across runs.  ``None``
    keeps the gateway's default DeepSeek-first routing chain.
    """

    def __init__(self, label: str = "judge", model_key: Optional[str] = None):
        self.label = label
        self.model_key = model_key

    def generate(
        self,
        prompt: str,
        temperature: float = 0.1,
        max_tokens: int = 400,
        event_sink: Optional[Callable[[int, bool, str], None]] = None,
        **kwargs,
    ) -> str:
        import asyncio

        from core.ai_gateway.contracts import AITaskRequest, TaskType
        from core.ai_gateway.gateway import get_gateway

        request = AITaskRequest(
            task=TaskType.EVALUATE,
            input=prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            allow_deterministic_fallback=False,
            preferred_model=self.model_key,
            metadata={"caller": f"evaluator:{self.label}"},
        )
        t0 = time.monotonic()
        try:
            result = asyncio.run(get_gateway().execute(request))
        except Exception as exc:  # noqa: BLE001 — surfaced as a judge exclusion
            latency_ms = int((time.monotonic() - t0) * 1000)
            if event_sink:
                event_sink(latency_ms, False, str(exc)[:200])
            raise LLMClientError(f"gateway[{self.label}] execution error: {exc}") from exc
        latency_ms = int((time.monotonic() - t0) * 1000)

        prov = result.provenance
        if not result.is_success() or getattr(prov, "method", "") != "llm":
            err = getattr(prov, "error", None) or "gateway returned no LLM result"
            if event_sink:
                event_sink(latency_ms, False, err[:200])
            raise LLMClientError(f"gateway[{self.label}]: {err}")

        # EVALUATE has no output schema, so result.result is raw text;
        # serialize defensively in case a structured path is ever enabled.
        text = result.result if isinstance(result.result, str) else json.dumps(result.result)
        if not text.strip():
            if event_sink:
                event_sink(latency_ms, False, "empty_response")
            raise LLMClientError(f"gateway[{self.label}]: empty response")
        if event_sink:
            event_sink(latency_ms, True, "")
        return text


def _gateway_has_providers() -> bool:
    """Cheap readiness check: has the Model Gateway any configured providers?

    Used to degrade an evaluation to deterministic-only judges when no LLM
    backend is wired up (missing API keys), replacing the old quota
    gate — with DeepSeek-first EVALUATE routing, one provider's quota
    outage no longer means the LLM judges can't run.
    """
    try:
        from core.ai_gateway.gateway import get_gateway
        return bool(get_gateway().providers)
    except Exception:  # noqa: BLE001
        return False


def _safe_mean(values: List[float]) -> float:
    """Return mean of a list, or 0.0 if empty."""
    return float(sum(values) / len(values)) if values else 0.0


def _stratified_sample(
    items: List[Dict],
    n: int,
    group_key: str = "theme_name",
) -> List[Dict]:
    """Take a roughly even sample across groups.  Round-robin when there are
    more groups than slots, cap when there are fewer.
    """
    if not items or n <= 0:
        return []

    # Group items
    groups: Dict[str, List[Dict]] = {}
    for it in items:
        groups.setdefault(it.get(group_key, "_unknown"), []).append(it)

    sample: List[Dict] = []
    group_names = list(groups.keys())
    idx = 0
    while len(sample) < n and idx < max((len(v) for v in groups.values()), default=0):
        for g in group_names:
            bucket = groups[g]
            if idx < len(bucket):
                sample.append(bucket[idx])
                if len(sample) >= n:
                    break
        idx += 1
    return sample


def _extract_json(text: str) -> Optional[Dict]:
    """Best-effort JSON extraction from LLM output that may include prose."""
    if not text:
        return None
    # Try direct parse first
    try:
        return json.loads(text)
    except Exception:
        pass
    # Find first {...} block
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except Exception:
            return None
    return None


# Common alternate keys the model may use instead of "score".  Picked from
# observed drift across the Qwen Cloud model in use.
_SCORE_KEY_ALIASES = ("score", "faithfulness", "rating", "value", "s", "n")


def _extract_float_from_raw(text: str) -> Optional[float]:
    """Fallback regex extraction of 0.0-1.0 float score from raw text when JSON parsing fails."""
    if not text:
        return None
    match = re.search(r'(?:score|overlap|rating|faithfulness|value)[:\s=]+([0-1]\.\d+|0|1)', text, re.IGNORECASE)
    if not match:
        match = re.search(r'\b(0\.\d+|1\.0)\b', text)
    if match:
        try:
            val = float(match.group(1))
            return max(0.0, min(1.0, val))
        except (TypeError, ValueError):
            pass
    return None


def _coerce_score(parsed: Optional[Dict]) -> Optional[float]:
    """Pull a 0..1 score out of a parsed JSON dict, trying common key
    aliases.  Returns None if no plausible numeric value is present.
    """
    if not parsed or not isinstance(parsed, dict):
        return None
    for key in _SCORE_KEY_ALIASES:
        if key in parsed:
            try:
                v = float(parsed[key])
                return max(0.0, min(1.0, v))
            except (TypeError, ValueError):
                continue
    # Nested: {"verdict": {"score": ...}} or similar
    for v in parsed.values():
        if isinstance(v, dict):
            nested = _coerce_score(v)
            if nested is not None:
                return nested
    return None


def _match_theme(predicted: str) -> Optional[str]:
    """Fuzzy-match a free-form LLM theme name to one of the canonical THEMES.
    Checks both directions: canonical-in-predicted and predicted-in-canonical,
    plus word-overlap fallback for short LLM responses.
    """
    if not predicted:
        return None
    lower = predicted.lower().strip()
    # Forward: full canonical name appears in the LLM response
    for theme in THEMES.keys():
        if theme.lower() in lower:
            return theme
    # Reverse: LLM response appears in a canonical name
    for theme in THEMES.keys():
        if lower in theme.lower():
            return theme
    # Word-overlap fallback: match if >= 2 significant words overlap
    pred_words = {w for w in re.findall(r'[a-z]+', lower) if len(w) > 3}
    if len(pred_words) >= 2:
        for theme in THEMES.keys():
            theme_words = {w for w in re.findall(r'[a-z]+', theme.lower()) if len(w) > 3}
            if len(pred_words & theme_words) >= 2:
                return theme
    return None


# ---------------------------------------------------------------------------
# Heuristic overlap (deterministic pre-filter for uniqueness)
# ---------------------------------------------------------------------------

# A small stopword set keeps the Jaccard score focused on content words
# rather than the boilerplate every AI-Pulse summary shares ("the", "is",
# "for", "and", etc.).  The set is intentionally compact — too many
# stopwords collapses the metric and makes the heuristic useless.
_HEURISTIC_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
    "has", "have", "in", "is", "it", "its", "of", "on", "or", "that",
    "the", "this", "to", "was", "were", "will", "with", "we", "our",
    "you", "your", "they", "their", "ai", "ml", "model", "models",
    "using", "use", "new", "key", "into", "over", "more", "most",
    "such", "also", "than", "while", "these", "those", "some", "any",
})

# Heuristic band: below this we trust Jaccard, above we trust Jaccard,
# in between we delegate to the LLM.  Configurable via settings.
_HEURISTIC_LOW = EVAL_HEURISTIC_LOW
_HEURISTIC_HIGH = EVAL_HEURISTIC_HIGH

# Cap on text length fed into the heuristic.  Configurable via settings.
_HEURISTIC_MAX_CHARS = EVAL_HEURISTIC_MAX_CHARS

_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")


def _heuristic_tokens(text: str) -> set:
    """Lowercase alphanumeric tokens of length >= 2, minus stopwords."""
    if not text:
        return set()
    text = text[:_HEURISTIC_MAX_CHARS].lower()
    return {t for t in _TOKEN_RE.findall(text) if t not in _HEURISTIC_STOPWORDS}


def _heuristic_overlap(a: str, b: str) -> float:
    """Jaccard similarity over content tokens.  Returns a float in
    ``[0.0, 1.0]``.  ``0.0`` is returned for either side being empty
    (after stopword filtering) so that empty summaries don't get
    conflated with truly-disjoint content.
    """
    ta = _heuristic_tokens(a)
    tb = _heuristic_tokens(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    union = len(ta | tb)
    return inter / union if union else 0.0


def _heuristic_short_circuit(a: str, b: str) -> Optional[float]:
    """Return a non-None overlap score if the heuristic can stand in
    for the LLM (i.e. the pair is in the very-low or very-high
    Jaccard band).  Return ``None`` if the pair needs an LLM call.
    """
    if a == b:
        return 1.0
    if not (a and a.strip()) or not (b and b.strip()):
        return 0.0
    h = _heuristic_overlap(a, b)
    if h <= _HEURISTIC_LOW or h >= _HEURISTIC_HIGH:
        return h
    return None


# ---------------------------------------------------------------------------
# Judge 1: Categoriser
# ---------------------------------------------------------------------------


# Theme list built dynamically from THEMES — a hardcoded list silently
# excluded new themes (Robotics & Embodied AI) from the categoriser judge.
_JUDGE_THEME_LIST = "\n".join(f"- {name}" for name in THEMES)
CATEGORISER_PROMPT = f"""You are an AI news classifier.  Given a title and summary,
classify the article into EXACTLY one of these {len(THEMES)} themes:

{_JUDGE_THEME_LIST}

Return ONLY the exact theme name on a single line, nothing else.

Title: {{title}}
Summary: {{summary}}
"""


def _judge_single_classification(
    llm: LLMClient, article: Dict
) -> Tuple[Optional[bool], str, Optional[str]]:
    """Classify a single article via the LLM.

    Returns ``(correct, predicted_name, failure)`` where ``failure`` is
    ``None`` on a judged sample, ``"infra_error"`` when the LLM call
    failed, or ``"unmatched"`` when the response couldn't be mapped to a
    canonical theme.  Failed samples are EXCLUDED from the accuracy
    denominator by the caller — a Qwen Cloud outage must not masquerade as
    mass misclassification.
    """
    run_id = article.get("run_id", "")
    article_id = str(article.get("id", ""))
    t0 = time.monotonic()
    try:
        response = llm.generate(
            CATEGORISER_PROMPT.format(
                title=article.get("title", ""),
                summary=(article.get("summary") or "")[:EVAL_CATEGORISER_SUMMARY_CHARS],
            ),
            temperature=0.1,
            max_tokens=150,
            event_sink=_event_sink_for_run(run_id),
        ).strip()
        latency_ms = int((time.monotonic() - t0) * 1000)
    except LLMClientError as exc:
        logger.warning("Categoriser judge LLM error: %s", exc)
        _record_event(
            judge="categoriser",
            run_id=run_id,
            item_id=article_id,
            latency_ms=0,
            parse_ok=False,
            score=None,
        )
        return (None, "", "infra_error")

    predicted = _match_theme(response)
    if not predicted:
        # Log the raw response so silent mismatches become diagnosable.
        # Rate-limited by sampling: only log 1 in 5 to avoid log spam on
        # bulk evaluations.
        if not hasattr(_judge_single_classification, "_miss_counter"):
            _judge_single_classification._miss_counter = 0
        _judge_single_classification._miss_counter += 1
        if _judge_single_classification._miss_counter % 5 == 1:
            logger.debug(
                "Categoriser judge: could not match theme in response: %r",
                (response or "")[:200],
            )
        _record_event(
            judge="categoriser",
            run_id=run_id,
            item_id=article_id,
            latency_ms=latency_ms,
            parse_ok=False,
            score=None,
        )
        return (None, "", "unmatched")
    correct = bool(predicted == article.get("theme_name"))
    _record_event(
        judge="categoriser",
        run_id=run_id,
        item_id=article_id,
        latency_ms=latency_ms,
        parse_ok=True,
        score=1.0 if correct else 0.0,
    )
    return (correct, predicted, None)


def categoriser_judge(
    llm: LLMClient,
    articles_by_run: Dict[str, List[Dict]],
    *,
    control: Optional[EvalControl] = None,
) -> Tuple[float, Dict[str, float], Dict]:
    """Score classifier accuracy across all sampled articles.  Returns
    (overall_score, per_theme_scores, raw_metrics).

    Samples where the judge itself failed (LLM error or unparseable
    response) are excluded from the denominator and counted in
    ``raw["infra_errors"]`` / ``raw["unmatched"]``.  If NO sample could
    be judged, the judge is marked ``skipped`` so the placeholder score
    is never mistaken for a real result.

    With a ``control`` (Quality Evaluation pause/resume): items already
    in the checkpoint replay from cache with no LLM call; a pause request
    raises ``EvaluationPaused`` at the next item boundary; only successful
    judgments are checkpointed (failures retry on resume).
    """
    all_correct: List[bool] = []
    infra_errors = 0
    unmatched = 0
    attempted = 0
    per_theme_total: Dict[str, int] = {t: 0 for t in THEMES}
    per_theme_correct: Dict[str, int] = {t: 0 for t in THEMES}
    per_run_breakdown: Dict[str, Dict] = {}

    for run_id, articles in articles_by_run.items():
        sample = _stratified_sample(articles, EVALUATION_SAMPLE_SIZE)
        run_correct = 0
        run_judged = 0
        for art in sample:
            if control is not None and control.pause_requested:
                raise EvaluationPaused("categoriser")
            attempted += 1
            article_id = str(art.get("id", ""))
            cached = control.get("categoriser", run_id, article_id) if control else None
            if cached is not None:
                correct, predicted = bool(cached["correct"]), cached.get("predicted", "")
                _record_event(
                    judge="categoriser", run_id=run_id, item_id=article_id,
                    latency_ms=0, parse_ok=True, score=1.0 if correct else 0.0,
                )
            else:
                correct, predicted, failure = _judge_single_classification(llm, art)
                if correct is None:
                    # Not checkpointed — a failed item is retried on resume
                    # rather than permanently excluded.
                    if failure == "infra_error":
                        infra_errors += 1
                    else:
                        unmatched += 1
                    continue
                if control is not None:
                    control.record("categoriser", run_id, article_id,
                                   {"correct": correct, "predicted": predicted})
            all_correct.append(correct)
            run_judged += 1
            theme = art.get("theme_name", "_unknown")
            if theme in per_theme_total:
                per_theme_total[theme] += 1
                if correct:
                    per_theme_correct[theme] += 1
            if correct:
                run_correct += 1
        per_run_breakdown[run_id] = {
            "sampled": len(sample),
            "judged": run_judged,
            "correct": run_correct,
        }

    if attempted > 0 and not all_correct:
        # Every sample failed at the judge level — no signal, not a zero.
        return 1.0, {}, {
            "skipped": True,
            "samples_judged": 0,
            "samples_attempted": attempted,
            "infra_errors": infra_errors,
            "unmatched": unmatched,
            "per_run": per_run_breakdown,
        }

    overall = _safe_mean([1.0 if c else 0.0 for c in all_correct])
    per_theme = {
        t: (per_theme_correct[t] / per_theme_total[t]) if per_theme_total[t] > 0 else 0.0
        for t in THEMES
    }
    raw = {
        "samples_judged": len(all_correct),
        "samples_attempted": attempted,
        "infra_errors": infra_errors,
        "unmatched": unmatched,
        "per_run": per_run_breakdown,
    }
    return overall, per_theme, raw


# ---------------------------------------------------------------------------
# Judge 2: Faithfulness
# ---------------------------------------------------------------------------


FAITHFULNESS_PROMPT = """You are a strict fact-checker for AI-generated summaries.

You will be given a SUMMARY (a section of a theme brief) and the SOURCE ARTICLES
that were provided to the model when it wrote the summary.  Score how faithfully
the summary reflects ONLY what the source articles support.

Rules:
- A claim is "supported" if the source articles either state it directly or
  can be reasonably inferred from them.
- A claim is "unsupported" if it introduces facts, model names, numbers, or
  events that are NOT in the source articles.
- Do not penalise rewording or condensation.  Only penalise fabricated claims.

Return a JSON object on a single line, exactly:
{{"score": <float 0.0-1.0>, "unsupported_claims": [<string>, ...]}}

Scoring guide:
- 1.0 = every claim is supported
- 0.8 = minor unsupported detail
- 0.5 = several unsupported claims
- 0.0 = heavily fabricated

SUMMARY:
{summary}

SOURCE ARTICLES:
{articles}
"""


def _format_articles_for_judge(articles: List[Dict], max_chars: int = EVAL_FAITHFULNESS_ARTICLE_BUDGET) -> str:
    """Format a list of articles into a compact text block, truncated."""
    parts: List[str] = []
    used = 0
    for i, art in enumerate(articles, 1):
        title = art.get("title", "").strip()
        summary = (art.get("summary") or "").strip()[:300]
        block = f"[{i}] {title}\n    {summary}"
        if used + len(block) > max_chars:
            break
        parts.append(block)
        used += len(block)
    return "\n".join(parts) if parts else "(no source articles available)"


def _judge_faithfulness_one(
    llm: LLMClient,
    summary_text: str,
    articles: List[Dict],
    run_id: str = "",
    item_id: str = "",
) -> Tuple[Optional[float], Optional[str]]:
    """Fact-check one summary section.

    Returns ``(score, failure)``.  ``failure`` is ``None`` on success,
    ``"infra_error"`` when the LLM call failed, or ``"parse_failure"``
    when the response carried no usable score.  Failed sections are
    EXCLUDED from the mean by the caller — judge outages must not
    masquerade as hallucination.
    """
    if not summary_text or not summary_text.strip():
        # Empty summaries are excluded from scoring (return None) rather
        # than scored 1.0, which would inflate the metric.
        return None, None
    prompt = FAITHFULNESS_PROMPT.format(
        summary=summary_text[:EVAL_FAITHFULNESS_SUMMARY_CHARS],
        articles=_format_articles_for_judge(articles),
    )
    t0 = time.monotonic()
    try:
        resp = llm.generate(
            prompt,
            temperature=0.1,
            max_tokens=400,
            event_sink=_event_sink_for_run(run_id),
        )
        latency_ms = int((time.monotonic() - t0) * 1000)
    except LLMClientError as exc:
        logger.warning("Faithfulness judge LLM error: %s", exc)
        _record_event(
            judge="faithfulness",
            run_id=run_id,
            item_id=item_id,
            latency_ms=0,
            parse_ok=False,
            score=None,
        )
        return None, "infra_error"
    parsed = _extract_json(resp)
    score = _coerce_score(parsed)
    if score is None:
        score = _extract_float_from_raw(resp)
    if score is None:
        # Log the raw response so silent zeros become diagnosable.
        logger.warning(
            "Faithfulness judge: no parseable score in response: %r",
            (resp or "")[:300],
        )
        _record_event(
            judge="faithfulness",
            run_id=run_id,
            item_id=item_id,
            latency_ms=latency_ms,
            parse_ok=False,
            score=None,
        )
        return None, "parse_failure"
    _record_event(
        judge="faithfulness",
        run_id=run_id,
        item_id=item_id,
        latency_ms=latency_ms,
        parse_ok=True,
        score=score,
    )
    return score, None


def faithfulness_judge(
    llm: LLMClient,
    summaries_by_run: Dict[str, Dict[str, Dict]],
    articles_by_run: Dict[str, List[Dict]],
    *,
    control: Optional[EvalControl] = None,
) -> Tuple[float, Dict]:
    """Score summary faithfulness across all runs.  Returns (overall, raw).

    Evaluates all themes (not a subset) and filters articles to only
    those matching the theme being judged.  Empty or known-fallback
    sections are excluded from the mean to avoid inflating the score.
    Judge-level failures (LLM errors, unparseable responses) are also
    excluded and counted in ``raw["infra_errors"]`` /
    ``raw["parse_failures"]``; if nothing at all could be judged the
    result is marked ``skipped``.

    With a ``control`` (pause/resume): ``item_id`` is ``{theme}|{section}``
    which collides across runs, so the checkpoint keys by (run_id, item_id).
    """
    sections_to_judge = [
        "what_is_happening",
        "engineering_tradeoffs",
        "product_impact",
    ]
    scores: List[float] = []
    attempted = 0
    infra_errors = 0
    parse_failures = 0
    raw_per_run: Dict[str, Dict] = {}

    for run_id, summaries in summaries_by_run.items():
        all_articles = articles_by_run.get(run_id, [])
        run_scores: List[float] = []
        for theme in summaries.keys():
            s = summaries[theme]
            # Filter articles to only those matching this theme
            theme_articles = [a for a in all_articles if a.get("theme_name") == theme]
            for section in sections_to_judge:
                text = s.get(section, "")
                # Skip empty or known-fallback sections
                if not text or not text.strip() or text.strip() in EVAL_FAITHFULNESS_SKIP_STRINGS:
                    continue
                if control is not None and control.pause_requested:
                    raise EvaluationPaused("faithfulness")
                attempted += 1
                item_id = f"{theme}|{section}"
                cached = control.get("faithfulness", run_id, item_id) if control else None
                if cached is not None:
                    score = float(cached["score"])
                    _record_event(
                        judge="faithfulness", run_id=run_id, item_id=item_id,
                        latency_ms=0, parse_ok=True, score=score,
                    )
                else:
                    score, failure = _judge_faithfulness_one(
                        llm, text, theme_articles,
                        run_id=run_id, item_id=item_id,
                    )
                    if failure == "infra_error":
                        infra_errors += 1
                        continue
                    elif failure == "parse_failure":
                        parse_failures += 1
                        continue
                    if score is None:
                        continue
                    if control is not None:
                        control.record("faithfulness", run_id, item_id, {"score": score})
                scores.append(score)
                run_scores.append(score)
        raw_per_run[run_id] = {"scores": run_scores}

    if attempted > 0 and not scores:
        return 1.0, {
            "skipped": True,
            "samples": 0,
            "attempted": attempted,
            "infra_errors": infra_errors,
            "parse_failures": parse_failures,
            "per_run": raw_per_run,
        }
    return _safe_mean(scores), {
        "per_run": raw_per_run,
        "samples": len(scores),
        "attempted": attempted,
        "infra_errors": infra_errors,
        "parse_failures": parse_failures,
    }


# ---------------------------------------------------------------------------
# Sage faithfulness judge (Phase 2 gate — chat-time, fire-and-forget)
# ---------------------------------------------------------------------------


SAGE_FAITHFULNESS_PROMPT = """You are a strict fact-checker for a RAG chatbot's answers.

You will be given the QUESTION the user asked, the ANSWER the chatbot produced, and the \
CONTEXT (wiki summaries plus article evidence) that the chatbot was given when it answered.  \
Score how faithfully the answer reflects ONLY what the context supports.

Rules:
- A claim is "supported" if the context states it directly or reasonably implies it.
- Citations that resolve to context entries (a theme and run date that appear in the \
context, or a source link the context carries) count as supported.
- A claim is "unsupported" if it introduces facts, model names, numbers, dates, events, \
or URLs that are NOT in the context — a fabricated URL is an unsupported claim.
- Do not penalise rewording, condensation, or synthesis across multiple context entries.  \
Only penalise claims the context does not back.
- The assessment/opinion section is judged only on its factual statements, not on whether \
you agree with the opinion.

Return a JSON object on a single line, exactly:
{{"score": <float 0.0-1.0>, "unsupported_claims": [<string>, ...]}}

Scoring guide:
- 1.0 = every claim is supported
- 0.8 = minor unsupported detail
- 0.5 = several unsupported claims
- 0.0 = heavily fabricated

QUESTION:
{question}

ANSWER:
{answer}

CONTEXT:
{context}
"""


def judge_sage_answer(
    llm: LLMClient,
    question: str,
    answer: str,
    context: str,
) -> Tuple[Optional[float], Optional[List[str]], Optional[str]]:
    """Fact-check one Sage answer against the context it was given.

    Returns ``(score, unsupported_claims, failure)``.  ``failure`` is ``None``
    on success, ``"infra_error"`` when the judge LLM call failed, or
    ``"parse_failure"`` when the response carried no usable score — the
    caller excludes failed judgments rather than scoring them as zeros, so a
    judge outage never masquerades as mass hallucination.
    """
    if not answer or not answer.strip():
        # Empty answers (engine failure notices are handled by the caller)
        # are excluded, not scored.
        return None, None, None
    prompt = SAGE_FAITHFULNESS_PROMPT.format(
        question=(question or "")[:EVAL_FAITHFULNESS_SUMMARY_CHARS],
        answer=answer[:EVAL_FAITHFULNESS_SUMMARY_CHARS],
        context=(context or "")[:EVAL_SAGE_CONTEXT_CHARS],
    )
    t0 = time.monotonic()
    try:
        resp = llm.generate(prompt, temperature=0.1, max_tokens=400)
        latency_ms = int((time.monotonic() - t0) * 1000)
    except LLMClientError as exc:
        logger.warning("Sage faithfulness judge LLM error: %s", exc)
        return None, None, "infra_error"
    parsed = _extract_json(resp)
    score = _coerce_score(parsed)
    if score is None:
        score = _extract_float_from_raw(resp)
    if score is None:
        logger.warning(
            "Sage faithfulness judge: no parseable score in response: %r",
            (resp or "")[:300],
        )
        return None, None, "parse_failure"
    claims: Optional[List[str]] = None
    if isinstance(parsed, dict) and isinstance(parsed.get("unsupported_claims"), list):
        claims = [str(c) for c in parsed["unsupported_claims"]]
    _record_event(
        judge="sage_faithfulness",
        run_id="",
        item_id="",
        latency_ms=latency_ms,
        parse_ok=True,
        score=score,
    )
    return score, claims, None


def record_sage_faithfulness(
    question: str,
    answer: str,
    context: str,
    conversation_id: Optional[str] = None,
    answer_model: Optional[str] = None,
    answer_mode: Optional[str] = None,
) -> Optional[threading.Thread]:
    """Judge a Sage reply in the background and persist the row.

    Chat-time, fire-and-forget (the ``core/ai_gateway/call_log.py`` pattern):
    the context string and the answer coexist only at the moment of reply, so
    each successful reply is judged right there on a daemon thread — the chat
    is never blocked or failed by its own evaluation.  Availability gates run
    synchronously (no thread is spawned when Supabase is down or the gateway
    has no providers), which also keeps offline runs and tests quiet.  Only
    successful judgments insert a row; judge failures are logged and skipped.

    Returns the worker ``Thread`` (already started) so tests can join it, or
    ``None`` when the row was skipped.  Never raises.
    """
    if not _gateway_has_providers():
        return None
    try:
        from core.supabase_client import get_supabase_manager

        manager = get_supabase_manager()
        if not manager or not manager.is_available():
            return None
    except Exception as e:  # noqa: BLE001 — evaluation must never break the chat
        logger.debug(f"Sage faithfulness judging skipped (no Supabase manager): {e}")
        return None

    def _worker() -> None:
        try:
            judge = GatewayJudgeLLM(label="sage_faithfulness")
            score, claims, failure = judge_sage_answer(judge, question, answer, context)
            if failure or score is None:
                # Judge outages / unparseable verdicts skip the row — never
                # persisted as zeros (see the migration's header comment).
                return
            row = {
                "conversation_id": conversation_id,
                "question": question,
                "answer_text": answer,
                "score": score,
                "unsupported_claims": claims,
                "judge_provider": "gateway",
                "judge_model": getattr(judge, "model_key", None) or "auto",
                "answer_model": answer_model,
            }
            if answer_mode:
                row["answer_mode"] = answer_mode
            manager.insert_sage_evaluation(row)
            # Phase 8.2: close the loop — the guard re-checks the rolling
            # baseline after every new judgment (fire-and-forget, never
            # breaks the chat; disabled by default).
            try:
                from core.sage_guard import check_and_act
                check_and_act(manager)
            except Exception as guard_exc:  # noqa: BLE001
                logger.debug(f"Sage grounding guard skipped: {guard_exc}")
        except Exception as e:  # noqa: BLE001 — never surface in the chat
            logger.warning(f"Sage faithfulness recording failed: {e}")

    try:
        thread = threading.Thread(
            target=_worker, name="sage-faithfulness-judge", daemon=True
        )
        thread.start()
        return thread
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Sage faithfulness thread failed to start: {e}")
        return None


# ---------------------------------------------------------------------------
# Judge 3: Uniqueness
# ---------------------------------------------------------------------------


OVERLAP_PROMPT = """You are measuring how much two AI-generated summaries overlap.

Given SUMMARY A and SUMMARY B, score the overlap from 0.0 to 1.0:
- 1.0 = nearly identical content (a reader couldn't tell them apart)
- 0.5 = same theme and share some facts, but distinct angles/details
- 0.0 = completely different topics or perspectives

Return a JSON object on a single line: {{"overlap": <float 0.0-1.0>}}

SUMMARY A:
{a}

SUMMARY B:
{b}
"""


def _summaries_to_text(summaries: Dict[str, Dict], theme: str) -> str:
    s = summaries.get(theme, {})
    return (
        f"[{theme}] {s.get('what_is_happening', '')}\n"
        f"{s.get('why_it_matters', '')}"
    ).strip() or "(empty)"


def _judge_overlap(
    llm: LLMClient,
    a: str,
    b: str,
    run_id: str = "",
    item_id: str = "",
    pair_cache: Optional[Dict[str, float]] = None,
) -> Optional[float]:
    """Return overlap for a single (a, b) pair, using a deterministic
    short-circuit when the heuristic is confident, and a per-evaluation
    cache so the same pair is only sent to the LLM once even if it
    appears in both the within-run and cross-run loops.

    Returns ``None`` when the LLM call fails or the response is
    unparseable — the caller excludes those pairs rather than treating
    an outage as "zero overlap" (which would inflate uniqueness).
    """
    cache_key = item_id or f"{hash((a, b)) & 0xFFFFFFFF:08x}"
    if pair_cache is not None and cache_key in pair_cache:
        cached = pair_cache[cache_key]
        _record_event(
            judge="uniqueness",
            run_id=run_id,
            item_id=item_id or cache_key,
            latency_ms=0,
            parse_ok=True,
            score=cached,
        )
        return cached

    heuristic = _heuristic_short_circuit(a, b)
    if heuristic is not None:
        if pair_cache is not None:
            pair_cache[cache_key] = heuristic
        _record_event(
            judge="uniqueness",
            run_id=run_id,
            item_id=item_id or cache_key,
            latency_ms=0,
            parse_ok=True,
            score=heuristic,
        )
        return heuristic

    try:
        t0 = time.monotonic()
        resp = llm.generate(
            OVERLAP_PROMPT.format(a=a[:EVAL_OVERLAP_TEXT_CHARS], b=b[:EVAL_OVERLAP_TEXT_CHARS]),
            temperature=0.1,
            max_tokens=250,
            event_sink=_event_sink_for_run(run_id),
        )
        latency_ms = int((time.monotonic() - t0) * 1000)
    except LLMClientError as exc:
        logger.warning("Uniqueness judge LLM error: %s", exc)
        _record_event(
            judge="uniqueness",
            run_id=run_id,
            item_id=item_id or cache_key,
            latency_ms=0,
            parse_ok=False,
            score=None,
        )
        return None
    parsed = _extract_json(resp)
    overlap = _coerce_score({"score": parsed.get("overlap") if parsed else None}) \
        if parsed else None
    if overlap is None:
        # Try common alias keys directly.
        overlap = _coerce_score(parsed)
    if overlap is None:
        overlap = _extract_float_from_raw(resp)
    if overlap is None:
        logger.warning(
            "Uniqueness judge: no parseable overlap in response: %r",
            (resp or "")[:200],
        )
        _record_event(
            judge="uniqueness",
            run_id=run_id,
            item_id=item_id or cache_key,
            latency_ms=latency_ms,
            parse_ok=False,
            score=None,
        )
        return None
    if pair_cache is not None:
        pair_cache[cache_key] = overlap
    _record_event(
        judge="uniqueness",
        run_id=run_id,
        item_id=item_id or cache_key,
        latency_ms=latency_ms,
        parse_ok=True,
        score=overlap,
    )
    return overlap


def uniqueness_judge(
    llm: LLMClient,
    summaries_by_run: Dict[str, Dict[str, Dict]],
    prior_summaries_by_run: Optional[Dict[str, Dict[str, Dict]]] = None,
    *,
    control: Optional[EvalControl] = None,
) -> Tuple[float, Dict]:
    """Score uniqueness across (a) within-run theme pairs and
    (b) cross-run same-theme pairs if `prior_summaries_by_run` is provided.

    Uses a local per-evaluation cache so concurrent evaluations don't
    interfere.  Pairs where the LLM judge failed are excluded (counted in
    ``raw["failed_pairs"]``) rather than scored as zero overlap, which
    would inflate uniqueness during an outage.  If no pair could be
    judged at all, the result is marked ``skipped``.

    With a ``control`` (pause/resume): the pair cache is seeded from the
    checkpoint — every uniqueness ``item_id`` IS a cache key, so cached
    pairs skip the LLM call on resume — and successful overlaps are
    recorded back into the checkpoint.
    """
    overlaps: List[float] = []
    failed_pairs = 0
    attempted = 0
    # On resume, previously judged pairs replay from the checkpoint.
    pair_cache: Dict[str, float] = control.seed_pair_cache() if control else {}

    def _collect(val: Optional[float], run_id: str = "", item_id: str = "") -> None:
        nonlocal failed_pairs, attempted
        attempted += 1
        if val is None:
            failed_pairs += 1
        else:
            overlaps.append(val)
            if control is not None and item_id:
                control.record("uniqueness", run_id, item_id, {"overlap": val})

    # (a) Within-run pairwise overlap
    for run_id, summaries in summaries_by_run.items():
        themes = list(summaries.keys())
        for i in range(len(themes)):
            for j in range(i + 1, len(themes)):
                if control is not None and control.pause_requested:
                    raise EvaluationPaused("uniqueness")
                a = _summaries_to_text(summaries, themes[i])
                b = _summaries_to_text(summaries, themes[j])
                item_id = f"within|{run_id}|{themes[i]}|{themes[j]}"
                _collect(_judge_overlap(llm, a, b, run_id=run_id, item_id=item_id, pair_cache=pair_cache),
                         run_id=run_id, item_id=item_id)

    # (b) Cross-run same-theme overlap
    if prior_summaries_by_run:
        for run_id, summaries in summaries_by_run.items():
            prior = prior_summaries_by_run.get(run_id)
            if not prior:
                continue
            for theme in summaries.keys():
                if theme not in prior:
                    continue
                if control is not None and control.pause_requested:
                    raise EvaluationPaused("uniqueness")
                a = _summaries_to_text(summaries, theme)
                b = _summaries_to_text(prior, theme)
                item_id = f"cross|{run_id}|{theme}"
                _collect(_judge_overlap(llm, a, b, run_id=run_id, item_id=item_id, pair_cache=pair_cache),
                         run_id=run_id, item_id=item_id)

    if attempted > 0 and not overlaps:
        return 1.0, {
            "skipped": True,
            "samples": 0,
            "attempted": attempted,
            "failed_pairs": failed_pairs,
        }
    mean_overlap = _safe_mean(overlaps)
    uniqueness = 1.0 - mean_overlap
    return uniqueness, {
        "samples": len(overlaps),
        "mean_overlap": mean_overlap,
        "attempted": attempted,
        "failed_pairs": failed_pairs,
    }


def parse_further_reading_titles(further_reading_text: str) -> List[str]:
    """Parse titles out of further reading section."""
    titles = []
    if not further_reading_text:
        return titles
    for line in further_reading_text.splitlines():
        line = line.strip().lstrip("-*").strip()
        if not line:
            continue
        parts = line.split("|")
        if parts:
            title = parts[0].strip().strip("[]* ")
            if title:
                titles.append(title)
    return titles


def grounding_judge(
    summaries_by_run: Dict[str, Dict[str, Dict]],
    articles_by_run: Dict[str, List[Dict]],
) -> Tuple[float, Dict]:
    """Deterministic score: what fraction of further_reading citations
    actually exist in the source articles for that run?
    """
    matched, total = 0, 0
    for run_id, summaries in summaries_by_run.items():
        all_articles = articles_by_run.get(run_id, [])
        article_titles = {a.get("title", "").lower().strip() for a in all_articles if a.get("title")}
        for theme, sections in summaries.items():
            fr_text = sections.get("further_reading", "")
            cited_titles = parse_further_reading_titles(fr_text)
            for title in cited_titles:
                total += 1
                t_lower = title.lower().strip()
                if any(t_lower in at or at in t_lower for at in article_titles):
                    matched += 1
    if total == 0:
        # No citations to verify — a vacuous 1.0 would masquerade as a
        # perfect score.  Mark skipped so the UI/recommendations ignore it.
        # (Legacy runs pre-dating supabase/migrations/07_further_reading.sql
        # have no persisted further_reading section.)
        return 1.0, {"matched": 0, "total": 0, "skipped": True,
                     "notes": "no further_reading citations found"}
    score = matched / total
    return round(score, 4), {"matched": matched, "total": total}


def structural_compliance_judge(
    summaries_by_run: Dict[str, Dict[str, Dict]],
) -> Tuple[float, Dict]:
    """Deterministic score: does the generated output adhere to requested structure?"""
    checks_passed, checks_total = 0, 0
    required_sections = [
        "what_is_happening",
        "engineering_tradeoffs",
        "product_impact",
        "what_to_watch",
        "further_reading",
    ]
    prose_sections = ["what_is_happening", "engineering_tradeoffs", "product_impact"]

    for run_id, summaries in summaries_by_run.items():
        for theme, sections in summaries.items():
            for sec in required_sections:
                if sec not in sections:
                    # Key absent (not merely empty) means the column was
                    # never loaded — legacy schema without the
                    # further_reading migration.  Skip rather than fail.
                    continue
                checks_total += 1
                val = sections.get(sec, "")
                if val and val.strip() and val.strip() not in EVAL_FAITHFULNESS_SKIP_STRINGS:
                    checks_passed += 1

            for sec in prose_sections:
                if sec not in sections:
                    continue
                checks_total += 1
                text = sections.get(sec, "")
                sentences = [s for s in re.split(r"[.!?]+", text) if s.strip()]
                if 3 <= len(sentences) <= 7:
                    checks_passed += 1

    score = checks_passed / checks_total if checks_total > 0 else 1.0
    return round(score, 4), {"passed": checks_passed, "total": checks_total}


_NARRATIVE_SECTION_KEYS = (
    "what_is_happening", "engineering_tradeoffs", "product_impact",
    "why_it_matters", "what_to_watch", "further_reading",
)


def coverage_judge(
    summaries_by_run: Dict[str, Dict[str, Dict]],
    articles_by_run: Dict[str, List[Dict]],
) -> Tuple[float, Dict]:
    """Deterministic recall metric: fraction of source articles mentioned
    in the summary.

    Tightened from "any single >4-char title token appears anywhere" —
    generic tokens like "model" show up in virtually every brief, which
    pinned the score near 100% and made it useless as a trigger for the
    "raise the token budget" remedy.  Now title tokens are filtered
    through the heuristic stopword list and an article counts as covered
    only when at least two distinctive tokens match (or all of them, for
    titles that yield fewer than two).
    """
    covered, total, unmeasurable = 0, 0, 0
    missed_articles = []
    for run_id, summaries in summaries_by_run.items():
        all_articles = articles_by_run.get(run_id, [])
        for theme, sections in summaries.items():
            theme_articles = [a for a in all_articles if a.get("theme_name") == theme]
            # Narrative prose only: metadata keys (the 4.1 skipped_articles
            # title payload, counts, generation logs) must never count as
            # brief text, or the backlog list inflates recall.
            full_summary_text = " ".join(
                str(sections[k]) for k in _NARRATIVE_SECTION_KEYS if k in sections
            ).lower()
            for art in theme_articles:
                title = art.get("title", "")
                tokens = [w.lower() for w in re.findall(r"[a-zA-Z0-9]+", title)]
                words = {w for w in tokens if len(w) > 4 and w not in _HEURISTIC_STOPWORDS}
                if not words:
                    # Terse titles ("GPT-5 arrives"): fall back to shorter
                    # tokens before declaring the article unmeasurable.
                    words = {w for w in tokens if len(w) > 3 and w not in _HEURISTIC_STOPWORDS}
                if not words:
                    unmeasurable += 1
                    continue
                total += 1
                matched = sum(1 for w in words if w in full_summary_text)
                required = min(2, len(words))
                if matched >= required:
                    covered += 1
                else:
                    missed_articles.append({
                        "title": title,
                        "theme": theme,
                        "run_id": run_id,
                        "source": art.get("source_name", art.get("source", "")),
                        "link": art.get("link", ""),
                        "matched_tokens": matched,
                        "required_tokens": required,
                    })

    score = covered / total if total > 0 else 1.0
    return round(score, 4), {
        "covered": covered,
        "total": total,
        "unmeasurable": unmeasurable,
        "missed_count": len(missed_articles),
        "missed_articles": missed_articles,
    }


def temporal_coherence_judge(
    summaries_by_run: Dict[str, Dict[str, Dict]],
    prior_summaries_by_run: Optional[Dict[str, Dict[str, Dict]]] = None,
) -> Tuple[float, Dict]:
    """Deterministic score: checks that summary changes between runs are meaningful."""
    if not prior_summaries_by_run:
        return 1.0, {"samples": 0, "notes": "No prior runs to compare"}

    coherent, total = 0, 0
    evolution_words = {"new", "evolved", "since", "previously", "building on", "update", "latest"}

    for run_id, summaries in summaries_by_run.items():
        prior = prior_summaries_by_run.get(run_id)
        if not prior:
            continue
        for theme, sections in summaries.items():
            if theme not in prior:
                continue
            total += 1
            cur_text = sections.get("what_is_happening", "")
            prev_text = prior[theme].get("what_is_happening", "")

            overlap = _heuristic_overlap(cur_text, prev_text)
            if overlap >= 0.95:
                continue

            cur_lower = cur_text.lower()
            has_evo_claim = any(w in cur_lower for w in evolution_words)
            if has_evo_claim and not prev_text.strip():
                continue

            coherent += 1

    score = coherent / total if total > 0 else 1.0
    return round(score, 4), {"coherent": coherent, "total": total}


# ---------------------------------------------------------------------------
# Recommendation engine
# ---------------------------------------------------------------------------


def generate_recommendations(report: EvaluationReport) -> List[str]:
    """Build human-readable recommendations based on the report."""
    threshold = report.threshold
    recs: List[str] = []
    raw = report.raw_metrics or {}

    cat_skipped = raw.get("categoriser", {}).get("skipped", False)
    faith_skipped = raw.get("faithfulness", {}).get("skipped", False)
    uniq_skipped = raw.get("uniqueness", {}).get("skipped", False)
    ground_skipped = raw.get("grounding", {}).get("skipped", False)
    struct_skipped = raw.get("structural_compliance", {}).get("skipped", False)
    cov_skipped = raw.get("coverage", {}).get("skipped", False)
    temp_skipped = raw.get("temporal_coherence", {}).get("skipped", False)

    if not cat_skipped and report.classifier_score < threshold:
        weakest = sorted(
            report.per_theme_classifier.items(), key=lambda kv: kv[1]
        )[:2]
        weakest_str = ", ".join(
            f"{name} ({score:.0%})" for name, score in weakest
        )
        recs.append(
            f"⚠️ Classifier score {report.classifier_score:.0%} < "
            f"{threshold:.0%}. Weakest themes: {weakest_str}. "
            f"Action: Click '⚡ Apply All Suggestions' below or use the '🎛️ In-App Theme Keyword Editor' expander to add terms directly in the app."
        )

    if not faith_skipped and report.faithfulness_score < threshold:
        recs.append(
            f"⚠️ Faithfulness score {report.faithfulness_score:.0%} < "
            f"{threshold:.0%}. "
            f"Action: Use the '⚙️ Faithfulness & Prompt Tuner' below to enable Strict Anti-Hallucination Mode or adjust summariser temperature directly in the app."
        )

    if not uniq_skipped and report.uniqueness_score < threshold:
        recs.append(
            f"⚠️ Uniqueness score {report.uniqueness_score:.0%} < "
            f"{threshold:.0%}. Action: Summaries overlap across themes. Use the Theme Keyword Editor to sharpen classifier boundaries or tune summariser settings."
        )

    if not ground_skipped and report.grounding_score < threshold:
        recs.append(
            f"⚠️ Grounding score {report.grounding_score:.0%} < "
            f"{threshold:.0%}. Action: further reading citations include "
            f"titles/URLs not present in input source articles."
        )

    if not struct_skipped and report.structural_compliance_score < threshold:
        recs.append(
            f"⚠️ Structural Compliance score {report.structural_compliance_score:.0%} < "
            f"{threshold:.0%}. Action: check summary formatting and section counts."
        )

    if not cov_skipped and report.coverage_score < threshold:
        cov_raw_dict = raw.get("coverage", {}) if isinstance(raw, dict) else {}
        missed_list = cov_raw_dict.get("missed_articles", [])
        if missed_list:
            sample_missed = ", ".join(f"'{m.get('title')}'" for m in missed_list[:2])
            suffix = f" — {len(missed_list)} article(s) missed (e.g. {sample_missed})"
        else:
            suffix = ""
        recs.append(
            f"⚠️ Coverage score {report.coverage_score:.0%} < "
            f"{threshold:.0%}. Action: source articles were missing from output summaries{suffix}. "
            f"Use the '⚙️ Faithfulness & Summariser Tuner' tab below to increase the Max Predict Token Budget slider (e.g. to 2000+ tokens)."
        )

    if not temp_skipped and report.temporal_coherence_score < threshold:
        recs.append(
            f"⚠️ Temporal Coherence score {report.temporal_coherence_score:.0%} < "
            f"{threshold:.0%}. Action: review week-over-week summary evolution."
        )

    if not recs:
        recs.append(
            f"✅ All quality scores above {threshold:.0%}. No action required."
        )
    return recs


# ---------------------------------------------------------------------------
# Keyword & watchlist suggestion engine
# ---------------------------------------------------------------------------


KEYWORD_SUGGESTION_PROMPT = """You are an AI taxonomy editor.  You are given:

1. The current keyword list for one theme.  Each keyword has a weight in
   1..3 (3 = strong specialist signal, 1 = generic).
2. A sample of recently-fetched articles that the existing keyword
   classifier placed in this theme.

Your task: suggest 3-10 NEW weighted keywords that are MISSING from the
existing list and would help future articles classify correctly into this
theme.  Multi-word phrases are allowed and encouraged (e.g. "prompt
injection", "secure MCP").

Rules:
- Each new keyword must be different (case-insensitive) from the existing
  ones — don't repeat terms the theme already has.
- Prefer specific, technical terms over generic ones.  Bare model names
  ("Claude", "GPT", "Llama") are weight 1 in this taxonomy; reserve
  weight 1 for broadly-firing terms and use weight 3 for strong signals.
- A weight-3 keyword must be near-unique to this theme; a weight-2
  keyword signals strong-but-not-exclusive; weight-1 is generic.
- For each keyword, give a one-sentence reason explaining what kind of
  article it would help catch.

Return ONLY a JSON object on a single line:
{{"missing": [{{"term": "...", "weight": <1|2|3>, "reason": "..."}}, ...]}}

Existing theme keywords:
{existing}

Sample articles already classified as this theme:
{articles}
"""


WATCHLIST_SUGGESTION_PROMPT = """You are an AI industry-watchlist editor.  You are given:

1. The current per-theme keyword sets used by the classifier.
2. The set of AI-news theme summaries produced by the summariser this week.

Your task: suggest 5-15 NEW high-signal terms that are MISSING from every
theme's keyword list (case-insensitive).  Each new term should be a noun
phrase that the user would want to see in a weekly AI news digest (e.g.
"open-weight release", "data center electricity", "agentic SDLC").  Don't
repeat terms any theme already has.

For each new term, propose a one-word category that fits the watchlist
vocabulary (one of: "Agent frameworks", "Agent memory", "Models",
"RAG & context", "Hardware", "Open source", "Benchmarks", "Papers",
"Regulation", "Supply chain security", "AI energy").  If none fits,
propose a new short category name.

Return ONLY a JSON object on a single line:
{{"missing": [{{"term": "...", "category": "...", "reason": "..."}}, ...]}}

Existing theme keywords:
{existing}

Recent theme summaries:
{summaries}
"""


def _format_articles_for_suggestion(articles: List[Dict], max_chars: int = 4000) -> str:
    """Compact title+summary block, truncated, for the keyword prompt."""
    parts: List[str] = []
    used = 0
    for i, art in enumerate(articles, 1):
        title = art.get("title", "").strip()
        summary = (art.get("summary") or "").strip()[:300]
        block = f"[{i}] {title}\n    {summary}"
        if used + len(block) > max_chars:
            break
        parts.append(block)
        used += len(block)
    return "\n".join(parts) if parts else "(no articles available)"


def _suggest_for_theme(
    llm: LLMClient,
    theme: str,
    articles: List[Dict],
) -> List[KeywordSuggestion]:
    """Ask the LLM for missing keywords for one theme."""
    from config.themes import THEMES
    existing = THEMES.get(theme, {}).get("keywords", {})
    existing_str = "\n".join(f"  - {k}: {w}" for k, w in sorted(existing.items()))
    article_block = _format_articles_for_suggestion(articles)

    prompt = KEYWORD_SUGGESTION_PROMPT.format(
        existing=existing_str,
        articles=article_block,
    )
    try:
        resp = llm.generate(
            prompt,
            temperature=0.3,
            max_tokens=600,
        )
    except Exception as exc:  # noqa: BLE001 — best-effort, never fail the report
        logger.warning("Keyword suggestion LLM error for theme %s: %s", theme, exc)
        return []

    parsed = _extract_json(resp)
    if not parsed or not isinstance(parsed, dict):
        return []
    raw_missing = parsed.get("missing") or []
    existing_lower = {k.lower() for k in existing.keys()}
    out: List[KeywordSuggestion] = []
    for item in raw_missing:
        if not isinstance(item, dict):
            continue
        term = (item.get("term") or "").strip()
        if not term:
            continue
        if term.lower() in existing_lower:
            continue
        weight = item.get("weight")
        try:
            weight = int(weight) if weight is not None else 2
            weight = max(1, min(3, weight))
        except (TypeError, ValueError):
            weight = 2
        reason = (item.get("reason") or "").strip()[:EVAL_KEYWORD_REASON_CHARS]
        out.append(KeywordSuggestion(term=term, weight=weight, reason=reason))
    return out


def _suggest_for_watchlist(
    llm: LLMClient,
    summaries: List[str],
) -> List[KeywordSuggestion]:
    """Ask the LLM for missing watchlist terms, deduped against the
    current theme keyword sets (base + overlay)."""
    from config.themes import THEMES, get_all_keywords
    existing_terms = get_all_keywords()
    if not existing_terms:
        existing_block = "(no theme keywords loaded)"
    else:
        existing_block = "\n".join(
            f"- {theme}: {', '.join(sorted(theme_data.get('keywords', {})))}"
            for theme, theme_data in THEMES.items()
        )
    summary_block = "\n\n".join(summaries[:30])[:6000] or "(no summaries)"

    prompt = WATCHLIST_SUGGESTION_PROMPT.format(
        existing=existing_block,
        summaries=summary_block,
    )
    try:
        resp = llm.generate(
            prompt,
            temperature=0.3,
            max_tokens=800,
        )
    except Exception as exc:  # noqa: BLE001 — best-effort, never fail the report
        logger.warning("Watchlist suggestion LLM error: %s", exc)
        return []

    parsed = _extract_json(resp)
    if not parsed or not isinstance(parsed, dict):
        return []
    raw_missing = parsed.get("missing") or []
    out: List[KeywordSuggestion] = []
    for item in raw_missing:
        if not isinstance(item, dict):
            continue
        term = (item.get("term") or "").strip()
        if not term or len(term) < 2:
            continue
        if term.lower() in existing_terms:
            continue
        category = (item.get("category") or "").strip()[:64]
        reason = (item.get("reason") or "").strip()[:300]
        # Embed the category into reason so the page has it without a
        # second field on the dataclass.
        full_reason = f"[{category}] {reason}".strip() if category else reason
        out.append(KeywordSuggestion(term=term, reason=full_reason))
    return out


def generate_keyword_suggestions(
    llm: LLMClient,
    report: "EvaluationReport",
    articles_by_run: Dict[str, List[Dict]],
    summaries_by_run: Dict[str, Dict[str, Dict]],
    *,
    include_all_themes: bool = False,
    theme_max_articles: int = EVAL_KEYWORD_MAX_ARTICLES,
    control: Optional[EvalControl] = None,
) -> KeywordSuggestionReport:
    """Ask the LLM which theme keywords and watchlist terms are missing.

    For each theme whose ``per_theme_classifier`` score is below the report
    threshold (or for all themes if ``include_all_themes``), pull a sample
    of articles and ask the LLM what new keywords would help classify
    similar future articles correctly.  Dedupes against the existing
    ``THEMES`` dict.

    For watchlist: collect all theme summaries from ``summaries_by_run``
    and ask the LLM what high-signal terms are missing from the theme
    keyword sets.  Dedupes against the merged ``THEMES`` keywords.

    The LLM is invoked once per weak theme plus once for the watchlist —
    so a 7-theme run with 3 weak themes produces 4 LLM calls.  Failure
    of any individual call degrades gracefully (that theme gets no
    suggestions, the rest still do).
    """
    if LLMClient.is_quota_exceeded():
        logger.warning("LLM quota exceeded. Skipping LLM keyword suggestions.")
        return KeywordSuggestionReport(theme_suggestions={}, watchlist_suggestions=[])

    from config.themes import THEMES, THEME_ORDER

    threshold = report.threshold
    weak_themes: List[str] = []
    if include_all_themes:
        weak_themes = list(THEME_ORDER)
    else:
        weak_themes = [
            theme for theme, score in report.per_theme_classifier.items()
            if score < threshold
        ]

    theme_suggestions: Dict[str, List[KeywordSuggestion]] = {}
    for theme in weak_themes:
        # Keyword suggestions are cheap (one LLM call per theme) and not
        # checkpointed — on resume the whole phase simply re-runs.
        if control is not None and control.pause_requested:
            raise EvaluationPaused("keywords")
        # Pool articles across all evaluated runs for this theme.
        pool: List[Dict] = []
        for articles in articles_by_run.values():
            for art in articles:
                if art.get("theme_name") == theme:
                    pool.append(art)
        if not pool:
            continue
        sample = pool[:theme_max_articles]
        sugs = _suggest_for_theme(llm, theme, sample)
        if sugs:
            theme_suggestions[theme] = sugs

    # Watchlist — collect summaries from all runs/themes, deduped lightly.
    summary_strings: List[str] = []
    seen_hashes: set = set()
    for summaries in summaries_by_run.values():
        for theme_name, sections in summaries.items():
            text = " ".join(sections.get(k, "") for k in (
                "what_is_happening", "engineering_tradeoffs", "product_impact",
                "what_to_watch",
            )).strip()
            if not text:
                continue
            h = hash(text[:500])
            if h in seen_hashes:
                continue
            seen_hashes.add(h)
            summary_strings.append(f"[{theme_name}] {text[:600]}")
    watch_suggestions = _suggest_for_watchlist(llm, summary_strings) if summary_strings else []

    return KeywordSuggestionReport(
        theme_suggestions=theme_suggestions,
        watchlist_suggestions=watch_suggestions,
    )


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def _execute_judges_and_build_report(
    runs: List[Dict],
    articles_by_run: Dict[str, List[Dict]],
    summaries_by_run: Dict[str, Dict[str, Dict]],
    prior_summaries_by_run: Dict[str, Dict[str, Dict]],
    threshold: float,
    lookback_days: int = 7,
    supabase=None,
    judge_selection: str = "all",
    judge_model: Optional[str] = None,
    control: Optional[EvalControl] = None,
) -> EvaluationReport:
    """Run selected judges (all 7, 3 LLM only, or 4 deterministic only), assemble
    EvaluationReport, and persist results.

    ``judge_model`` optionally pins every LLM judge call to one gateway
    model (registry key) so scores stay comparable across evaluations;
    ``None`` uses the gateway's default routing chain.

    ``control`` (Quality Evaluation pause/resume) threads checkpointing
    through the LLM judges and makes the final insert wait for the
    database instead of silently dropping the report.  ``None`` keeps
    today's behaviour exactly.
    """
    quota_exceeded_before = LLMClient.is_quota_exceeded()
    # LLM judges route through the Model Gateway (DeepSeek-first EVALUATE
    # policy), so one provider's quota or outage no longer disables them —
    # only a gateway with zero configured providers does.
    gateway_ready = (
        _gateway_has_providers() if judge_selection in ("all", "llm") else False
    )
    if judge_selection in ("all", "llm") and not gateway_ready:
        logger.warning(
            "Model Gateway has no providers configured (qwen_quota_exceeded=%s). "
            "Disabling LLM judges and enforcing deterministic judges.",
            quota_exceeded_before,
        )
        judge_selection = "deterministic"
        _record_event(
            judge="system",
            run_id="",
            item_id="",
            latency_ms=0,
            parse_ok=False,
            score=0.0,
        )

    llm_enabled = judge_selection in ("all", "llm")
    deterministic_enabled = judge_selection in ("all", "deterministic")

    results: Dict[str, Tuple] = {}
    # Bound up-front: keyword suggestions below need an LLM client, and in
    # deterministic-only mode there is none.  (Referencing an unbound local
    # here used to raise UnboundLocalError, which the suggestion
    # try/except swallowed and mis-reported.)
    llm: Optional[GatewayJudgeLLM] = None

    if llm_enabled:
        llm = GatewayJudgeLLM(model_key=judge_model)
        paused = False
        with ThreadPoolExecutor(max_workers=3) as executor:
            futures = {
                executor.submit(
                    categoriser_judge, llm, articles_by_run, control=control
                ): "categoriser",
                executor.submit(
                    faithfulness_judge, llm, summaries_by_run, articles_by_run, control=control
                ): "faithfulness",
                executor.submit(
                    uniqueness_judge, llm, summaries_by_run, prior_summaries_by_run,
                    control=control,
                ): "uniqueness",
            }
            for fut in as_completed(futures):
                name = futures[fut]
                try:
                    results[name] = fut.result()
                except EvaluationPaused:
                    # Pause requested mid-judge: remember it, don't
                    # fabricate fallback scores.  The executor's context
                    # exit waits for the other judges, which each notice
                    # the pause at their next item boundary.
                    paused = True
                except Exception as exc:
                    logger.error("Judge %s failed: %s", name, exc)
                    if LLMClient.is_quota_exceeded() or "429" in str(exc) or "quota" in str(exc).lower():
                        LLMClient.mark_quota_exceeded(str(exc))
                        deterministic_enabled = True
                        if name == "categoriser":
                            results[name] = (1.0, {}, {"skipped": True, "quota_exceeded": True})
                        else:
                            results[name] = (1.0, {"skipped": True, "quota_exceeded": True})
                    else:
                        if name == "categoriser":
                            results[name] = (0.0, {}, {})
                        else:
                            results[name] = (0.0, {})
        if paused:
            raise EvaluationPaused("judges")
    else:
        skip_raw = {
            "skipped": True,
            "quota_exceeded": quota_exceeded_before,
            "no_gateway_providers": not gateway_ready,
        }
        results["categoriser"] = (1.0, {}, dict(skip_raw))
        results["faithfulness"] = (1.0, dict(skip_raw))
        results["uniqueness"] = (1.0, dict(skip_raw))

    classifier_score, per_theme_classifier, cat_raw = results.get("categoriser", (0.0, {}, {}))
    faithfulness_score, faith_raw = results.get("faithfulness", (0.0, {}))
    uniqueness_score, uniq_raw = results.get("uniqueness", (0.0, {}))

    if deterministic_enabled:
        grounding_score, ground_raw = grounding_judge(summaries_by_run, articles_by_run)
        structural_compliance_score, struct_raw = structural_compliance_judge(summaries_by_run)
        coverage_score, cov_raw = coverage_judge(summaries_by_run, articles_by_run)
        temporal_coherence_score, temp_raw = temporal_coherence_judge(summaries_by_run, prior_summaries_by_run)
    else:
        grounding_score, ground_raw = 1.0, {"skipped": True}
        structural_compliance_score, struct_raw = 1.0, {"skipped": True}
        coverage_score, cov_raw = 1.0, {"skipped": True}
        temporal_coherence_score, temp_raw = 1.0, {"skipped": True}

    per_run_scores: List[Dict] = []
    for run in runs:
        run_id = run["id"]
        per_run_scores.append({
            "run_id": run_id,
            "run_timestamp": run.get("run_timestamp", ""),
            "run_date": run.get("run_date", ""),
            "classifier_correct": cat_raw.get("per_run", {})
                                          .get(run_id, {})
                                          .get("correct", 0),
            "classifier_sampled": cat_raw.get("per_run", {})
                                            .get(run_id, {})
                                            .get("sampled", 0),
        })

    from core.classifier import get_latest_gate_stats

    raw_metrics = {
        "categoriser": cat_raw,
        "faithfulness": faith_raw,
        "uniqueness": uniq_raw,
        "grounding": ground_raw,
        "structural_compliance": struct_raw,
        "coverage": cov_raw,
        "temporal_coherence": temp_raw,
        "classifier_gates": get_latest_gate_stats(),
        "lookback_days": lookback_days,
        "judge_selection": judge_selection,
        "judge_model": judge_model or "auto",
    }

    report = EvaluationReport(
        run_ids=[r["id"] for r in runs],
        run_timestamps=[r.get("run_timestamp", "") for r in runs],
        threshold=threshold,
        classifier_score=round(classifier_score, 4),
        faithfulness_score=round(faithfulness_score, 4),
        uniqueness_score=round(uniqueness_score, 4),
        grounding_score=round(grounding_score, 4),
        structural_compliance_score=round(structural_compliance_score, 4),
        coverage_score=round(coverage_score, 4),
        temporal_coherence_score=round(temporal_coherence_score, 4),
        per_theme_classifier={k: round(v, 4) for k, v in per_theme_classifier.items()},
        per_run_scores=per_run_scores,
        recommendations=[],
        raw_metrics=raw_metrics,
        generated_at=datetime.now(timezone.utc),
    )
    report.recommendations = generate_recommendations(report)

    if llm is not None:
        if control is not None:
            control.set_phase("keywords")
            if control.pause_requested:
                raise EvaluationPaused("keywords")
        try:
            kw_report = generate_keyword_suggestions(
                llm,
                report,
                articles_by_run,
                summaries_by_run,
                control=control,
            )
            report.keyword_suggestions = kw_report.to_dict()
            logger.info(
                "Keyword suggestions: %d themes, %d watchlist terms",
                len(kw_report.theme_suggestions),
                len(kw_report.watchlist_suggestions),
            )
        except EvaluationPaused:
            raise
        except Exception as exc:
            logger.warning("generate_keyword_suggestions failed: %s", exc)
            report.keyword_suggestions = {"theme_suggestions": {}, "watchlist_suggestions": []}
    else:
        # Deterministic-only mode: suggestions are an LLM feature, skip
        # cleanly instead of crashing on an unbound client.
        report.keyword_suggestions = {"theme_suggestions": {}, "watchlist_suggestions": []}

    # Auto-remediation (opt-in via the Quality Evaluation page): roll back
    # failed keyword experiments, then apply bounded fixes for
    # sub-threshold metrics.  Recorded in raw_metrics BEFORE persistence so
    # every action is auditable in the Supabase quality_evaluations row.
    if control is not None and control.pause_requested:
        raise EvaluationPaused("pre-persist")
    try:
        from core.auto_remediation import run_auto_remediation
        remediation = run_auto_remediation(report)
        if remediation:
            report.raw_metrics["auto_remediation"] = remediation
    except Exception as exc:  # noqa: BLE001 — never break the evaluation
        logger.warning("auto-remediation hook failed: %s", exc)

    # Persist
    payload = {
        "lookback_days": lookback_days,
        "runs_evaluated": report.run_ids,
        "threshold": report.threshold,
        "classifier_score": report.classifier_score,
        "faithfulness_score": report.faithfulness_score,
        "uniqueness_score": report.uniqueness_score,
        "grounding_score": report.grounding_score,
        "structural_compliance_score": report.structural_compliance_score,
        "coverage_score": report.coverage_score,
        "temporal_coherence_score": report.temporal_coherence_score,
        "per_theme_classifier": report.per_theme_classifier,
        "recommendations": report.recommendations,
        "raw_metrics": report.raw_metrics,
    }
    keyword_rows = _keyword_rows_from_report(report)
    try:
        # Dedupe before insert (and before the checkpoint): drop terms that
        # are already theme keywords or already pending/applied in the
        # keyword_suggestions table.
        from core.quality_schema import filter_keyword_rows_for_insert
        keyword_rows = filter_keyword_rows_for_insert(supabase, keyword_rows)
    except Exception as exc:
        logger.warning("keyword_suggestions insert dedupe failed: %s", exc)
    if control is not None:
        # Checkpoint the finished report BEFORE attempting the insert —
        # from here on, a database outage is recoverable instead of fatal.
        control.set_final(payload, report.to_dict(), keyword_rows)
    _on_db_error = control.set_db_error if control is not None else None
    inserted = insert_quality_evaluation(supabase, payload, on_error=_on_db_error)
    while inserted is None and control is not None:
        if control.pause_requested:
            control.set_status("paused")
            raise EvaluationPaused("persist")
        control.set_status("awaiting_db")
        logger.warning(
            "Supabase insert failed; retrying in %.0fs (report is safe in "
            "the evaluation checkpoint).",
            eval_controller.DB_RETRY_SECONDS,
        )
        time.sleep(eval_controller.DB_RETRY_SECONDS)
        inserted = insert_quality_evaluation(supabase, payload, on_error=_on_db_error)
    if inserted:
        report.db_row_id = inserted.get("id")
        logger.info("Persisted quality_evaluations row %s", report.db_row_id)
        try:
            from core.quality_schema import insert_keyword_suggestions
            if keyword_rows:
                insert_keyword_suggestions(
                    supabase, keyword_rows, evaluation_id=report.db_row_id,
                )
        except Exception as exc:
            logger.warning("Failed to persist keyword_suggestions: %s", exc)
        if control is not None:
            control.set_db_error(None)
            control.mark_completed(report.db_row_id)
    elif control is None:
        logger.info("Supabase unavailable; evaluation report not persisted.")

    return report


def _keyword_rows_from_report(report: EvaluationReport) -> List[Dict]:
    """Build keyword_suggestions rows (theme keywords + watchlist terms)
    from a report's ``keyword_suggestions`` dict.  Pure extraction —
    shared by the normal persist path and the resumed-persist path."""
    rows: List[Dict] = []
    if not report.keyword_suggestions:
        return rows
    for theme, items in report.keyword_suggestions.get("theme_suggestions", {}).items():
        for it in items:
            rows.append({
                "kind": "theme_keyword",
                "theme_name": theme,
                "term": it.get("term", ""),
                "suggested_weight": it.get("weight"),
                "reason": it.get("reason"),
            })
    for it in report.keyword_suggestions.get("watchlist_suggestions", []):
        rows.append({
            "kind": "watchlist_term",
            "theme_name": None,
            "term": it.get("term", ""),
            "suggested_weight": None,
            "reason": it.get("reason"),
        })
    return rows


def persist_final_payload(supabase, control: EvalControl) -> Tuple[Dict, Optional[str]]:
    """Resume path for an evaluation whose report is already built and
    checkpointed but not yet inserted (status ``awaiting_db``/``paused``
    with ``phase == "persist"``).

    Runs the same insert-retry loop as the normal persist phase, inserts
    the keyword rows, marks the checkpoint completed, and returns
    ``(final_report_dict, db_row_id)``.
    """
    payload = control.state.get("final_payload") or {}
    report_dict = control.state.get("final_report") or {}
    keyword_rows = control.state.get("keyword_rows") or []
    try:
        # Re-filter checkpointed rows: a term may have become pending or
        # applied elsewhere while this evaluation was paused.
        from core.quality_schema import filter_keyword_rows_for_insert
        keyword_rows = filter_keyword_rows_for_insert(supabase, keyword_rows)
    except Exception as exc:
        logger.warning("keyword_suggestions insert dedupe failed: %s", exc)
    inserted = insert_quality_evaluation(supabase, payload, on_error=control.set_db_error)
    while inserted is None:
        if control.pause_requested:
            control.set_status("paused")
            raise EvaluationPaused("persist")
        control.set_status("awaiting_db")
        logger.warning(
            "Supabase insert failed; retrying in %.0fs (report is safe in "
            "the evaluation checkpoint).",
            eval_controller.DB_RETRY_SECONDS,
        )
        time.sleep(eval_controller.DB_RETRY_SECONDS)
        inserted = insert_quality_evaluation(supabase, payload, on_error=control.set_db_error)
    db_row_id = inserted.get("id")
    logger.info("Persisted quality_evaluations row %s (resumed persist)", db_row_id)
    try:
        from core.quality_schema import insert_keyword_suggestions
        if keyword_rows:
            insert_keyword_suggestions(supabase, keyword_rows, evaluation_id=db_row_id)
    except Exception as exc:
        logger.warning("Failed to persist keyword_suggestions: %s", exc)
    control.set_db_error(None)
    control.mark_completed(db_row_id)
    return report_dict, db_row_id


def run_weekly_evaluation(
    supabase=None,
    lookback_days: int = 7,
    threshold: float = QUALITY_THRESHOLD,
    judge_selection: str = "all",
    judge_model: Optional[str] = None,
    control: Optional[EvalControl] = None,
) -> EvaluationReport:
    """Run the evaluation for recent runs. Returns an EvaluationReport and persists it to Supabase (if available).

    With a ``control``, the run set is pinned into the checkpoint before
    any judging starts, so a paused/resumed evaluation always continues
    on exactly the runs it began with (a later resume uses
    ``run_evaluation_for_runs`` with the pinned IDs).
    """
    if supabase is None:
        from core.supabase_client import get_supabase_manager
        supabase = get_supabase_manager()

    runs = _load_recent_runs(supabase, lookback_days)
    if control is not None:
        control.set_run_ids([r["id"] for r in runs])

    articles_by_run: Dict[str, List[Dict]] = {}
    summaries_by_run: Dict[str, Dict[str, Dict]] = {}
    for run in runs:
        run_id = run["id"]
        articles_by_run[run_id] = _load_articles_for_run(supabase, run_id)
        summaries_by_run[run_id] = _load_summaries_for_run(supabase, run_id)

    runs_sorted = sorted(runs, key=lambda r: r.get("run_timestamp", ""))
    prior_summaries_by_run: Dict[str, Dict[str, Dict]] = {}
    for i in range(1, len(runs_sorted)):
        cur_id = runs_sorted[i]["id"]
        prev_id = runs_sorted[i - 1]["id"]
        if prev_id in summaries_by_run:
            prior_summaries_by_run[cur_id] = summaries_by_run[prev_id]

    return _execute_judges_and_build_report(
        runs=runs,
        articles_by_run=articles_by_run,
        summaries_by_run=summaries_by_run,
        prior_summaries_by_run=prior_summaries_by_run,
        threshold=threshold,
        lookback_days=lookback_days,
        supabase=supabase,
        judge_selection=judge_selection,
        judge_model=judge_model,
        control=control,
    )


def run_evaluation_for_runs(
    run_ids: List[str],
    supabase=None,
    threshold: float = QUALITY_THRESHOLD,
    lookback_days: int = 0,
    judge_selection: str = "all",
    judge_model: Optional[str] = None,
    control: Optional[EvalControl] = None,
) -> EvaluationReport:
    """Run evaluation for a specific set of run_ids (used by tests / page
    pre-selection, and by resumed evaluations with a pinned run set).

    ``lookback_days`` is recorded on the persisted row (a resumed run
    passes the original window so the record reflects what the user
    asked for, not the resume mechanism)."""
    if not run_ids:
        return run_weekly_evaluation(supabase=supabase, threshold=threshold, judge_selection=judge_selection, judge_model=judge_model, control=control)

    if supabase is None:
        from core.supabase_client import get_supabase_manager
        supabase = get_supabase_manager()

    runs_resp = supabase.client.table("trend_runs") \
        .select("id, run_timestamp, run_date, total_articles") \
        .in_("id", run_ids) \
        .execute()
    runs = runs_resp.data or []
    if not runs:
        raise EvaluationError("None of the requested run_ids were found.")

    articles_by_run = {r["id"]: _load_articles_for_run(supabase, r["id"]) for r in runs}
    summaries_by_run = {r["id"]: _load_summaries_for_run(supabase, r["id"]) for r in runs}

    runs_sorted = sorted(runs, key=lambda r: r.get("run_timestamp", ""))
    prior_summaries_by_run: Dict[str, Dict[str, Dict]] = {}
    for i in range(1, len(runs_sorted)):
        cur_id = runs_sorted[i]["id"]
        prev_id = runs_sorted[i - 1]["id"]
        if prev_id in summaries_by_run:
            prior_summaries_by_run[cur_id] = summaries_by_run[prev_id]

    return _execute_judges_and_build_report(
        runs=runs,
        articles_by_run=articles_by_run,
        summaries_by_run=summaries_by_run,
        prior_summaries_by_run=prior_summaries_by_run,
        threshold=threshold,
        lookback_days=lookback_days,
        supabase=supabase,
        judge_selection=judge_selection,
        judge_model=judge_model,
        control=control,
    )


def load_evaluation_history(supabase=None, limit: int = 12) -> pd.DataFrame:
    """Return a DataFrame of recent quality_evaluations rows, newest first."""
    if supabase is None:
        from core.supabase_client import get_supabase_manager
        supabase = get_supabase_manager()
    from core.quality_schema import fetch_quality_evaluations
    rows = fetch_quality_evaluations(supabase, limit=limit)
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    if "generated_at" in df.columns:
        df["generated_at"] = pd.to_datetime(df["generated_at"])
        df = df.sort_values("generated_at")
    return df
