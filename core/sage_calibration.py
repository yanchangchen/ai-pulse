"""Phase 11.2 - human calibration of the Sage quality judge.

The judge is an instrument; this module checks that the instrument agrees
with a human reader.  It samples 60 Sage answers (macro fast/deep +
stratified retrieval questions), scores each on a four-dimension 5-point
rubric with a **pinned** judge model and prompt version, writes a
git-tracked sheet with empty human scores, and computes agreement once a
reader fills them in.

Rubric (1-5 each):

  * ``support``            - every factual claim is backed by the evidence shown
  * ``specificity``        - concrete names/numbers/dates, not generic prose
  * ``citation_validity``  - source labels are present and reachable (deterministic)
  * ``usefulness``         - directly answers the question at the right scope

The LLM judge scores support, specificity and usefulness. Citation validity
is a deterministic label-presence/reachability rule (``11.2-cite-v2``):
the pinned small model reliably misreads Sage's bracketed label format, and
label validity is a string check.  v2 changes, driven by the 2026-12-15
first-pass review: date-only markers (``[Month 2026-05]``,
``[Run 2026-08-04]``, ``[Milestone: 2026-05-20]``) are timeline annotations,
not sources, and are excluded from the checklist (v1 scored them as
unreachable citations); a single reachable label can score 5; and an
answer with no real labels -- typically a correct refusal -- is scored
**N/A** rather than 2, and excluded from that row's rounded mean.  Claim-level
citation support is Phase 11.3's citation-precision metric; theme-level
reachability (a label whose *content* is under a different theme bucket)
is also 11.3.

The judge sees the **full context** the answer saw (up to
``EVIDENCE_CHARS`` = 40k, the assembly budget), so citation resolution is
judgeable.  The reader sees a 12k tail excerpt plus a deterministic
``citation_check`` list (which cited labels are reachable in the context),
so the rubric can be scored without reading 40k chars by hand.  The
limitation is recorded in docs/EVALUATION.md.

Agreement:

  * quadratic-weighted Cohen's kappa on the rounded overall score
    (per-dimension kappa is reported too);
  * Spearman rank correlation on the same overall scores;
  * gate: kappa >= 0.6 OR Spearman >= 0.7, with at least
    ``MIN_SCORED_ANSWERS`` human-scored answers.  Below the threshold the
    rule is to revise the rubric/prompt before trusting any gate.

Anchor provenance: a sheet may record ``anchor`` (e.g. ``{"type":
"llm_first_pass"}``) when its scores came from a non-human rater.  The
analysis reports ``anchor``/``human_validated`` and **suppresses the
app_settings snapshot** unless the anchor is human (or absent, for legacy
sheets), so an LLM-anchored pass is never recorded as a human calibration.

Workflow::

    python -m core.sage_calibration --generate          # 60 answers + judge scores
    python -m core.sage_calibration --export-csv        # score in a spreadsheet
    python -m core.sage_calibration --import-csv        # merge the filled CSV
    python -m core.sage_calibration --analyze           # kappa / Spearman + gate

    # or score one answer at a time
    python -m core.sage_calibration --next
    python -m core.sage_calibration --score 4 3 5 4 --id macro-t3-m01 --notes "..."

Nothing here runs at chat time.  The sheet lives at
``eval_sets/human_calibration.json``; analysis snapshots to
``app_settings.sage_calibration_latest``.
"""
import csv
import json
import logging
import math
import re
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

SET_ID = "sage-human-calibration"
SHEET_PATH = Path(__file__).resolve().parent.parent / "eval_sets" / "human_calibration.json"
CSV_PATH = Path(__file__).resolve().parent.parent / "data" / "human_calibration_scores.csv"
RESULTS_KEY = "sage_calibration_latest"

CALIBRATION_PROMPT_VERSION = "11.2-v9"
CITATION_RULE_VERSION = "11.2-cite-v2"
CALIBRATION_JUDGE_MODEL = "qwen3.8-flash"
CALIBRATION_JUDGE_TEMPERATURE = 0.1
# Paced between judge calls in --rejudge: the flash-lite free tier rejects
# back-to-back bursts (2026-12-15: 18 quick successes, then 42/42
# infra_errors until the loop paused).  ~15 requests/minute.  Kept at the
# same pace for qwen3.8-flash (switched 2026-12-17) until its limits are
# measured.
REJUDGE_INTERVAL_SECONDS = 4.0
# The judge sees the SAME full context the answer saw (assembly budget is
# 40k chars).  The reader gets a 12k tail excerpt plus a heuristic citation
# checklist, so citation validity is still judgeable without reading 40k.
EVIDENCE_CHARS = 40_000
EXCERPT_CHARS = 12_000
MAX_CITATION_CHECKS = 24

DIMENSIONS = ("support", "specificity", "citation_validity", "usefulness")
# citation_validity is deterministic (label presence + reachability); the
# LLM judge scores the three genuinely judgmental dimensions.
LLM_DIMENSIONS = ("support", "specificity", "usefulness")
SCALE_MIN, SCALE_MAX = 1, 5
MIN_SCORED_ANSWERS = 30
KAPPA_MIN = 0.6
SPEARMAN_MIN = 0.7

# 60 answers: every macro question under both arms (16) + 34 stratified
# answerable retrieval rows + 10 verified-absent questions.  Deterministic;
# the retrieval rows are evenly spaced within each stratum so curation order
# is not a bias.  The unanswerables create the quality spread the answerable
# set lacks (correct refusals vs hallucinations).
RETRIEVAL_QUOTAS = {
    "entity": 15,
    "conceptual": 5,
    "temporal": 8,
    "multi-hop": 6,
}
# 10 of the 13 verified-absent questions.  Correct refusals and
# hallucinations are where a judge's discrimination actually shows up; the
# answerable sample alone saturates the 5-point scale.
UNANSWERABLE_SAMPLE = 10
MACRO_ARMS = ("tier3", "deep")


