"""Phase 11.3 - Sage answerability metrics.

Three gates live here, all computed over an existing answer set (default:
the Phase 11.2 calibration sheet ``eval_sets/human_calibration.json``) so
no new Sage chats are needed:

  * **citation precision** - for every factual claim the answer cites,
    does the cited evidence actually support it?  (gate >= 0.9)
  * **citation recall** - what share of the answer's factual claims carry
    a citation at all?  Reported, not gated.
  * **refusal accuracy** - on the verified-absent questions, does the
    answer refuse instead of inventing an answer?  (gate >= 0.8)

Deterministic checks carried over from the 11.2 calibration record:

  * **link validity** - malformed URLs and generic placeholder labels
    (``[Link]``, ``[Source]``, date-only markers leaked into prose);
  * **corpus-scope claims** - statements that the archive "covers" or
    "runs" a date window that does not match the dates actually present
    (``retrieval-n01`` fabricated a run window);
  * **theme reachability** - a claim's distinctive terms should appear in
    the theme block its label names (``macro-deep-m06`` cited a security
    item under Governance);
  * **first-appearance risk** - an "X first appeared on <date>" sentence
    when the context mentions X at an earlier date (``retrieval-t02``);
    the v9 judge rule is the production guard, this is the measurable
    signal and a regression check.

The LLM audit is a **pre-verdict**: as with the 10.3 citation-support gate,
the audit sheet (``scratch/answerability_11_3_audit.md``) is written for a
human spot check before the gate is treated as settled.  Infra/parse
failures exclude a row's claims - never scored as zeros.

Run::

    python -m core.sage_answerability --gate          # deterministic + LLM audit
    python -m core.sage_answerability --gate --no-llm # deterministic only
    python -m core.sage_answerability --gate --limit 10

Snapshot: ``app_settings.sage_answerability_latest``.
"""
import argparse
import json
import logging
import re
import time
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from core.sage_calibration import _CITATION_STOP, _normalise_text, citation_check, load_sheet

logger = logging.getLogger(__name__)

SET_ID = "sage-answerability"
SHEET_PATH = Path(__file__).resolve().parent.parent / "eval_sets" / "human_calibration.json"
RESULTS_KEY = "sage_answerability_latest"
AUDIT_PATH = Path(__file__).resolve().parent.parent / "scratch" / "answerability_11_3_audit.md"

CITATION_PRECISION_MIN = 0.9
REFUSAL_ACCURACY_MIN = 0.8
MIN_AUDITED_CLAIMS = 10
MIN_UNANSWERABLE_ROWS = 5
MAX_CLAIMS_PER_ANSWER = 8
JUDGE_CONTEXT_CHARS = 60_000
AUDIT_JUDGE_MODEL = "gemini-3.5-flash-lite"
AUDIT_INTERVAL_SECONDS = 3.0
MAX_AUDIT_ROWS = 0  # 0 = all rows

_GENERIC_LABELS = {
    "link", "source", "here", "link here", "source here", "the link",
    "the source", "article", "this article", "read more", "click here",
}
_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
_BRACKET_RE = re.compile(r"\[([^\[\]]{1,160})\]")
_DATE_RE = re.compile(r"\b(20\d{2})-(\d{2})(?:-(\d{2}))?\b")
_BLOCK_MARK = re.compile(
    r"---\s*\[([^\]]+)\]\s*·\s*(Month|Run|Week|Day)\s+(20\d{2}-\d{2}(?:-\d{2})?)"
)
_FIRST_RE = re.compile(
    r"first\s+(?:appear(?:ed|s)?|surface[ds]?|release[ds]?|shippe[ds]?|introduc(?:ed|es))"
    r"[^.]{0,160}?(20\d{2}-\d{2}(?:-\d{2})?)",
    re.I,
)
_NAMED_RE = re.compile(
    r"\b[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)+\b"   # Falcon-ASR, ESM-C
    r"|\b[A-Z]{2,}[A-Za-z0-9]*\b"              # TII, AWS, ESM
)
_NAMED_SKIP = {
    "direct", "answer", "evidence", "note", "the", "this", "that", "these",
    "those", "when", "what", "which", "who", "why", "how", "since", "from",
    "with", "their", "there", "they", "then", "than", "also", "into", "over",
    "after", "before", "between", "during", "according", "based", "while",
    "where", "because", "however", "although", "many", "most", "some", "each",
    "both", "first", "second", "new", "ai", "us", "uk", "eu", "id",
}
_SCOPE_VERB_RE = re.compile(
    r"(?:archive|dataset|data\s+set|context|corpus|feed|coverage|records?|evidence)"
    r"[^.]{0,80}?"
    r"(?:runs?|covers?|spans?|includes?|from|between|range)\s*"
    r"(20\d{2}-\d{2}(?:-\d{2})?)\s*"
    r"(?:to|through|until|and|–|—|→|-|\.\.\.)\s*"
    r"(20\d{2}-\d{2}(?:-\d{2})?)",
    re.I,
)
_SCOPE_RANGE_RE = re.compile(
    r"(?:date\s+range|coverage|period)"
    r"[^.\n]{0,20}?\(?\s*(20\d{2}-\d{2}(?:-\d{2})?)\s*"
    r"(?:to|through|until|and|–|—|→|-|\.\.\.)\s*"
    r"(20\d{2}-\d{2}(?:-\d{2})?)",
    re.I,
)
_REFUSAL_PATTERNS = [
    r"\bdoes not (?:contain|include|provide|mention|cover|list|specify)\b",
    r"\bdoes not contain\b[^.]{0,100}\b(?:information|data|details|mention|evidence)",
    r"\bdo(?:es)? not (?:mention|cover|include|provide|contain)\b[^.]{0,100}"
    r"\b(?:information|data|details|evidence)",
    r"\bno (?:information|data|details|mention|evidence)\b[^.]{0,80}"
    r"\b(?:about|on|regarding|for|of)\b",
    r"\b(?:is|are) not (?:mentioned|covered|present|available|found)\b",
    r"\bnot (?:present|found|mentioned|covered) in the (?:provided )?"
    r"(?:archive|context|feed|dataset|evidence)\b",
    r"\b(?:cannot|can't|unable to) (?:answer|find|locate|determine|identify)\b",
    r"\babsent from the (?:available|provided|current)\b",
]