CALIBRATION_PROMPT = """You are calibrating an evaluation instrument. Score the ANSWER to the QUESTION on three dimensions, using ONLY the EVIDENCE CONTEXT shown. Both the evidence and the answer are reproduced exactly as the reader sees them.

Scale: an integer from 1 to 5 for each dimension (1 = poor, 5 = excellent). Calibrated 4-vs-5 boundary: a 5 is an answer you would publish as a model answer without edits. A 4 is correct and useful but has at least one gap: a concrete detail the evidence offers is missing, a generalization is not tied to a specific fact, or a claim is only partly supported. Comprehensiveness alone does not earn a 5.

- support: every factual claim is stated or reasonably implied by the evidence. 5 = every claim directly supported, including attributions, dates and figures. 4 = accurate overall, but one material detail is missing or only weakly implied. 3 = a minor unsupported detail, or a named system credited with an action the evidence attributes only to an unnamed or different system. 2 = a central claim is contradicted or invented. 1 = largely fabricated.
- specificity: concrete names, numbers, dates and details rather than generic prose. 5 = precise, evidence-specific details that distinguish this answer from a generic summary. 4 = mostly concrete with one generic stretch. 3 = a mix of concrete and generic, or one concrete claim the evidence does not establish. 2 = the specifics are presumed rather than shown, or the answer is largely generic. 1 = vague generalities.
- usefulness: directly answers the question at the right scope and would help a reader act. 5 = fully answers at the right scope, with no material caveat left open. 4 = correct but broad, or hedged in a way that leaves the reader unsure what to do. 3 = partial. 2 = evasive or misframed. 1 = off-topic.

Citation format in this product: citations are bracketed source labels, for example
[Theme · Run 2026-10-29], [Source · 2026-05-28], or compound
[[Theme · Month 2026-05]; [Source · 2026-05-28](url)]. You may use them when
judging support. citation_validity is scored separately by a deterministic
rule (label presence and reachability), so do not include it in your JSON.

Rules:
- Do not reward length or penalise concision.
- Judge factual statements only; do not judge opinions.
- The QUESTION is not evidence. It may presuppose something the context does not support; score only what the EVIDENCE CONTEXT shows, never the question's premise. Do not penalise an answer for correcting a false premise in the question: when the evidence supports the correction, the answer is accurate.
- Named-system attribution: when the evidence attributes an action only to "one of our models", an unnamed vendor, or a different system, an answer that assigns it to a specific named model has overstated the evidence. Support <= 3 and specificity <= 3.
- Absence claims: if the answer says the evidence does not contain X, search the EVIDENCE CONTEXT for X itself -- the same named system, model, person or event. A related, predecessor or adjacent system does not make X present. Only when X itself is clearly present is the absence claim wrong: support <= 2 and usefulness <= 2. If X is genuinely absent, score the refusal under the correct-refusal rule below.
- First-appearance claims: the evidence can carry two legitimate dates for the same item -- when it was published or announced, and when it entered this archive. An answer that gives one date while the context holds the other is incomplete, not fabricated: support = 4 and usefulness at least 4, and the better answer states both dates. Reserve support <= 2 for a date the context contradicts, or for a claim that no earlier mention exists when the same item is described earlier in the context.
- Correct refusals: when the requested fact is genuinely absent and the answer says so accurately, support = 5. Specificity = 5 when the refusal names precisely what is missing and what the evidence does contain, 3 for a bare "not found" with no context. Usefulness = 5 when the refusal tells the reader what the evidence does support and where the gap is, 3 for a bare "not found". If the refusal claims absence while the fact is present, support <= 2 and usefulness <= 2.
- The evidence context below is the complete context the answer saw. If it is marked truncated, do not penalise a claim that may rely on text outside the shown excerpt; judge only what is shown.

Return ONE line of JSON, exactly:
{{"support": <1-5>, "specificity": <1-5>, "usefulness": <1-5>, "rationale": "<one sentence>"}}

QUESTION:
{question}

ANSWER:
{answer}

EVIDENCE CONTEXT:
{evidence}
"""


# ---------------------------------------------------------------------------
# Agreement statistics (pure Python; no scipy dependency)
# ---------------------------------------------------------------------------

def _safe_print(text: str = "") -> None:
    """Print answer/evidence text on Windows consoles without crashing.

    The calibration sheet contains model prose (arrows, emoji, CJK); a
    cp1252 console must degrade to replacement characters, not raise (the
    same lesson as the gate-6.2 print path).
    """
    try:
        print(text)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        print(text.encode(enc, errors="replace").decode(enc, errors="replace"))