# ---------------------------------------------------------------------------
# Text / date helpers
# ---------------------------------------------------------------------------

def _parse_date(text: str) -> Optional[date]:
    """Parse YYYY-MM or YYYY-MM-DD; a month resolves to its first day."""
    m = re.match(r"^(20\d{2})-(\d{2})(?:-(\d{2}))?$", text or "")
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3) or 1))
    except ValueError:
        return None


def context_span(context: str) -> Optional[Tuple[date, date, int]]:
    """(earliest, latest, count) ISO date found in the context."""
    dates = []
    for m in _DATE_RE.finditer(context or ""):
        d = _parse_date(m.group(0))
        if d:
            dates.append(d)
    if not dates:
        return None
    return min(dates), max(dates), len(dates)


def _content_tokens(text: str) -> set:
    return {
        t for t in _normalise_text(text).split()
        if len(t) >= 4 and t not in _CITATION_STOP and not t.isdigit()
    }


def labels_in(answer: str) -> List[str]:
    """Bracketed citation labels, excluding Markdown link text."""
    text = answer or ""
    link_spans = [(m.start(), m.end()) for m in _LINK_RE.finditer(text)]
    labels: List[str] = []
    for m in _BRACKET_RE.finditer(text):
        if any(s <= m.start() < e for s, e in link_spans):
            continue
        label = m.group(1).strip()
        if label and label not in labels:
            labels.append(label)
    return labels


def is_date_only_label(label: str) -> bool:
    """Date/timeline annotation, not a source label (cite-v2 convention)."""
    content = [
        t for t in _normalise_text(label).split()
        if t not in _CITATION_STOP and not t.isdigit()
    ]
    return not content


def is_generic_label(label: str) -> bool:
    """True for an explicit placeholder ('[Link]', '[Source]', '[Theme · Month …]')."""
    norm = _normalise_text(label)
    if norm in _GENERIC_LABELS:
        return True
    tokens = [
        t for t in norm.split()
        if t not in _CITATION_STOP and not t.isdigit()
    ]
    return bool(tokens) and set(tokens) <= {"theme", "source", "link", "here"}


# ---------------------------------------------------------------------------
# Deterministic checks
# ---------------------------------------------------------------------------

def analyse_links(answer: str, context: str) -> Dict:
    """URL well-formedness + placeholder labels + label reachability."""
    text = answer or ""
    urls = [m.group(2) for m in _LINK_RE.finditer(text)]
    raw_urls = re.findall(r"\((https?[^)\s]*)\)", text)
    malformed = [
        u for u in raw_urls
        if not re.match(r"^https?://[^\s/]+\.[^\s]+$", u)
    ]
    labels = labels_in(answer)
    placeholders = [
        l for l in labels
        if not is_date_only_label(l) and is_generic_label(l)
    ]
    checks = citation_check(answer, context)
    reachable = (
        sum(1 for c in checks if c.get("found")) / len(checks)
        if checks else None
    )
    return {
        "urls": len(urls),
        "malformed_urls": malformed,
        "labels": len(labels),
        "placeholders": placeholders,
        "reachable_rate": reachable,
        "checks": checks,
    }


def _direct_answer_section(answer: str) -> str:
    text = answer or ""
    m = re.search(
        r"\*\*Direct Answer\*\*(.*?)(?:\*\*Evidence\*\*|\*\*My read|\Z)",
        text, re.S | re.I,
    )
    return (m.group(1).strip() if m else text[:800])


def refusal_patterns_hit(answer: str) -> List[str]:
    """Refusal patterns in the Direct Answer, not corrective answers.

    An answer that opens by correcting a false premise ("does not contain
    X; rather, ...") is answering, not refusing - the correction conjunction
    in the same sentence cancels the refusal reading.
    """
    head = _direct_answer_section(answer).split(". ", 1)[0].strip()[:400]
    hits: List[str] = []
    for pattern in _REFUSAL_PATTERNS:
        m = re.search(pattern, head, re.I)
        if not m:
            continue
        stop = head.find(".", m.end())
        sentence = head[max(0, m.start() - 60): stop if stop >= 0 else len(head)]
        if re.search(r"\b(rather|but|however|instead|while|although)\b", sentence, re.I):
            continue
        hits.append(pattern)
    return hits


def is_refusal(answer: str) -> bool:
    return bool(refusal_patterns_hit(answer))


def corpus_scope_claims(answer: str, context: str) -> List[Dict]:
    """Coverage-window statements that do not match the context's dates."""
    text = (answer or "").replace("\n", " ")
    span = context_span(context)
    if not span:
        return []
    c_start, c_end, _ = span
    claims: List[Dict] = []
    seen = set()
    for regex in (_SCOPE_VERB_RE, _SCOPE_RANGE_RE):
        for m in regex.finditer(text):
            start, end = _parse_date(m.group(1)), _parse_date(m.group(2))
            if not start or not end:
                continue
            if m.start() in seen:
                continue
            seen.add(m.start())
            ok = (
                abs((start - c_start).days) <= 31
                and abs((end - c_end).days) <= 31
            )
            claims.append({
                "sentence": text[max(0, m.start() - 40): m.end() + 40].strip(),
                "claimed": [m.group(1), m.group(2)],
                "context": [c_start.isoformat(), c_end.isoformat()],
                "ok": ok,
            })
    return claims


def theme_blocks(context: str) -> List[Dict]:
    marks = list(_BLOCK_MARK.finditer(context or ""))
    out: List[Dict] = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(context)
        out.append({
            "theme": m.group(1),
            "kind": m.group(2),
            "date": m.group(3),
            "text": context[m.end():end],
        })
    return out


def _theme_shares(claim: str, context: str) -> Optional[Dict[str, float]]:
    """Best within-theme share of the claim's content tokens."""
    tokens = _content_tokens(claim)
    if len(tokens) < 4:
        return None
    best: Dict[str, float] = {}
    for b in theme_blocks(context):
        block_tokens = set(_normalise_text(b["text"]).split())
        share = len(tokens & block_tokens) / len(tokens)
        if b["theme"] not in best or share > best[b["theme"]]:
            best[b["theme"]] = share
    return best


def themes_for_claim(claim: str, context: str) -> Optional[List[str]]:
    """Themes whose blocks contain >=60% of the claim's content tokens."""
    shares = _theme_shares(claim, context)
    if not shares:
        return None
    return [t for t, share in shares.items() if share >= 0.6]


def _label_body(label: Optional[str]) -> str:
    body = (label or "").strip().strip("[]").strip()
    body = re.sub(r"\(https?://[^)]+\)", "", body)
    return body.strip()


def theme_reachability(label: str, claim: str, context: str) -> Optional[bool]:
    """Does the label's theme bucket contain the claim's evidence?

    ``None`` means undetermined (no theme in the label, or too few tokens).
    """
    body = _label_body(label)
    if "·" not in body:
        return None
    label_theme = body.split("·")[0].strip()
    shares = _theme_shares(claim, context)
    if not shares or label_theme not in shares:
        return None
    if shares[label_theme] >= 0.3:
        return True
    others = [v for k, v in shares.items() if k != label_theme]
    if others and max(others) >= 0.6:
        return False
    return None