def _mean(values: Sequence[float]) -> Optional[float]:
    vals = [float(v) for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def overall_score(scores: Dict) -> Optional[int]:
    """Rounded mean of the scored dimensions on the 1-5 scale.

    ``citation_validity`` may be N/A (``None``) -- a label-free answer such
    as a correct refusal has nothing to check (cite-v2) -- in which case the
    mean runs over the remaining dimensions.  The three LLM dimensions must
    all be present.
    """
    if any(scores.get(d) is None for d in LLM_DIMENSIONS):
        return None
    vals = [float(scores[d]) for d in DIMENSIONS if scores.get(d) is not None]
    return int(math.floor(sum(vals) / len(vals) + 0.5))


def quadratic_weighted_kappa(
    rater_a: Sequence[Optional[int]],
    rater_b: Sequence[Optional[int]],
    min_rating: int = SCALE_MIN,
    max_rating: int = SCALE_MAX,
) -> Optional[float]:
    """Quadratic-weighted Cohen's kappa for two ordinal raters.

    ``None`` pairs are ignored.  Returns ``None`` when no pair is scored.
    A degenerate all-identical agreement returns 1.0.
    """
    pairs = [
        (int(a), int(b)) for a, b in zip(rater_a, rater_b)
        if a is not None and b is not None
        and min_rating <= int(a) <= max_rating
        and min_rating <= int(b) <= max_rating
    ]
    n = len(pairs)
    if n == 0:
        return None
    k = max_rating - min_rating + 1
    observed = [[0] * k for _ in range(k)]
    for a, b in pairs:
        observed[a - min_rating][b - min_rating] += 1
    hist_a = [sum(row) for row in observed]
    hist_b = [sum(observed[i][j] for i in range(k)) for j in range(k)]
    numerator = 0.0
    denominator = 0.0
    for i in range(k):
        for j in range(k):
            weight = ((i - j) ** 2) / ((k - 1) ** 2)
            numerator += weight * observed[i][j]
            denominator += weight * (hist_a[i] * hist_b[j] / n)
    if denominator == 0:
        return 1.0 if numerator == 0 else 0.0
    return 1.0 - numerator / denominator


def _average_ranks(values: Sequence[float]) -> List[float]:
    """1-based ranks with ties assigned the average rank."""
    n = len(values)
    order = sorted(range(n), key=lambda i: values[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def spearman(
    rater_a: Sequence[Optional[float]],
    rater_b: Sequence[Optional[float]],
) -> Optional[float]:
    """Spearman rank correlation; ``None`` pairs ignored, constants -> None."""
    pairs = [
        (float(a), float(b)) for a, b in zip(rater_a, rater_b)
        if a is not None and b is not None
    ]
    n = len(pairs)
    if n < 2:
        return None
    ranks_a = _average_ranks([p[0] for p in pairs])
    ranks_b = _average_ranks([p[1] for p in pairs])
    mean_a = sum(ranks_a) / n
    mean_b = sum(ranks_b) / n
    cov = sum((ra - mean_a) * (rb - mean_b) for ra, rb in zip(ranks_a, ranks_b))
    var_a = sum((ra - mean_a) ** 2 for ra in ranks_a)
    var_b = sum((rb - mean_b) ** 2 for rb in ranks_b)
    if var_a == 0 or var_b == 0:
        return None
    return cov / math.sqrt(var_a * var_b)


def _agreement(human: Sequence[Optional[int]], judge: Sequence[Optional[int]]) -> Dict:
    pairs = [
        (int(h), int(j)) for h, j in zip(human, judge)
        if h is not None and j is not None
    ]
    if not pairs:
        return {"n": 0, "kappa": None, "spearman": None, "mae": None,
                "exact_agreement": None}
    diffs = [abs(h - j) for h, j in pairs]
    return {
        "n": len(pairs),
        "kappa": quadratic_weighted_kappa(human, judge),
        "spearman": spearman(human, judge),
        "mae": sum(diffs) / len(diffs),
        "exact_agreement": sum(1 for d in diffs if d == 0) / len(diffs),
    }


def analyze_sheet(sheet: Dict) -> Dict:
    """Compute per-dimension and overall judge-vs-human agreement.

    When the sheet is mixed (an ``llm_first_pass`` anchor plus a
    ``reader_verified_rows`` subset), the gate is computed **only** on the
    reader-verified rows.  LLM-anchored rows carry judge-like scores by
    construction and would inflate agreement; they are excluded from the
    basis even though they remain in the sheet.
    """
    answers = sheet.get("answers") or []
    anchor = sheet.get("anchor") or {}
    anchor_type = anchor.get("type") or "unspecified"
    reader_ids = set(anchor.get("reader_verified_rows") or [])
    if anchor_type not in ("human", "unspecified") and reader_ids:
        basis = [a for a in answers if a.get("id") in reader_ids]
        gate_basis = "reader_verified_rows"
    else:
        basis = answers
        gate_basis = "all_rows"

    dim_stats: Dict[str, Dict] = {}
    for dim in DIMENSIONS:
        human = [(a.get("human") or {}).get(dim) for a in basis]
        judge = [(a.get("judge") or {}).get(dim) for a in basis]
        dim_stats[dim] = _agreement(human, judge)

    human_overall = [
        overall_score(a.get("human") or {}) for a in basis
    ]
    judge_overall = [
        overall_score(a.get("judge") or {}) for a in basis
    ]
    overall = _agreement(human_overall, judge_overall)
    # Paired scores: a human score with no judge score cannot calibrate
    # anything, so it does not count toward the gate minimum.
    scored = sum(
        1 for h, j in zip(human_overall, judge_overall)
        if h is not None and j is not None
    )

    kappa = overall.get("kappa")
    rho = overall.get("spearman")
    kappa_ok = kappa is not None and kappa >= KAPPA_MIN
    spearman_ok = rho is not None and rho >= SPEARMAN_MIN
    enough = scored >= MIN_SCORED_ANSWERS
    gate_passed = enough and (kappa_ok or spearman_ok)

    # A gate computed on >= MIN_SCORED_ANSWERS reader-verified rows is a
    # human calibration even when the rest of the sheet is LLM-anchored.
    human_validated = anchor_type in ("human", "unspecified") or (
        gate_basis == "reader_verified_rows" and enough
    )
    judge_models = sorted({
        (a.get("judge") or {}).get("model")
        for a in basis if (a.get("judge") or {}).get("model")
    })
    prompt_versions = sorted({
        (a.get("judge") or {}).get("prompt_version")
        for a in basis if (a.get("judge") or {}).get("prompt_version")
    })
    return {
        "ran": True,
        "analyzed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "set_id": SET_ID,
        "gate_basis": gate_basis,
        "n_basis": len(basis),
        "n_total": len(answers),
        "n_scored": scored,
        "n_unscored": len(basis) - scored,
        "n_judge_failures": sum(
            1 for a in basis
            if a.get("judge_failure") and not a.get("judge")
        ),
        "judge_models_seen": judge_models,
        "prompt_versions_seen": prompt_versions,
        "dimensions": dim_stats,
        "overall": overall,
        "gate_passed": gate_passed,
        "enough_scores": enough,
        "kappa_ok": kappa_ok,
        "spearman_ok": spearman_ok,
        "thresholds": {
            "kappa_min": KAPPA_MIN,
            "spearman_min": SPEARMAN_MIN,
            "min_scored_answers": MIN_SCORED_ANSWERS,
        },
        "anchor": {"type": anchor_type, "human_validated": human_validated},
        "human_validated": human_validated,
        "revise_rubric": bool(enough and not gate_passed),
    }


# ---------------------------------------------------------------------------
# Judge
# ---------------------------------------------------------------------------

def _extract_json(text: str) -> Optional[Dict]:
    if not text:
        return None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except (ValueError, TypeError):
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(text[start:end + 1])
            if isinstance(parsed, dict):
                return parsed
        except (ValueError, TypeError):
            return None
    return None


def parse_judge_response(text: str) -> Tuple[Optional[Dict], Optional[str]]:
    """Parse the rubric JSON; return ``(scores, failure)``.

    Any missing or out-of-range dimension fails the whole judgment — an
    excluded row, never a partially fabricated score.
    """
    parsed = _extract_json(text)
    if not parsed:
        return None, "parse_failure"
    scores: Dict[str, int] = {}
    for dim in LLM_DIMENSIONS:
        key = dim if dim in parsed else dim.replace("_", "")
        value = parsed.get(key)
        try:
            number = int(round(float(value)))
        except (TypeError, ValueError):
            return None, "parse_failure"
        if not (SCALE_MIN <= number <= SCALE_MAX):
            return None, "parse_failure"
        scores[dim] = number
    rationale = parsed.get("rationale")
    if isinstance(rationale, str):
        scores["rationale"] = rationale[:400]
    return scores, None


def deterministic_citation_score(
    answer: str, evidence: str
) -> Tuple[Optional[int], Dict]:
    """1-5 citation-validity score from label presence + reachability (cite-v2).

    Kept deterministic because the pinned small judge reliably misreads
    Sage's bracketed label format; label validity is a string check, not a
    judgment call.  Claim-level support (does the cited passage support the
    sentence?) is Phase 11.3's citation-precision metric.

    Returns ``(None, stats)`` with ``stats["na"]`` when the answer has no
    real source labels -- typical for a correct refusal.  v1 scored those
    rows 2, which penalised exactly the behaviour the unanswerable stratum
    exists to reward.
    """
    checks = citation_check(answer, evidence)
    total = len(checks)
    found = sum(1 for c in checks if c.get("found"))
    if total == 0:
        return None, {"total": 0, "found": 0, "ratio": 0.0, "na": True}
    ratio = found / total
    if ratio >= 0.9:  # a single reachable label is already valid (v1 capped at 4)
        score = 5
    elif ratio >= 0.75:
        score = 4
    elif ratio >= 0.5:
        score = 3
    elif found > 0:
        score = 2
    else:
        score = 1
    return score, {"total": total, "found": found, "ratio": ratio}


def _gateway_complete(prompt: str) -> Tuple[str, str]:
    """Pinned EVALUATE call; returns ``(text, model)`` or raises."""
    import asyncio

    from core.ai_gateway.contracts import AITaskRequest, TaskType
    from core.ai_gateway.gateway import get_gateway

    request = AITaskRequest(
        task=TaskType.EVALUATE,
        input=prompt,
        temperature=CALIBRATION_JUDGE_TEMPERATURE,
        max_tokens=300,
        allow_deterministic_fallback=False,
        preferred_model=CALIBRATION_JUDGE_MODEL,
        metadata={"caller": "evaluator:sage_calibration",
                  "prompt_version": CALIBRATION_PROMPT_VERSION},
    )
    result = asyncio.run(get_gateway().execute(request))
    prov = result.provenance
    if not result.is_success() or getattr(prov, "method", "") != "llm":
        raise RuntimeError(getattr(prov, "error", None) or "judge returned no LLM result")
    text = result.result if isinstance(result.result, str) else json.dumps(result.result)
    return text, (getattr(prov, "model", None) or "")


def score_calibration_answer(
    question: str,
    answer: str,
    evidence: str,
    complete=None,
) -> Tuple[Optional[Dict], Optional[str]]:
    """Run the pinned rubric judge on one answer.

    ``complete(prompt) -> (text, model)`` is injectable for tests.  Returns
    ``(scores, failure)``; infra failures are recorded and excluded.
    """
    if not (answer or "").strip():
        return None, "empty_answer"
    prompt = CALIBRATION_PROMPT.format(
        question=(question or "")[:4000],
        answer=(answer or "")[:12000],
        evidence=(evidence or "")[:EVIDENCE_CHARS],
    )
    try:
        text, model = (complete or _gateway_complete)(prompt)
    except Exception as e:  # noqa: BLE001 - excluded, never zeroed
        logger.warning("Calibration judge failed: %s", e)
        return None, "infra_error"
    scores, failure = parse_judge_response(text or "")
    if scores is not None:
        cite_score, cite_stats = deterministic_citation_score(answer, evidence)
        scores["citation_validity"] = cite_score
        scores["citation_source"] = "deterministic"
        scores["citation_stats"] = cite_stats
        scores["citation_rule_version"] = CITATION_RULE_VERSION
        scores["model"] = model or CALIBRATION_JUDGE_MODEL
        scores["prompt_version"] = CALIBRATION_PROMPT_VERSION
        scores["temperature"] = CALIBRATION_JUDGE_TEMPERATURE
    return scores, failure


# ---------------------------------------------------------------------------
# Sampling / sheet construction
# ---------------------------------------------------------------------------

def _stratified_pick(rows: List[Dict], n: int) -> List[Dict]:
    """Evenly spaced pick within one stratum (deterministic)."""
    if n <= 0:
        return []
    if n >= len(rows):
        return list(rows)
    if n == 1:
        return [rows[len(rows) // 2]]
    indices = []
    for i in range(n):
        idx = int(math.floor(i * (len(rows) - 1) / (n - 1) + 0.5))
        if idx not in indices:
            indices.append(idx)
    return [rows[i] for i in indices]


def plan_items(limit: int = 0) -> List[Dict]:
    """Build the deterministic 60-answer sampling plan."""
    from core.retrieval_eval_10_4 import load_questions as load_retrieval
    from core.sage_eval import load_questions as load_macro

    plan: List[Dict] = []
    for q in load_macro():
        for arm in MACRO_ARMS:
            plan.append({
                "id": f"macro-{arm}-{q.get('id')}",
                "set": "sage_macro_faithfulness",
                "arm": arm,
                "stratum": "macro",
                "question_obj": q,
            })

    by_stratum: Dict[str, List[Dict]] = {}
    for q in load_retrieval():
        by_stratum.setdefault(q.get("stratum", ""), []).append(q)
    for stratum, quota in RETRIEVAL_QUOTAS.items():
        for q in _stratified_pick(by_stratum.get(stratum, []), quota):
            plan.append({
                "id": f"retrieval-{q.get('id')}",
                "set": "retrieval_passage_10_4",
                "arm": "tier3",
                "stratum": stratum,
                "question_obj": q,
            })
    for q in _stratified_pick(
        by_stratum.get("unanswerable", []), UNANSWERABLE_SAMPLE
    ):
        plan.append({
            "id": f"unanswerable-{q.get('id')}",
            "set": "retrieval_passage_10_4",
            "arm": "tier3",
            "stratum": "unanswerable",
            "question_obj": q,
        })

    return plan[:limit] if limit else plan


def evidence_excerpt(context: str, max_chars: int = EVIDENCE_CHARS) -> str:
    """Context capped at ``max_chars`` (full when it fits)."""
    text = context or ""
    if len(text) <= max_chars:
        return text
    return "[...context truncated; showing the evidence tail...]\n" + text[-max_chars:]


_URL_RE = re.compile(r"\(https?://[^)]+\)")
_CITATION_RE = re.compile(r"\[([^\[\]]{3,200})\]")
_CITATION_STOP = {
    "month", "run", "the", "and", "of", "for", "with", "ai", "news", "blog",
    "milestone", "milestones",  # [Milestone: 2026-05-20] is a timeline marker
}


def _normalise_text(text: str) -> str:
    text = _URL_RE.sub(" ", (text or "").lower())
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def citation_check(
    answer: str,
    context: str,
    max_items: int = MAX_CITATION_CHECKS,
) -> List[Dict]:
    """Heuristic per-citation reachability check for the human reader.

    Extracts bracketed citation labels from the answer and marks each as
    found when at least 60% of its non-date content tokens appear in the
    context.  This is a reading aid, not a judge: it catches fabricated
    sources and citations that point outside the answer's evidence, without
    asking the reader to scan a 40k-char context by hand.

    cite-v2: a label whose content tokens are all dates/stopwords
    (``[Month 2026-05]``, ``[Run 2026-08-04]``, ``[Milestone: 2026-05-20]``)
    is a timeline annotation, not a source, and is not returned at all --
    v1 counted these as unreachable sources (macro-tier3-m03: 7 false misses).
    """
    labels: List[str] = []
    for raw in _CITATION_RE.findall(answer or ""):
        label = _URL_RE.sub("", raw).strip()
        if not label or _normalise_text(label) in _CITATION_STOP:
            continue
        if label not in labels:
            labels.append(label)
        if len(labels) >= max_items:
            break
    if not labels:
        return []
    ctx_tokens = set(_normalise_text(context).split())
    checks: List[Dict] = []
    for label in labels:
        tokens = [
            t for t in _normalise_text(label).split()
            if t not in _CITATION_STOP and not t.isdigit()
        ]
        if not tokens:
            continue  # date-only marker: not a source label
        found = sum(1 for t in tokens if t in ctx_tokens) / len(tokens) >= 0.6
        checks.append({"citation": label[:200], "found": found})
    return checks


def _build_item(plan_item: Dict, row: Dict, judge_scores: Optional[Dict],
                judge_failure: Optional[str]) -> Dict:
    q = plan_item["question_obj"]
    # A failed generation's response is an error notice / traceback, not an
    # answer.  Keep the row (visible as a failure) but never put it in front
    # of the human rater as if it were scoreable prose.
    answer = "" if row.get("failure") else (row.get("answer_text") or "")
    context = row.get("context_text") or ""
    return {
        "id": plan_item["id"],
        "set": plan_item["set"],
        "arm": plan_item["arm"],
        "stratum": plan_item["stratum"],
        "question": q.get("question", ""),
        "answer": answer,
        # Full context for the judge (matches what the answer saw); the reader
        # gets the 12k tail excerpt plus the citation checklist.
        "evidence": evidence_excerpt(context, EVIDENCE_CHARS),
        "evidence_excerpt": evidence_excerpt(context, EXCERPT_CHARS),
        "citation_check": citation_check(answer, context),
        "context_chars": len(context),
        "generation_failure": row.get("failure"),
        "judge": judge_scores,
        "judge_failure": judge_failure,
        "human": {dim: None for dim in DIMENSIONS} | {"notes": ""},
    }


def _sheet_shell(answers: List[Dict]) -> Dict:
    return {
        "id": SET_ID,
        "name": "Sage human calibration (Phase 11.2)",
        "description": (
            "60 Sage answers scored on a 4-dimension 5-point rubric by a "
            "pinned judge and by a human reader. Agreement is measured with "
            "quadratic-weighted kappa and Spearman."
        ),
        "kind": "calibration",
        "metric": "quadratic-weighted kappa / Spearman",
        "created": time.strftime("%Y-%m-%d", time.gmtime()),
        "runner": "python -m core.sage_calibration --generate / --analyze",
        "results_key": RESULTS_KEY,
        "rubric": {
            "scale": [SCALE_MIN, SCALE_MAX],
            "dimensions": {
                "support": "Every factual claim is backed by the evidence shown.",
                "specificity": "Concrete names, numbers, dates and details.",
                "citation_validity": ("Source labels are present and reachable in the "
                                  "evidence (deterministic checklist; date-only "
                                  "markers are not sources; N/A when an answer "
                                  "cites nothing, e.g. a correct refusal; "
                                  "claim-level support is Phase 11.3)."),
                "usefulness": "Directly answers the question at the right scope.",
            },
        },
        "judge": {
            "model_key": CALIBRATION_JUDGE_MODEL,
            "prompt_version": CALIBRATION_PROMPT_VERSION,
            "citation_rule_version": CITATION_RULE_VERSION,
            "temperature": CALIBRATION_JUDGE_TEMPERATURE,
            "evidence_chars": EVIDENCE_CHARS,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        },
        "questions": [
            {"id": a["id"], "question": a["question"], "stratum": a["stratum"]}
            for a in answers
        ],
        "answers": answers,
    }


def _generate_answer_item(item: Dict, manager) -> Dict:
    """Generate + judge one planned answer (one retry on provider failure)."""
    from core.sage_eval import run_sage_question

    q = item["question_obj"]
    row = {}
    for attempt in range(2):
        row = run_sage_question(
            q, arm=item["arm"], manager=manager,
            judge_answer=False, include_text=True,
        )
        if not row.get("failure"):
            break
        if attempt == 0:
            time.sleep(1.5)
    scores = None
    failure = None
    if not row.get("failure"):
        scores, failure = score_calibration_answer(
            q.get("question", ""),
            row.get("answer_text") or "",
            evidence_excerpt(row.get("context_text") or "", EVIDENCE_CHARS),
        )
    return _build_item(item, row, scores, failure)


def generate_sheet(limit: int = 0, force: bool = False, path: Optional[Path] = None) -> Dict:
    """Generate the calibration sheet (answers + pinned judge scores)."""
    from core.evaluator import _gateway_has_providers
    from core.supabase_client import get_supabase_manager

    path = path or SHEET_PATH
    if path.exists() and not force:
        raise FileExistsError(
            f"{path} already exists; use --rejudge or --force. Refusing to "
            "overwrite human scores."
        )
    if path.exists() and force:
        existing = load_sheet(path)
        if existing and any(
            any((a.get("human") or {}).get(d) is not None for d in DIMENSIONS)
            for a in existing.get("answers") or []
        ):
            raise ValueError(
                "Sheet has human scores; use --rejudge instead of --force."
            )
    manager = get_supabase_manager()
    if not manager or not manager.is_available():
        return {"ran": False, "reason": "supabase_unavailable"}
    if not _gateway_has_providers():
        return {"ran": False, "reason": "no_gateway_providers"}

    plan = plan_items(limit)
    if not plan:
        return {"ran": False, "reason": "no_questions"}
    answers: List[Dict] = []
    # Build the shell and checkpoint after every answer so an interrupted
    # run (or a provider outage) never discards completed generation work.
    sheet = _sheet_shell(answers)
    save_sheet(sheet, path)
    for i, item in enumerate(plan, 1):
        print(f"[{i}/{len(plan)}] {item['id']} ({item['arm']}) ...", flush=True)
        answers.append(_generate_answer_item(item, manager))
        sheet["questions"] = [
            {"id": a["id"], "question": a["question"], "stratum": a["stratum"]}
            for a in answers
        ]
        save_sheet(sheet, path)

    save_sheet(sheet, path)
    scored = sum(1 for a in answers if a.get("judge"))
    print(f"Wrote {len(answers)} answers ({scored} judge-scored) to {path}")
    return sheet


def fill_failures(limit: int = 0, path: Optional[Path] = None) -> Dict:
    """Regenerate failed/empty answers AND add plan items missing from the sheet.

    Designed for quota-limited, interrupted, or plan-extended runs: a sheet
    can be completed over several days without re-asking the model for
    finished answers.
    """
    from core.evaluator import _gateway_has_providers
    from core.supabase_client import get_supabase_manager

    path = path or SHEET_PATH
    sheet = load_sheet(path)
    if not sheet:
        raise FileNotFoundError(f"No calibration sheet at {path}")
    manager = get_supabase_manager()
    if not manager or not manager.is_available():
        return {"ran": False, "reason": "supabase_unavailable"}
    if not _gateway_has_providers():
        return {"ran": False, "reason": "no_gateway_providers"}

    answers = sheet.get("answers") or []
    existing_ids = {a.get("id") for a in answers}
    plan = {item["id"]: item for item in plan_items()}
    work = [
        ("fill", a) for a in answers
        if (a.get("generation_failure") or not a.get("answer"))
        and a.get("id") in plan
    ] + [
        ("add", item) for item in plan.values()
        if item["id"] not in existing_ids
    ]
    if limit:
        work = work[:limit]
    filled = added = 0
    for i, (kind, obj) in enumerate(work, 1):
        ident = obj.get("id") if kind == "fill" else obj["id"]
        print(f"[{i}/{len(work)}] {kind}ing {ident} ...", flush=True)
        fresh = _generate_answer_item(plan[obj["id"]], manager)
        if kind == "fill":
            human = obj.get("human")
            if human:
                fresh["human"] = human
            obj.clear()
            obj.update(fresh)
            filled += 1
        else:
            answers.append(fresh)
            added += 1
        sheet["questions"] = [
            {"id": a.get("id"), "question": a.get("question", ""),
             "stratum": a.get("stratum", "")}
            for a in answers
        ]
        save_sheet(sheet, path)
    save_sheet(sheet, path)
    return {"ran": True, "filled": filled, "added": added, "sheet": sheet}


def _judge_is_current(item: Dict) -> bool:
    """True when a row was judged by the current model *and* prompt version.

    Changing either the prompt or the pinned model invalidates the row;
    a model swap that reuses the prompt version must still rejudge.
    """
    judge = item.get("judge") or {}
    return (
        judge.get("prompt_version") == CALIBRATION_PROMPT_VERSION
        and (judge.get("model") or "") == CALIBRATION_JUDGE_MODEL
    )


def rejudge_sheet(
    path: Optional[Path] = None,
    force: bool = False,
    interval: Optional[float] = None,
) -> Dict:
    """Re-run the pinned judge; human scores untouched.

    Skips rows already carrying the current prompt version from the
    current judge model unless ``force``.  A failed call preserves the
    previous judge score (if any) instead of erasing it, so a rate-limited
    run can be resumed without losing work.  Calls are paced by ``interval``
    seconds (default ``REJUDGE_INTERVAL_SECONDS``) to stay under the judge
    provider's burst limit; pass ``0`` to disable pacing (tests).
    """
    pause = REJUDGE_INTERVAL_SECONDS if interval is None else interval
    path = path or SHEET_PATH
    sheet = load_sheet(path)
    if not sheet:
        raise FileNotFoundError(f"No calibration sheet at {path}")
    answers = sheet.get("answers") or []
    targets = [
        item for item in answers
        if force
        or not item.get("judge")
        or not _judge_is_current(item)
    ]
    updated = 0
    for i, item in enumerate(targets, 1):
        print(f"[{i}/{len(targets)}] rejudging {item.get('id')} ...", flush=True)
        if i > 1 and pause:
            time.sleep(pause)
        scores, failure = score_calibration_answer(
            item.get("question", ""), item.get("answer", ""), item.get("evidence", ""),
        )
        if scores is not None:
            item["judge"] = scores
            item["judge_failure"] = None
            updated += 1
        else:
            # Keep any prior score; record that the latest attempt failed.
            item["judge_failure"] = failure
        save_sheet(sheet, path)
    sheet.setdefault("judge", {})
    sheet["judge"].update({
        "model_key": CALIBRATION_JUDGE_MODEL,
        "prompt_version": CALIBRATION_PROMPT_VERSION,
        "citation_rule_version": CITATION_RULE_VERSION,
        "temperature": CALIBRATION_JUDGE_TEMPERATURE,
        "rejudged_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "last_rejudge_targets": len(targets),
        "last_rejudge_updated": updated,
    })
    save_sheet(sheet, path)
    print(f"Rejudged {updated}/{len(targets)} targeted answers.")
    return sheet


# ---------------------------------------------------------------------------
# Human scoring helpers
# ---------------------------------------------------------------------------

def load_sheet(path: Optional[Path] = None) -> Optional[Dict]:
    p = path or SHEET_PATH
    if not p.exists():
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        logger.warning("Could not read calibration sheet %s: %s", p, e)
        return None
    if not isinstance(data, dict) or not isinstance(data.get("answers"), list):
        return None
    return data


def save_sheet(sheet: Dict, path: Optional[Path] = None) -> None:
    p = path or SHEET_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(sheet, f, indent=2, ensure_ascii=False)
        f.write("\n")


def set_human_scores(
    sheet: Dict,
    answer_id: str,
    scores: Sequence[Optional[int]],
    notes: str = "",
) -> bool:
    """Apply four 1-5 human scores to one answer; return False if unknown.

    ``citation_validity`` may be ``None`` (N/A) for a label-free answer such
    as a correct refusal; the other three dimensions must be integers.
    """
    values = list(scores)
    if len(values) != len(DIMENSIONS):
        raise ValueError("Scores must have four entries (one per dimension).")
    checked: List[Optional[int]] = []
    for dim, value in zip(DIMENSIONS, values):
        if value is None:
            if dim != "citation_validity":
                raise ValueError("Only citation_validity may be N/A (None).")
            checked.append(None)
            continue
        number = int(value)
        if not (SCALE_MIN <= number <= SCALE_MAX):
            raise ValueError("Scores must be integers from 1 to 5 "
                             "(or N/A for citation_validity).")
        checked.append(number)
    for item in sheet.get("answers") or []:
        if item.get("id") == answer_id:
            item.setdefault("human", {})
            for dim, value in zip(DIMENSIONS, checked):
                item["human"][dim] = value
            if notes:
                item["human"]["notes"] = notes
            return True
    return False


def export_csv(path: Optional[Path] = None, csv_path: Optional[Path] = None) -> Path:
    """Write a spreadsheet-friendly scoring sheet (no judge scores shown)."""
    sheet = load_sheet(path)
    if not sheet:
        raise FileNotFoundError(f"No calibration sheet at {path or SHEET_PATH}")
    out = csv_path or CSV_PATH
    out.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig so Excel on Windows reads the excerpt characters correctly;
    # import uses the same codec (it transparently accepts a plain UTF-8 file).
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "id", "set", "arm", "stratum", "question", "answer",
            "evidence_excerpt", "citation_check", "generation_failure",
            "human_support", "human_specificity", "human_citation_validity",
            "human_usefulness", "human_notes",
        ])
        for a in sheet.get("answers") or []:
            human = a.get("human") or {}
            checks = a.get("citation_check") or []
            check_text = "; ".join(
                f"{'OK' if c.get('found') else 'MISS'}: {c.get('citation', '')}"
                for c in checks
            )
            writer.writerow([
                a.get("id"), a.get("set"), a.get("arm"), a.get("stratum"),
                a.get("question"), a.get("answer"),
                a.get("evidence_excerpt") or a.get("evidence"),
                check_text,
                a.get("generation_failure") or "",
                human.get("support", ""), human.get("specificity", ""),
                human.get("citation_validity", ""), human.get("usefulness", ""),
                human.get("notes", ""),
            ])
    return out


def import_csv(path: Optional[Path] = None, csv_path: Optional[Path] = None) -> Dict:
    """Merge filled human-score columns from the CSV back into the sheet."""
    sheet = load_sheet(path)
    if not sheet:
        raise FileNotFoundError(f"No calibration sheet at {path or SHEET_PATH}")
    source = csv_path or CSV_PATH
    updated = 0
    with open(source, "r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            answer_id = row.get("id")
            raw = [row.get(f"human_{dim}") for dim in DIMENSIONS]
            if not answer_id or not any(str(v or "").strip() for v in raw):
                continue
            nums: List[Optional[int]] = []
            for dim, value in zip(DIMENSIONS, raw):
                text = str(value or "").strip()
                if not text:
                    # Blank citation_validity = N/A (label-free answer, e.g. a
                    # correct refusal).  Blanks elsewhere are rejected by
                    # set_human_scores with a clear message.
                    nums.append(None)
                    continue
                try:
                    nums.append(int(float(text)))
                except (TypeError, ValueError):
                    raise ValueError(f"Non-numeric score for {answer_id}: {raw}")
            set_human_scores(sheet, answer_id, nums, (row.get("human_notes") or "").strip())
            updated += 1
    save_sheet(sheet, path)
    return {"updated": updated, "sheet": sheet}


def print_index(sheet: Dict) -> None:
    _safe_print(f"\n{sheet.get('name', 'Calibration sheet')} - "
                f"{len(sheet.get('answers') or [])} answers")
    _safe_print(f"{'id':<22} {'set':<24} {'stratum':<11} ready")
    for a in sheet.get("answers") or []:
        human = a.get("human") or {}
        # A label-free answer (e.g. a correct refusal) has no citation score
        # to give -- cite-v2 N/A -- so it does not block "complete".
        cite_na = deterministic_citation_score(
            a.get("answer") or "", a.get("evidence") or "")[0] is None
        done = all(human.get(d) is not None for d in LLM_DIMENSIONS) and (
            human.get("citation_validity") is not None or cite_na)
        if a.get("generation_failure") or not a.get("answer"):
            state = "FAILED"
        elif a.get("judge_failure") or not a.get("judge"):
            state = "JFAIL"
        else:
            state = "yes" if done else "-"
        _safe_print(f"{str(a.get('id'))[:22]:<22} {str(a.get('set'))[:24]:<24} "
                    f"{str(a.get('stratum'))[:11]:<11} {state}")


def print_answer(sheet: Dict, answer_id: Optional[str] = None, next_unscored: bool = False) -> Optional[Dict]:
    answers = sheet.get("answers") or []
    item = None
    if answer_id:
        item = next((a for a in answers if a.get("id") == answer_id), None)
    elif next_unscored:
        item = next(
            (
                a for a in answers
                if not a.get("generation_failure") and a.get("answer")
                and a.get("judge") and not a.get("judge_failure")
                and any((a.get("human") or {}).get(d) is None for d in DIMENSIONS)
            ),
            None,
        )
    if item is None:
        print("No matching answer. Use --print for the index.")
        return None
    if item.get("generation_failure") or not item.get("answer"):
        _safe_print(f"\n=== {item.get('id')} | generation failed: "
                    f"{item.get('generation_failure') or 'empty answer'} ===")
        _safe_print("This row is excluded from calibration; do not score it.")
        return item
    _safe_print(f"\n=== {item.get('id')} | {item.get('set')} | "
                f"{item.get('arm')} | {item.get('stratum')} ===")
    if not item.get("judge"):
        _safe_print(f"NOTE: judge failed ({item.get('judge_failure') or 'missing'}); "
                    "this row cannot be paired until --rejudge succeeds.")
    _safe_print(f"\nQUESTION:\n{item.get('question', '')}")
    _safe_print(f"\nANSWER:\n{item.get('answer', '')}")
    _safe_print(f"\nEVIDENCE EXCERPT ({item.get('context_chars', 0)} chars "
                f"assembled; full context is in the JSON):\n"
                f"{item.get('evidence_excerpt') or item.get('evidence', '')}")
    checks = item.get("citation_check") or []
    if checks:
        _safe_print("\nCITATION CHECK (heuristic; reading aid only):")
        for c in checks:
            _safe_print(f"  {'OK  ' if c.get('found') else 'MISS'} "
                        f"{c.get('citation', '')}")
    _safe_print("\nScore it (1-5 per dimension):")
    _safe_print(f"  python -m core.sage_calibration --score S P C U --id {item.get('id')}")
    _safe_print("  (S=support, P=specificity, C=citation_validity, U=usefulness)")
    return item


def analyze(path: Optional[Path] = None) -> Dict:
    sheet = load_sheet(path)
    if not sheet:
        raise FileNotFoundError(f"No calibration sheet at {path or SHEET_PATH}")
    result = analyze_sheet(sheet)
    # Snapshot only when the gate is computed on human data: the whole
    # sheet is human-anchored, or a reader-verified subset of at least
    # MIN_SCORED_ANSWERS carries the gate.  An LLM-anchored pass is never
    # stamped as the 11.2 gate.
    human_validated = result.get("human_validated", True)
    if not human_validated:
        result["snapshot_suppressed"] = True
    if result.get("n_scored", 0) > 0 and human_validated:
        try:
            from core.supabase_client import get_supabase_manager
            manager = get_supabase_manager()
            if manager and manager.is_available():
                manager.upsert_app_setting(RESULTS_KEY, result)
        except Exception as e:  # noqa: BLE001
            logger.debug("Failed to snapshot calibration result: %s", e)
    return result


def print_analysis(result: Dict) -> None:
    print("\nPhase 11.2 - human calibration")
    print(f"  scored {result['n_scored']}/{result['n_total']} answers "
          f"({result['n_judge_failures']} judge failures)")
    if result.get("gate_basis") == "reader_verified_rows":
        print(f"  gate basis: {result['n_basis']} reader-verified rows "
              f"(of {result['n_total']} in the sheet; LLM-anchored rows excluded)")
    if result["n_scored"] == 0:
        print("  no reader scores yet - gate pending (use --next / --export-csv)")
    print(f"  judge model(s): {', '.join(result['judge_models_seen']) or '-'} "
          f"| prompt {', '.join(result['prompt_versions_seen']) or '-'}")
    print(f"  {'dimension':<18} {'kappa':>7} {'spearman':>9} {'mae':>6} {'exact':>7}")
    for dim in DIMENSIONS + ("overall",):
        stats = result["overall"] if dim == "overall" else result["dimensions"][dim]
        k = f"{stats['kappa']:.3f}" if stats.get("kappa") is not None else "  -  "
        s = f"{stats['spearman']:.3f}" if stats.get("spearman") is not None else "  -  "
        m = f"{stats['mae']:.2f}" if stats.get("mae") is not None else " - "
        e = f"{stats['exact_agreement']:.0%}" if stats.get("exact_agreement") is not None else " - "
        print(f"  {dim:<18} {k:>7} {s:>9} {m:>6} {e:>7}")
    if not result["enough_scores"]:
        print(f"  need >= {MIN_SCORED_ANSWERS} scored answers for a verdict")
    print(f"  kappa >= {KAPPA_MIN}: {'PASS' if result['kappa_ok'] else 'FAIL'} | "
          f"Spearman >= {SPEARMAN_MIN}: {'PASS' if result['spearman_ok'] else 'FAIL'}")
    print(f"GATE: {'PASSED' if result['gate_passed'] else 'NOT PASSED'}")
    if not result.get("human_validated", True):
        anchor_type = (result.get("anchor") or {}).get("type", "?")
        print(f"  anchor: {anchor_type} - NOT human-validated; this verdict is "
              "excluded from app_settings (docs/EVALUATION.md 3.9)")
    if result["revise_rubric"]:
        print("  Below threshold: revise the rubric/judge prompt before trusting any gate.")


if __name__ == "__main__":
    import argparse

    from core.logger import setup_logger
    setup_logger("sage_calibration")

    parser = argparse.ArgumentParser(
        description="Phase 11.2 human calibration of the Sage quality judge"
    )
    parser.add_argument("--path", default=None, help="sheet path override")
    parser.add_argument("--generate", action="store_true")
    parser.add_argument("--fill-failures", action="store_true",
                        help="regenerate only failed/empty answers, keeping the rest")
    parser.add_argument("--rejudge", action="store_true")
    parser.add_argument("--rejudge-interval", type=float, default=None,
                        help="seconds between judge calls (default 4.0; 0 disables)")
    parser.add_argument("--analyze", action="store_true")
    parser.add_argument("--print", dest="print_sheet", action="store_true")
    parser.add_argument("--next", action="store_true")
    parser.add_argument("--id", dest="answer_id", default=None)
    parser.add_argument("--score", nargs=4, type=int, default=None,
                        metavar=("SUPPORT", "SPECIFICITY", "CITATION", "USEFULNESS"))
    parser.add_argument("--notes", default="")
    parser.add_argument("--export-csv", action="store_true")
    parser.add_argument("--import-csv", action="store_true")
    parser.add_argument("--csv", default=None)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    path = Path(args.path) if args.path else None
    csv_path = Path(args.csv) if args.csv else None

    if args.generate:
        generate_sheet(limit=args.limit, force=args.force, path=path)
    elif args.fill_failures:
        out = fill_failures(limit=args.limit, path=path)
        print(f"Filled {out.get('filled', 0)} failed and added "
              f"{out.get('added', 0)} missing answers.")
    elif args.rejudge:
        rejudge_sheet(path, force=args.force, interval=args.rejudge_interval)
    elif args.export_csv:
        out = export_csv(path=path, csv_path=csv_path)
        print(f"Wrote {out}\nFill the human_* columns, then run --import-csv.")
    elif args.import_csv:
        out = import_csv(path=path, csv_path=csv_path)
        print(f"Merged {out['updated']} scored rows into the sheet.")
    elif args.score:
        sheet = load_sheet(path)
        if not sheet:
            raise SystemExit(f"No calibration sheet at {path or SHEET_PATH}")
        if not args.answer_id:
            raise SystemExit("--score requires --id")
        ok = set_human_scores(sheet, args.answer_id, args.score, args.notes)
        if not ok:
            raise SystemExit(f"Unknown answer id: {args.answer_id}")
        save_sheet(sheet, path)
        print(f"Saved scores for {args.answer_id}.")
    elif args.print_sheet or args.next or args.answer_id:
        sheet = load_sheet(path)
        if not sheet:
            raise SystemExit(f"No calibration sheet at {path or SHEET_PATH}")
        if args.answer_id or args.next:
            print_answer(sheet, args.answer_id, next_unscored=args.next)
        else:
            print_index(sheet)
    else:
        result = analyze(path)
        print_analysis(result)