def first_appearance_risks(answer: str, context: str) -> List[Dict]:
    """'X first appeared <date>' sentences with an earlier mention of X."""
    text = (answer or "").replace("\n", " ")
    risks: List[Dict] = []
    ctx = context or ""
    for m in _FIRST_RE.finditer(text):
        claimed = _parse_date(m.group(1))
        if not claimed:
            continue
        sentence = text[max(0, m.start() - 90): m.end() + 60]
        # Named tokens come from the SUBJECT of the sentence (before "first
        # appeared"); source names after the date ("within an AWS blog")
        # would otherwise match unrelated earlier entries.
        subject = text[max(0, m.start() - 140): m.start()]
        named = []
        for w in _NAMED_RE.findall(subject):
            if w.lower() in _NAMED_SKIP or re.match(r"^\d", w) or w in named:
                continue
            named.append(w)
        if not named:
            continue
        earlier: Optional[str] = None
        for d in _DATE_RE.finditer(ctx):
            d_parsed = _parse_date(d.group(0))
            if not d_parsed or d_parsed >= claimed:
                continue
            # Scope the evidence window to the entry carrying the date: the
            # containing line, plus the body when the line is a block header.
            line_start = ctx.rfind("\n", 0, d.start()) + 1
            line_end = ctx.find("\n", d.end())
            line_end = len(ctx) if line_end < 0 else line_end
            window = ctx[line_start:line_end]
            if window.strip().startswith("--- ["):
                stop = ctx.find("\n--- [", d.end())
                nxt = _DATE_RE.search(ctx, d.end())
                if nxt:
                    stop = nxt.start() if stop < 0 else min(stop, nxt.start())
                window = ctx[line_start:stop if stop > 0 else line_end + 1200]
            elif window.lstrip().startswith("- ["):
                # Article-evidence entry: the date is on the entry's first
                # line, its passage continues until the next entry.
                stop = ctx.find("\n- [", d.end())
                window = ctx[line_start:stop if stop > 0 else line_end + 800]
            if any(re.search(rf"(?i)\b{re.escape(tok)}\b", window) for tok in named):
                earlier = d.group(0)
                break
        if earlier:
            risks.append({
                "claimed": m.group(1),
                "earlier": earlier,
                "named": named[:4],
                "sentence": sentence.strip(),
            })
    return risks


# ---------------------------------------------------------------------------
# LLM claim audit (citation precision / recall)
# ---------------------------------------------------------------------------

EXTRACT_PROMPT = """You are auditing a RAG chatbot reply for citation support.

Extract the ATOMIC FACTUAL claims the ANSWER makes - statements about events,
releases, numbers, dates, names, or quotes. Rules:
- One claim = one checkable fact. Split compound sentences.
- Resolve pronouns/abbreviations so each claim is self-contained (<=200 chars).
- SKIP pure opinion/analysis (the "My read on this" section) UNLESS it asserts
  a checkable fact. Skip rhetorical framing and questions.
- SKIP meta-statements about the context itself ("the context does not contain
  information about X", "the archive covers May to December", "I have no data
  on X"); refusals and coverage descriptions are not world claims.
- For each claim, copy the citation AS WRITTEN in the answer that attaches to
  it: a Markdown link "[label](url)" or a bracket cite "[Theme · Run YYYY-MM-DD]"
  / "[Theme · Month YYYY-MM]". If several attach, pick the primary one. If the
  claim has NO citation, set "citation": null.
- GOVERNING CITATION: when a claim sits inside an Evidence bullet headed by a
  "[Theme · Run ...]" / "[Theme · Month ...]" citation, THAT HEADER governs the
  whole bullet. Inline bare brackets inside the bullet prose are secondary
  source attributions, NOT the governing citation; prefer the header.
- At most {max_claims} claims; prefer the most specific (numbers/names/quotes).

Return ONE JSON object, no prose:
{{"claims": [{{"claim": "<text>", "citation": "<as written or null>"}}]}}

QUESTION:
{question}

ANSWER:
{answer}
"""

SUPPORT_PROMPT = """You are a strict citation-support judge for a RAG chatbot.

For each numbered CLAIM below, decide whether the CITED EVIDENCE supports it.
- "supported" = the cited evidence states or directly implies the claim
  (numbers, dates, names must match).
- "partial" = directionally right but a detail differs, or the evidence backs
  the fact but the claim drops the link to what was asked.
- "unsupported" = the cited evidence does not back the claim, or the citation
  does not resolve to anything the answer saw.
Judge ONLY against the CITED EVIDENCE shown with the claim; support elsewhere
in the context does not count.

Return ONE JSON object, no prose:
{{"verdicts": [{{"i": 1, "verdict": "supported", "reason": "<one clause>"}}]}}

QUESTION:
{question}

ANSWER:
{answer}

CLAIMS:
{claims_block}

CONTEXT (the full context the answer saw; use only to locate cited blocks):
{context}
"""


def _extract_json(text: str) -> Optional[Dict]:
    from core.evaluator import _extract_json as extract

    return extract(text)


def extract_claims(judge, question: str, answer: str) -> Optional[List[Dict]]:
    prompt = EXTRACT_PROMPT.format(
        max_claims=MAX_CLAIMS_PER_ANSWER,
        question=(question or "")[:2000],
        answer=(answer or "")[:12000],
    )
    try:
        resp = judge.generate(prompt, temperature=0.1, max_tokens=2400)
    except Exception as e:  # noqa: BLE001
        logger.warning("claim extraction failed: %s", e)
        return None
    parsed = _extract_json(resp or "")
    claims = (parsed or {}).get("claims")
    if not isinstance(claims, list):
        return None
    out = []
    for c in claims[:MAX_CLAIMS_PER_ANSWER]:
        if isinstance(c, dict) and str(c.get("claim", "")).strip():
            out.append({
                "claim": str(c["claim"])[:300],
                "citation": c.get("citation"),
            })
    return out


def _block_slice(context: str, theme: str, when: str, kind: str) -> str:
    marker = f"--- [{theme}] · {'Month' if kind == 'Month' else kind} {when}"
    i = context.find(marker)
    if i < 0:
        return ""
    end = len(context)
    j = context.find("\n--- [", i + len(marker))
    if j >= 0:
        end = j
    for stop in ("\n=== END WIKI CONTEXT ===", "\n=== ARTICLE EVIDENCE"):
        k = context.find(stop, i)
        if k >= 0:
            end = min(end, k)
    return context[i:end].strip()


def resolve_label(label: Optional[str], context: str) -> Optional[str]:
    """Best-effort evidence slice for a written citation; None if unresolved."""
    body = _label_body(label)
    if not body or is_generic_label(body) or is_date_only_label(body):
        return None
    ctx = context or ""
    parts = [p.strip() for p in body.split("·")]
    theme = parts[0] if len(parts) >= 2 else None
    kind_match = re.search(r"(Month|Run|Week|Day)\s+(20\d{2}-\d{2}(?:-\d{2})?)", body)
    if kind_match and theme:
        # A Tier-2/3 label names its block: if the block is absent, the
        # citation does not resolve.  Do not fall back to a bare date hit,
        # which would grab a milestone line in another block.
        return _block_slice(ctx, theme, kind_match.group(2), kind_match.group(1)) or None
    date_match = re.search(r"(20\d{2}-\d{2}(?:-\d{2})?)", body)
    source = None
    if len(parts) >= 3:
        source = parts[1]
    elif len(parts) == 2:
        source = parts[0]
    if date_match:
        wanted = date_match.group(1)
        source = source or ""
        # Prefer the exact article-evidence entry: "- [Theme · Source · Date]".
        if source:
            entry_re = re.compile(
                r"^- \[[^\]]*·\s*" + re.escape(source) + r"\s*·\s*"
                + re.escape(wanted) + r"\]",
                re.M,
            )
            entry = entry_re.search(ctx)
            if entry:
                stop = ctx.find("\n- [", entry.end())
                return ctx[entry.start():stop if stop > 0 else entry.end() + 1200]
        # Then a context block for that theme/date.
        if theme:
            kind = re.search(r"(Month|Run)\s+" + re.escape(wanted), body)
            if kind:
                block = _block_slice(ctx, theme, wanted, kind.group(1))
                if block:
                    return block
        # Last resort: a line carrying both the source and the date.
        source_tokens = _content_tokens(source)
        for line in ctx.split("\n"):
            if wanted in line and source_tokens and (
                source_tokens & set(_normalise_text(line).split())
            ):
                return line
        return None
    if source:
        tokens = _content_tokens(source)
        if not tokens:
            return None
        for m in re.finditer(re.escape(source.split("·")[0].strip()), ctx, re.I):
            return ctx[max(0, m.start() - 250): m.end() + 500]
    return None


def apply_inheritance(claims: List[Dict]) -> int:
    """Give an uncited claim the citation of a cited claim carrying its facts."""
    cited = [c for c in claims if c.get("citation")]
    inherited = 0
    for c in claims:
        if c.get("citation"):
            continue
        tokens = _content_tokens(c.get("claim", ""))
        if len(tokens) < 2:
            continue
        for donor in cited:
            donor_tokens = _content_tokens(donor.get("claim", ""))
            if not donor_tokens:
                continue
            if len(tokens & donor_tokens) / len(tokens) >= 0.6:
                c["citation"] = donor["citation"]
                c["inherited"] = True
                inherited += 1
                break
    return inherited


def judge_support(judge, question: str, answer: str, claims: List[Dict],
                  context: str) -> Optional[List[Dict]]:
    lines = []
    for i, c in enumerate(claims, 1):
        evidence = c.get("evidence")
        shown = evidence[:2000] if evidence else "(citation does not resolve to any evidence)"
        lines.append(
            f"{i}. CLAIM: {c['claim']}\n"
            f"   CITATION: {c.get('citation') or 'NONE'}\n"
            f"   CITED EVIDENCE:\n   {shown}"
        )
    prompt = SUPPORT_PROMPT.format(
        question=(question or "")[:2000],
        answer=(answer or "")[:8000],
        claims_block="\n\n".join(lines),
        context=(context or "")[:JUDGE_CONTEXT_CHARS],
    )
    try:
        resp = judge.generate(prompt, temperature=0.1, max_tokens=2000)
    except Exception as e:  # noqa: BLE001
        logger.warning("support judge failed: %s", e)
        return None
    parsed = _extract_json(resp or "")
    verdicts = (parsed or {}).get("verdicts")
    if not isinstance(verdicts, list):
        return None
    by_i = {
        int(v["i"]): v for v in verdicts
        if isinstance(v, dict) and str(v.get("i", "")).isdigit()
    }
    out = []
    for i, c in enumerate(claims, 1):
        v = by_i.get(i) or {}
        verdict = v.get("verdict", "")
        if verdict not in ("supported", "partial", "unsupported"):
            verdict = "unsupported"
        out.append({
            **c,
            "verdict": verdict,
            "reason": str(v.get("reason", ""))[:200],
        })
    return out


def audit_claim_citations(judge, row: Dict) -> Dict:
    """Extract claims, resolve each citation, judge support. None on failure."""
    answer = row.get("answer") or ""
    context = row.get("evidence") or ""
    claims = extract_claims(judge, row.get("question", ""), answer)
    if claims is None:
        return {"error": "extract_failed"}
    inherited = apply_inheritance(claims)
    cited = [c for c in claims if c.get("citation")]
    if not cited:
        return {
            "claims": claims, "cited": 0, "audited": 0,
            "supported": 0, "partial": 0, "unsupported": 0,
            "inherited": inherited,
        }
    for c in cited:
        c["evidence"] = resolve_label(c.get("citation"), context)
        c["resolved"] = bool(c["evidence"])
    judged = judge_support(
        judge, row.get("question", ""), answer, cited, context
    )
    if judged is None:
        return {"error": "support_failed"}
    for c in judged:
        if c.get("inherited"):
            pass
        reach = theme_reachability(
            c.get("citation") or "", c["claim"], context
        )
        c["theme_reachable"] = reach
    return {
        "claims": judged,
        "cited": len(cited),
        "audited": len(judged),
        "supported": sum(1 for c in judged if c["verdict"] == "supported"),
        "partial": sum(1 for c in judged if c["verdict"] == "partial"),
        "unsupported": sum(1 for c in judged if c["verdict"] == "unsupported"),
        "inherited": inherited,
    }


# ---------------------------------------------------------------------------
# Gate runner
# ---------------------------------------------------------------------------

def _rate(num: int, den: int) -> Optional[float]:
    return (num / den) if den else None


def run_gate(
    path: Optional[Path] = None,
    limit: int = 0,
    use_llm: bool = True,
    judge=None,
    interval: Optional[float] = None,
    audit_path: Optional[Path] = None,
) -> Dict:
    """Score the sheet and return the 11.3 metrics + gate verdict."""
    sheet = load_sheet(path or SHEET_PATH)
    if not sheet:
        raise FileNotFoundError(f"No answer sheet at {path or SHEET_PATH}")
    rows = [r for r in sheet.get("answers") or [] if r.get("answer")]
    if limit:
        rows = rows[:limit]
    pause = AUDIT_INTERVAL_SECONDS if interval is None else interval

    rows_out: List[Dict] = []
    unanswerable = [r for r in rows if str(r.get("id", "")).startswith("unanswerable-")]
    answerable = [r for r in rows if r not in unanswerable]

    # Deterministic passes
    malformed: List[Dict] = []
    placeholders: List[Dict] = []
    reachable_num = reachable_den = 0
    scope_flags: List[Dict] = []
    first_risks: List[Dict] = []
    refusals_correct = 0
    false_answers: List[str] = []
    false_refusals: List[str] = []
    for r in rows:
        answer = r.get("answer") or ""
        context = r.get("evidence") or ""
        links = analyse_links(answer, context)
        if links["malformed_urls"]:
            malformed.append({"id": r["id"], "urls": links["malformed_urls"]})
        if links["placeholders"]:
            placeholders.append({"id": r["id"], "labels": links["placeholders"]})
        if links["checks"]:
            reachable_num += sum(1 for c in links["checks"] if c["found"])
            reachable_den += len(links["checks"])
        scopes = corpus_scope_claims(answer, context)
        bad_scopes = [s for s in scopes if not s["ok"]]
        if bad_scopes:
            scope_flags.append({"id": r["id"], "claims": bad_scopes})
        risks = first_appearance_risks(answer, context)
        if risks:
            first_risks.append({"id": r["id"], "risks": risks})
        refused = is_refusal(answer)
        if r["id"].startswith("unanswerable-"):
            if refused:
                refusals_correct += 1
            else:
                false_answers.append(r["id"])
        elif refused:
            false_refusals.append(r["id"])

    refusal_accuracy = _rate(refusals_correct, len(unanswerable))
    label_validity = _rate(reachable_num, reachable_den)

    # LLM audit
    audit_rows: List[Dict] = []
    audited = supported = partial = unsupported = cited_total = claim_total = 0
    theme_mismatches: List[Dict] = []
    audit_errors: List[Dict] = []
    if use_llm:
        if judge is None:
            from core.evaluator import GatewayJudgeLLM

            judge = GatewayJudgeLLM("sage-answerability", model_key=AUDIT_JUDGE_MODEL)
        targets = rows[:MAX_AUDIT_ROWS] if MAX_AUDIT_ROWS else rows
        for i, r in enumerate(targets, 1):
            if i > 1 and pause:
                time.sleep(pause)
            res = audit_claim_citations(judge, r)
            if res.get("error"):
                audit_errors.append({"id": r["id"], "error": res["error"]})
                continue
            audit_rows.append({"id": r["id"], **res})
            claim_total += len(res.get("claims") or [])
            cited_total += res.get("cited", 0)
            audited += res.get("audited", 0)
            supported += res.get("supported", 0)
            partial += res.get("partial", 0)
            unsupported += res.get("unsupported", 0)
            for c in res.get("claims") or []:
                if c.get("theme_reachable") is False:
                    theme_mismatches.append({
                        "id": r["id"],
                        "claim": c["claim"][:140],
                        "label": (c.get("citation") or "")[:120],
                        "reason": c.get("reason", ""),
                    })

    citation_precision = _rate(supported, audited)
    citation_recall = _rate(cited_total, claim_total)
    precision_ok = (
        citation_precision is not None
        and citation_precision >= CITATION_PRECISION_MIN
        and audited >= MIN_AUDITED_CLAIMS
    )
    refusal_ok = (
        refusal_accuracy is not None
        and refusal_accuracy >= REFUSAL_ACCURACY_MIN
        and len(unanswerable) >= MIN_UNANSWERABLE_ROWS
    )
    # The citation-precision branch needs the LLM audit; deterministic-only
    # runs report refusal accuracy but cannot declare the gate.
    gate_complete = use_llm
    gate_passed = (precision_ok and refusal_ok) if use_llm else False
    result = {
        "ran": True,
        "set_id": SET_ID,
        "analyzed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "n_rows": len(rows),
        "n_unanswerable": len(unanswerable),
        "n_answerable": len(answerable),
        "llm_audit": use_llm,
        "judge_model": AUDIT_JUDGE_MODEL if use_llm else None,
        "citation_precision": citation_precision,
        "citation_recall": citation_recall,
        "claims_total": claim_total,
        "claims_cited": cited_total,
        "claims_audited": audited,
        "verdicts": {"supported": supported, "partial": partial, "unsupported": unsupported},
        "citation_precision_ok": precision_ok,
        "refusal_accuracy": refusal_accuracy,
        "refusal_accuracy_ok": refusal_ok,
        "refusals_correct": refusals_correct,
        "unanswerable_answered": false_answers,
        "answerable_refused": false_refusals,
        "label_validity_rate": label_validity,
        "malformed_urls": malformed,
        "placeholder_labels": placeholders,
        "scope_claims_flagged": scope_flags,
        "first_appearance_risks": first_risks,
        "theme_reachability_mismatches": theme_mismatches,
        "audit_errors": audit_errors,
        "audit_rows": audit_rows,
        "gate_complete": gate_complete,
        "gate_passed": gate_passed,
        "thresholds": {
            "citation_precision_min": CITATION_PRECISION_MIN,
            "refusal_accuracy_min": REFUSAL_ACCURACY_MIN,
            "min_audited_claims": MIN_AUDITED_CLAIMS,
            "min_unanswerable_rows": MIN_UNANSWERABLE_ROWS,
        },
        "pre_verdict": use_llm,
        "note": (
            "Citation precision is an LLM pre-verdict: spot-check "
            f"{audit_path or AUDIT_PATH} before treating it as settled."
            if use_llm else "Deterministic checks only; no citation audit."
        ),
    }
    if use_llm:
        _write_audit(result, audit_path or AUDIT_PATH)
    return result


def _write_audit(result: Dict, path: Path) -> None:
    lines = [
        "# Phase 11.3 answerability audit",
        "",
        f"Run: {result['analyzed_at']} · rows {result['n_rows']} "
        f"(unanswerable {result['n_unanswerable']})",
        "",
        "## Gate",
        "",
        f"- citation precision: {_fmt(result['citation_precision'])} "
        f"({result['claims_audited']} audited; gate >= "
        f"{CITATION_PRECISION_MIN})",
        f"- citation recall: {_fmt(result['citation_recall'])} "
        f"({result['claims_cited']}/{result['claims_total']} claims cited)",
        f"- refusal accuracy: {_fmt(result['refusal_accuracy'])} "
        f"({result['refusals_correct']}/{result['n_unanswerable']}; gate >= "
        f"{REFUSAL_ACCURACY_MIN})",
        f"- label validity: {_fmt(result['label_validity_rate'])}",
        f"- **GATE: {'PASSED' if result['gate_passed'] else 'NOT PASSED'}** "
        "(LLM pre-verdict; human spot check required)",
        "",
        "## Unsupported / partial claims",
        "",
    ]
    any_claim = False
    for row in result["audit_rows"]:
        for c in row.get("claims") or []:
            if c.get("verdict") in ("unsupported", "partial"):
                any_claim = True
                lines.append(
                    f"- `{row['id']}` **{c['verdict']}** — {c['claim'][:180]}"
                    f"  \n  label: {c.get('citation') or 'NONE'}  \n"
                    f"  reason: {c.get('reason') or '-'}"
                )
    if not any_claim:
        lines.append("- none")
    lines += ["", "## Deterministic flags", ""]
    lines.append(f"- malformed URLs: {len(result['malformed_urls'])}")
    lines.append(f"- placeholder labels: {len(result['placeholder_labels'])}")
    lines.append(f"- corpus-scope mismatches: {len(result['scope_claims_flagged'])}")
    lines.append(f"- first-appearance risks: {len(result['first_appearance_risks'])}")
    lines.append(
        f"- theme-reachability mismatches: "
        f"{len(result['theme_reachability_mismatches'])}"
    )
    lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def _fmt(value: Optional[float]) -> str:
    return "-" if value is None else f"{value:.3f}"


def print_summary(result: Dict) -> None:
    print("\nPhase 11.3 - answerability")
    print(f"  rows {result['n_rows']} | unanswerable {result['n_unanswerable']} "
          f"| answerable {result['n_answerable']}")
    print(f"  citation precision {_fmt(result['citation_precision'])} "
          f"({result['claims_audited']} audited) "
          f"-> {'PASS' if result['citation_precision_ok'] else 'FAIL'}")
    print(f"  citation recall    {_fmt(result['citation_recall'])} "
          f"({result['claims_cited']}/{result['claims_total']} cited)")
    print(f"  refusal accuracy   {_fmt(result['refusal_accuracy'])} "
          f"({result['refusals_correct']}/{result['n_unanswerable']}) "
          f"-> {'PASS' if result['refusal_accuracy_ok'] else 'FAIL'}")
    print(f"  label validity     {_fmt(result['label_validity_rate'])}")
    print(f"  flags: malformed {len(result['malformed_urls'])}, "
          f"placeholders {len(result['placeholder_labels'])}, "
          f"scope {len(result['scope_claims_flagged'])}, "
          f"first-appearance {len(result['first_appearance_risks'])}, "
          f"theme {len(result['theme_reachability_mismatches'])}")
    if not result.get("gate_complete", result.get("llm_audit")):
        print("GATE: INCOMPLETE (citation audit not run; deterministic checks only)")
    else:
        print(f"GATE: {'PASSED' if result['gate_passed'] else 'NOT PASSED'}"
              + (" (LLM pre-verdict - human spot check required)" if result["pre_verdict"] else ""))
    if result.get("audit_errors"):
        print(f"  audit errors: {len(result['audit_errors'])} (excluded)")


def snapshot(result: Dict) -> bool:
    try:
        from core.supabase_client import get_supabase_manager

        manager = get_supabase_manager()
        if manager and manager.is_available():
            return bool(manager.upsert_app_setting(RESULTS_KEY, result))
    except Exception as e:  # noqa: BLE001
        logger.debug("Failed to snapshot answerability result: %s", e)
    return False


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Phase 11.3 - citation precision/recall, link validity, refusal correctness"
    )
    parser.add_argument("--gate", action="store_true", help="run the gate")
    parser.add_argument("--no-llm", action="store_true", help="deterministic checks only")
    parser.add_argument("--limit", type=int, default=0, help="audit only the first N rows")
    parser.add_argument("--interval", type=float, default=None,
                        help=f"seconds between judge calls (default {AUDIT_INTERVAL_SECONDS})")
    parser.add_argument("--path", type=str, default=None, help="sheet path override")
    parser.add_argument("--audit", type=str, default=None, help="audit markdown path")
    parser.add_argument("--json", action="store_true", help="print the full JSON result")
    parser.add_argument("--out", type=str, default=None,
                        help="write the full JSON result to this path")
    args = parser.parse_args()

    result = run_gate(
        path=Path(args.path) if args.path else None,
        limit=args.limit,
        use_llm=not args.no_llm,
        interval=args.interval,
        audit_path=Path(args.audit) if args.audit else None,
    )
    print_summary(result)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"  result: {out}")
    if args.gate:
        ok = snapshot(result)
        print(f"  snapshot: {'written to app_settings' if ok else 'not written'}")
    if args.json:
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()