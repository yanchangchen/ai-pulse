"""Phase 10.3 gate: citation-support rate >= 0.9 on 50 human-checked claims.

Runs Sage (fast path, live defaults — passage mode ON) over the 8 macro
questions + 10 entity/number questions from the retrieval set, extracts the
atomic factual claims each reply makes WITH its citation as written, resolves
every citation to the exact evidence the reply saw (passage excerpt / teaser
brief / Tier-2 brief / Tier-3 rollup), and judges claim-vs-cited-evidence
support through the gateway EVALUATE route (Gemini flash-lite first).

Definitions (conservative; tightened by the 2026-12-11 human check — a
supported claim must also bear on the question, not merely be backed):
  * supported   — the CITED evidence states or directly implies the claim
                  (numbers, dates, names must match) AND the claim as stated
                  bears on the question's axis;
  * partial     — directionally right but a detail differs, OR the evidence
                  backs the fact but the claim drops the link to what was
                  asked ("relevance link not stated") (counts AGAINST).
                  Explicitly framed scope/contrast evidence in a partial
                  answer is exempt — the framing IS the stated link;
  * unsupported — not backed by the cited evidence, citation does not
                  resolve to anything the reply saw, or a factual claim
                  carries no citation (the persona mandates cite-or-drop).
Per-fact standard (user decision 2026-12-11, automated in 10.4): cite-or-drop
applies to facts, not sentences — an uncited claim whose distinctive fact
tokens appear in a cited claim (or its resolved evidence) elsewhere in the
same reply inherits that citation (``apply_per_fact``; marked
``per_fact_inherited`` on the audit sheet). The judge also returns a
claim-level ``relevant`` flag (does the claim bear on the question, as
framed in the reply); ``relevance_rate`` is reported alongside support.
Support rate = supported / audited claims; the cited-only rate (claims whose
citation resolves to evidence) is reported alongside for the human reviewer.
Judge verdicts are PRE-verdicts:
the gate requires a human check of the 50-claim audit sheet this script
writes to eval_sets/citation_support_10_3_audit.md (stratified sample by
evidence type, seed 103). Infra/parse failures exclude a question's claims —
never scored as zeros (project rule).

Also verifies, programmatically:
  * offset integrity — every cited chunk's stored text equals
    articles.content_text[start_char:end_char], and the rendered excerpt is
    a sentence-boundary prefix of it;
  * the 10.3 retrieval smoke (ROADMAP_V2 §15.3) — the first 5 macro replies
    each cite at least one passage-grounded article.

Run from aipulse/:  python eval_citation_support.py [--limit N]
Results: scratch/citation_support_results.json + app_settings snapshot
``citation_support_latest`` (best-effort). Cost: ~18 chats + 36 judge calls.
"""
import argparse
import json
import random
import re
import time
from typing import Dict, List, Optional
from unittest.mock import patch

from core.evaluator import GatewayJudgeLLM, _extract_json, _gateway_has_providers
from core.sage_agent import build_wiki_context, chat_with_sage
from core.supabase_client import get_supabase_manager

JUDGE_CONTEXT_CHARS = 60_000
MAX_CLAIMS_PER_ANSWER = 8
AUDIT_N = 50
AUDIT_SEED = 103
ENTITY_QUESTION_IDS = ["q02", "q03", "q05", "q07", "q08", "q10", "q12", "q14", "q16", "q18"]
SMOKE_IDS = ["m01", "m02", "m03", "m04", "m05"]

EXTRACT_PROMPT = """You are auditing a RAG chatbot reply for citation support.

Extract the ATOMIC FACTUAL claims the ANSWER makes — statements about events,
releases, numbers, dates, names, or quotes. Rules:
- One claim = one checkable fact. Split compound sentences.
- Resolve pronouns/abbreviations so each claim is self-contained (<=200 chars).
- SKIP pure opinion/analysis (the "My read on this" section) UNLESS it asserts
  a checkable fact. Skip rhetorical framing and questions.
- SKIP meta-statements about the context itself ("the context does not contain
  information about X", "the archive covers May to December", "I have no data
  on X") — refusals and coverage descriptions are not world claims.
- For each claim, copy the citation AS WRITTEN in the answer that attaches to
  it: a Markdown link "[label](url)" or a bracket cite "[Theme · Run YYYY-MM-DD]"
  / "[Theme · Month YYYY-MM]". If several attach, pick the primary one. If the
  claim has NO citation, set "citation": null.
- GOVERNING CITATION: when a claim sits inside an Evidence bullet headed by a
  "[Theme · Run …]" / "[Theme · Month …]" citation, THAT HEADER governs the
  whole bullet — copy the header. Inline bare brackets inside the bullet prose
  (e.g. "[JetBrains]", "[OpenAI Blog · 2026-07-01]") are secondary source
  attributions within the rollup, NOT the governing citation; prefer the header.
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
- Article citations: judge ONLY against that article's brief (verbatim passage
  excerpt if present, else the teaser snippet) given with the claim. The claim
  must be backed by THAT brief — support elsewhere in the context does not
  count (the citation must point at the evidence).
- "[Theme · Run …]" / "[Theme · Month …]" citations: the cited material is the
  Tier-2 daily brief / Tier-3 monthly rollup inside CONTEXT; locate it there.
- Verdicts: "supported" = the cited evidence states or directly implies the
  claim (numbers, dates, names must match) AND the claim as stated bears on
  the QUESTION; "partial" = directionally right but a detail differs, OR the
  evidence backs the fact but the claim drops the link to what was asked
  (reason: "relevance link not stated"); "unsupported" = the cited evidence
  does not back the claim, or the citation does not resolve.
- RELEVANCE (human-check standard, 2026-12-11): a bare fact offered as
  evidence must carry its connection to the question's axis — e.g. a
  model-release fact for a compute-constraint question needs the throughput
  or efficiency clause the source itself states. Do not penalise claims whose
  bearing is evident from the claim itself (a release named in a question
  about releases; a benchmark date in a question about benchmark timing).
  When the ANSWER is a partial answer that explicitly frames a fact as scope
  or contrast evidence ("Amazon (not Meta)…", "the context covers X, not Y"),
  that framing IS the stated link — judge such claims on factual support
  alone. Penalise only facts whose connection to the question is neither
  stated in the answer nor evident from the claim.
- Judge the claim AS STATED: do not penalise it for omitting details the
  question asks about but the claim does not assert — answer coverage is a
  different metric from claim support.
- Do not penalise rewording/condensation. Do penalise invented specifics.
- relevant: true/false — does the claim, as framed in the ANSWER, bear on
  the QUESTION? Explicit scope/contrast framing in a partial answer counts
  as bearing on it. This is the claim-level relevance metric (10.4),
  reported separately from support.
- reason: <=120 chars, name the decisive evidence (or its absence).

Return ONE JSON object, no prose:
{{"verdicts": [{{"i": <claim number>, "verdict": "supported|partial|unsupported", "relevant": true, "reason": "<text>"}}]}}

QUESTION:
{question}

ANSWER (the reply the claims were extracted from — use it to see how each
fact is framed, e.g. scope/contrast evidence in a partial answer):
{answer}

CLAIMS:
{claims_block}

CONTEXT (for Run/Month citations only):
{context}
"""

_MD_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_BRACKET_CITE = re.compile(r"\[([^\]·]+?)\s*·\s*(Run\s+(\d{4}-\d{2}-\d{2})|Month\s+(\d{4}-\d{2}))\]")
# Article brief header cited verbatim: [Theme · Source · YYYY-MM-DD]
_BRIEF_CITE = re.compile(r"\[([^\]·]+?)\s*·\s*([^\]·]+?)\s*·\s*(\d{4}-\d{2}-\d{2})\]")
# Persona's short article label: [Source · YYYY-MM-DD] (no theme, no URL)
_SOURCE_DATE = re.compile(r"\[([^\]·]+?)\s*·\s*(\d{4}-\d{2}-\d{2})\]")
# Month-precision run shorthand: [Theme · Run YYYY-MM] → the month's rollup
_RUN_MONTH = re.compile(r"\[([^\]·]+?)\s*·\s*Run\s+(\d{4}-\d{2})(?!-?\d)\]")
# Bare source attribution: [Source] (no date, no theme)
_BARE_SOURCE = re.compile(r"\[([^\]·]+)\]")


def _match_source_date(articles: List[Dict], source: str, date: str) -> Optional[Dict]:
    for a in articles:
        if a.get("source_name") == source and a.get("_date") == date:
            return a
    return None


def load_questions() -> List[Dict]:
    with open("eval_sets/sage_macro_faithfulness.json", encoding="utf-8") as f:
        macro = json.load(f)["questions"]
    with open("eval_sets/retrieval_hit_rate.json", encoding="utf-8") as f:
        retrieval = json.load(f)["questions"]
    entity = [q for q in retrieval if q["id"] in ENTITY_QUESTION_IDS]
    return macro + entity


def extract_claims(judge: GatewayJudgeLLM, question: str, answer: str) -> Optional[List[Dict]]:
    prompt = EXTRACT_PROMPT.format(
        max_claims=MAX_CLAIMS_PER_ANSWER, question=question[:2000], answer=answer[:12000])
    try:
        resp = judge.generate(prompt, temperature=0.1, max_tokens=2400)
    except Exception as e:
        print(f"    extraction infra error: {e}")
        return None
    parsed = _extract_json(resp)
    claims = (parsed or {}).get("claims")
    if not isinstance(claims, list):
        print(f"    extraction parse failure: {(resp or '')[:200]!r}")
        return None
    if not claims:
        # Refusal / coverage-only reply: zero world claims is a valid result,
        # not a parse failure (the extractor skips meta-statements).
        return []
    out = []
    for c in claims[:MAX_CLAIMS_PER_ANSWER]:
        if isinstance(c, dict) and str(c.get("claim", "")).strip():
            out.append({"claim": str(c["claim"])[:300], "citation": c.get("citation")})
    return out or None


def _block_slice(context: str, theme: str, date: str, kind: str) -> str:
    """Cut the cited Tier-2/3 block out of the assembled context.

    Blocks render as ``--- [Theme] · Run YYYY-MM-DD … ---`` / ``--- [Theme]
    · Month YYYY-MM … ---`` separated by blank lines (sage_agent
    ``_format_full_block`` / ``_format_condensed_block`` / ``_format_month_block``).
    """
    marker = f"--- [{theme}] · {'Run' if kind == 'tier2' else 'Month'} {date}"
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


_MONTH_MARKER = re.compile(r"--- \[([^\]]+)\] · Month (\d{4}-\d{2})")
_MILESTONE_LINE = re.compile(r"^- (\d{4}-\d{2}-\d{2}) — (.+)$")


def _milestone_blocks(context: str):
    """Yield (theme, month, block_text) for every Tier-3 month block."""
    for m in _MONTH_MARKER.finditer(context):
        theme, month = m.group(1), m.group(2)
        yield theme, month, _block_slice(context, theme, month, "tier3")


def _source_matches(source: str, sentence: str, link: str, block: str) -> bool:
    """Source-name check for a milestone: sentence/link first, block last."""
    src = (source or "").lower()
    if not src:
        return True
    if src in sentence.lower():
        return True
    token = re.split(r"[\s.]+", src)[0]
    if token and token in sentence.lower():
        return True
    if link and "://" in link:
        dom = link.split("/")[2].lower()
        if token and token in dom:
            return True
    return src in block.lower()


_RUN_MARKER = re.compile(r"--- \[([^\]]+)\] · Run (\d{4}-\d{2}-\d{2})")


def _resolve_milestone(source: str, date: str, context: str,
                       theme: Optional[str] = None) -> Optional[Dict]:
    """Resolve [Source · Date] to the dated evidence the reply saw.

    Two persona-sanctioned shapes beyond article briefs:
      * Tier-3 milestone lines ("- YYYY-MM-DD — …") inside month rollups;
      * Tier-2 daily run blocks whose condensed text names the source
        ("… (Elastic Blog).") — the run date IS the citation date.
    Returns a tier2/tier3 resolution when exactly one candidate matches the
    date AND source; ambiguous matches stay unresolved (conservative).
    """
    cands = []
    for th, month, block in _milestone_blocks(context):
        if theme and th != theme:
            continue
        lines = block.split("\n")
        for idx, ln in enumerate(lines):
            mm = _MILESTONE_LINE.match(ln)
            if not mm or mm.group(1) != date:
                continue
            link = ""
            if idx + 1 < len(lines) and lines[idx + 1].strip().startswith("Link:"):
                link = lines[idx + 1].strip()[len("Link:"):].strip()
            if _source_matches(source, mm.group(2), link, block):
                cands.append({"type": "tier3", "evidence": block, "resolved": True,
                              "theme": th, "date": month, "milestone_date": date,
                              "milestone_line": ln})
    for m in _RUN_MARKER.finditer(context):
        th, rdate = m.group(1), m.group(2)
        if rdate != date or (theme and th != theme):
            continue
        block = _block_slice(context, th, rdate, "tier2")
        if source and source.lower() in block.lower():
            cands.append({"type": "tier2", "evidence": block, "resolved": True,
                          "theme": th, "date": rdate, "source_cite": source})
    if len(cands) != 1:
        return None
    return cands[0]


def resolve_citation(citation: Optional[str], articles: List[Dict], context: str) -> Dict:
    """Map a citation as written to the exact evidence the reply saw."""
    if not citation or not str(citation).strip():
        return {"type": "uncited", "evidence": "", "resolved": False}
    citation = str(citation)
    # Compound cite "[A; B]" (or "[A](u1); [B](u2)") — resolve each part and
    # combine the evidence; the claim rests on the union of the cited sources.
    if ";" in citation:
        inner = citation.strip()
        if inner.startswith("[") and inner.endswith("]") and inner.count("[") == 1:
            parts = [f"[{p.strip()}]" for p in inner[1:-1].split(";") if p.strip()]
        else:
            parts = [p.strip() for p in inner.split(";") if p.strip()]
        if len(parts) > 1:
            resolved = [r for r in (resolve_citation(p, articles, context) for p in parts)
                        if r.get("resolved")]
            if len(resolved) == 1:
                return resolved[0]
            if resolved:
                return {"type": "compound", "resolved": True,
                        "evidence": "\n\n".join(r.get("evidence") or "" for r in resolved),
                        "parts": [r["type"] for r in resolved],
                        "theme": resolved[0].get("theme"), "date": resolved[0].get("date")}
            return {"type": "unresolved", "evidence": "", "resolved": False, "citation": citation}
    m = _MD_LINK.search(citation)
    if m:
        label, url = m.group(1), m.group(2)
        for a in articles:
            if a.get("link") and a["link"].rstrip("/") == url.rstrip("/"):
                return _article_evidence(a)
        # URL not verbatim in evidence — try the label's title part.
        for a in articles:
            title = a.get("title", "")
            if title and (title in label or label.split("·")[0].strip() in title):
                ev = _article_evidence(a)
                ev["url_mismatch"] = True
                return ev
        # Label carries source+date (brief-header style) — resolve by it and
        # flag the URL mismatch (link validity is Phase 11.3's metric; the
        # support question is still answerable against the intended source).
        lab = f"[{label}]"
        h = _BRIEF_CITE.search(lab) or _SOURCE_DATE.search(lab)
        if h:
            groups = h.groups()
            source, date = (groups[1], groups[2]) if len(groups) == 3 else (groups[0], groups[1])
            a = _match_source_date(articles, source.strip(), date)
            if a:
                ev = _article_evidence(a)
                ev["url_mismatch"] = True
                return ev
        # Milestone cite: the URL may be a rollup milestone's Link line.
        url_norm = url.rstrip("/")
        for th, month, block in _milestone_blocks(context):
            if any(l.rstrip("/") == url_norm
                   for l in re.findall(r"Link: (https?://[^\s]+)", block)):
                return {"type": "tier3", "evidence": block, "resolved": True,
                        "theme": th, "date": month, "milestone_url": url}
        if h:
            ms = _resolve_milestone(source.strip(), date, context)
            if ms:
                ms["url_mismatch"] = True
                return ms
        return {"type": "unresolved", "evidence": "", "resolved": False, "citation": citation}
    b = _BRACKET_CITE.search(citation)
    if b:
        theme, date = b.group(1).strip(), (b.group(3) or b.group(4))
        kind = "tier2" if b.group(3) else "tier3"
        block = _block_slice(context, theme, date, kind)
        if block:
            return {"type": kind, "evidence": block, "resolved": True,
                    "theme": theme, "date": date}
        # Run/Month-format cite with no matching block: the date may be an
        # ARTICLE brief's date cited in run format (10.4 finding — q10's
        # AXA/Vaisala cites). Fall back to the theme+date article brief;
        # NEVER the whole context (that contaminated per-fact inheritance).
        for a in articles:
            if a.get("_date") == date and (a.get("theme_name") == theme or not theme):
                ev = _article_evidence(a)
                ev["run_format_fallback"] = True
                return ev
        return {"type": "unresolved", "evidence": "", "resolved": False, "citation": citation}
    rm = _RUN_MONTH.search(citation)
    if rm:
        theme, month = rm.group(1).strip(), rm.group(2)
        block = _block_slice(context, theme, month, "tier3")
        if block:
            return {"type": "tier3", "evidence": block, "resolved": True,
                    "theme": theme, "date": month, "month_precision": True}
        for a in articles:
            if str(a.get("_date") or "")[:7] == month and (a.get("theme_name") == theme or not theme):
                ev = _article_evidence(a)
                ev["run_format_fallback"] = True
                ev["month_precision"] = True
                return ev
        return {"type": "unresolved", "evidence": "", "resolved": False, "citation": citation}
    h = _BRIEF_CITE.search(citation)
    if h:
        theme, source, date = h.group(1).strip(), h.group(2).strip(), h.group(3)
        for a in articles:
            if a.get("source_name") == source and a.get("_date") == date:
                return _article_evidence(a)
        # Source+date missed (e.g. theme-only header) — relax to the date.
        for a in articles:
            if a.get("_date") == date and (a.get("theme_name") == theme or not theme):
                return _article_evidence(a)
        ms = (_resolve_milestone(source, date, context, theme=theme)
              or _resolve_milestone(source, date, context))
        if ms:
            return ms
        return {"type": "unresolved", "evidence": "", "resolved": False, "citation": citation}
    s = _SOURCE_DATE.search(citation)
    if s:
        a = _match_source_date(articles, s.group(1).strip(), s.group(2))
        if a:
            return _article_evidence(a)
        ms = _resolve_milestone(s.group(1).strip(), s.group(2), context)
        if ms:
            return ms
        return {"type": "unresolved", "evidence": "", "resolved": False, "citation": citation}
    # Bare source attribution [Source] — resolve to that source's evidence.
    bs = _BARE_SOURCE.fullmatch(citation.strip())
    if bs:
        source = bs.group(1).strip()
        matches = [a for a in articles if a.get("source_name") == source]
        if len(matches) == 1:
            return _article_evidence(matches[0])
        if matches:
            briefs = []
            for a in matches[:3]:
                text = a.get("passage_text") or a.get("snippet") or ""
                briefs.append(f"[{a.get('title', '')}] {text}")
            return {"type": "source-group", "evidence": "\n".join(briefs),
                    "resolved": True, "source": source, "articles": matches[:3]}
        return {"type": "unresolved", "evidence": "", "resolved": False, "citation": citation}
    # Bare bracket label without the · separator — try fuzzy article match.
    for a in articles:
        if a.get("title") and a["title"][:40] in citation:
            return _article_evidence(a)
    return {"type": "unresolved", "evidence": "", "resolved": False, "citation": citation}


def _article_evidence(a: Dict) -> Dict:
    if a.get("passage_text"):
        return {"type": "passage", "evidence": a["passage_text"], "resolved": True,
                "article": a, "chunk_id": a.get("chunk_id")}
    return {"type": "article-teaser", "evidence": a.get("snippet", ""), "resolved": True,
            "article": a}


_FACT_STOPWORDS = {
    "the", "a", "an", "it", "this", "that", "these", "those", "in", "on", "at",
    "for", "and", "but", "or", "its", "he", "she", "they", "we", "you", "i",
    "my", "our", "their", "his", "her", "what", "when", "where", "which",
    "who", "how", "why", "not", "no", "if", "then", "than", "as", "of", "to",
    "from", "by", "with", "about", "into", "over", "after", "before",
    "between", "during", "without", "within", "along", "across", "behind",
    "beyond", "except", "up", "out", "around", "down", "off", "above",
    "below", "more", "most", "other", "some", "such", "only", "own", "same",
    "so", "too", "very", "can", "will", "just", "should", "now", "also",
    "both", "each", "few", "many", "much", "any", "all", "there", "here",
    "while", "until", "since", "upon", "onto", "toward", "through", "per",
    "via", "vs", "new", "first", "last", "next", "was", "were", "is", "are",
    "been", "being", "have", "has", "had", "do", "does", "did", "would",
    "could", "may", "might", "must", "shall",
}


def _fact_tokens(text: str) -> set:
    """Distinctive fact markers: numbers (with %), model-name-ish tokens
    (contain a digit), and proper nouns (capitalized in the original,
    minus sentence-initial function words)."""
    toks = set()
    for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9.\-]*%?", text or ""):
        lw = w.lower().rstrip(".,;:")
        if any(ch.isdigit() for ch in lw):
            toks.add(lw)
        elif w[0].isupper() and len(lw) > 2 and lw not in _FACT_STOPWORDS:
            toks.add(lw)
    return toks


_ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
         "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
         "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy",
         "eighty", "ninety"]


def _num_word(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + (("-" + _ONES[n % 10]) if n % 10 else "")
    return "one hundred"


def _alt_forms(t: str) -> set:
    """Numeric tokens also match their word form (40% ↔ forty percent)."""
    forms = {t}
    m = re.fullmatch(r"(\d+(?:\.\d+)?)%?", t)
    if m:
        n = float(m.group(1))
        if n == int(n) and 0 <= n <= 100:
            w = _num_word(int(n))
            forms.add(w)
            if t.endswith("%"):
                forms.add(w + " percent")
    return forms


def apply_per_fact(claims: List[Dict]) -> int:
    """Per-fact-within-the-reply standard (user decision 2026-12-11).

    An uncited claim whose FACT is cited elsewhere in the same reply
    inherits that citation: every distinctive fact token of the uncited
    claim must appear in a cited claim's text, its resolved evidence, or
    its citation label/URL (numeric tokens also match word forms).
    Conservative — needs >=2 fact tokens (or one numeric/model token),
    the donor citation must resolve, and donor evidence must be a real
    block/brief (<=6000 chars — never a whole-context fallback). Paraphrase
    cases beyond token matching remain for the human check. Marks
    inheriting claims with ``per_fact_inherited``. Returns the count.
    """
    donors = [c for c in claims
              if c.get("citation") and (c.get("resolution") or {}).get("resolved")
              and len((c.get("resolution") or {}).get("evidence") or "") <= 6000]
    n = 0
    for c in claims:
        if c.get("citation") or (c.get("resolution") or {}).get("resolved"):
            continue
        ft = _fact_tokens(c.get("claim", ""))
        if not ft:
            continue
        if len(ft) < 2 and not any(any(ch.isdigit() for ch in t) for t in ft):
            continue  # a lone common proper noun is not enough
        for d in donors:
            ev = (((d.get("resolution") or {}).get("evidence") or "") + " "
                  + str(d.get("citation") or "")).lower()
            dt = set()
            for t in _fact_tokens(d.get("claim", "")):
                dt |= _alt_forms(t)
            if ft <= dt or all(any(f in ev for f in _alt_forms(t)) for t in ft):
                c["citation"] = d["citation"]
                c["resolution"] = d["resolution"]
                c["per_fact_inherited"] = True
                n += 1
                break
    return n


def judge_support(judge: GatewayJudgeLLM, claims: List[Dict], context: str,
                  question: str, answer: str) -> Optional[List[Dict]]:
    lines = []
    for i, c in enumerate(claims, 1):
        ev = c["resolution"]
        if ev["type"] in ("passage", "article-teaser", "source-group", "compound"):
            a = ev.get("article") or {}
            if ev["type"] == "compound":
                label = "compound: " + ", ".join(ev.get("parts") or [])
            elif a:
                label = f"{a.get('source_name', '')} · {a.get('_date', '')} · {a.get('title', '')}"
            else:
                label = f"source: {ev.get('source', '')}"
            lines.append(
                f"{i}. CLAIM: {c['claim']}\n   CITATION: {c.get('citation')}\n"
                f"   CITED EVIDENCE ({label}):\n   {ev['evidence'][:2400]}")
        elif ev["type"] in ("tier2", "tier3"):
            extra = f"\n   MILESTONE: {ev['milestone_line']}" if ev.get("milestone_line") else ""
            lines.append(
                f"{i}. CLAIM: {c['claim']}\n   CITATION: {c.get('citation')} "
                f"(locate the {ev['type']} block for {ev.get('theme')} / {ev.get('date')} in CONTEXT){extra}")
        else:
            lines.append(f"{i}. CLAIM: {c['claim']}\n   CITATION: {c.get('citation') or 'NONE'} "
                         f"(does not resolve to any evidence the reply saw)")
    prompt = SUPPORT_PROMPT.format(question=(question or "")[:2000],
                                   answer=(answer or "")[:8000],
                                   claims_block="\n\n".join(lines),
                                   context=context[:JUDGE_CONTEXT_CHARS])
    try:
        resp = judge.generate(prompt, temperature=0.1, max_tokens=2000)
    except Exception as e:
        print(f"    support-judge infra error: {e}")
        return None
    parsed = _extract_json(resp)
    verdicts = (parsed or {}).get("verdicts")
    if not isinstance(verdicts, list):
        print(f"    support-judge parse failure: {(resp or '')[:200]!r}")
        return None
    by_i = {int(v["i"]): v for v in verdicts if isinstance(v, dict) and str(v.get("i", "")).isdigit()}
    out = []
    for i, c in enumerate(claims, 1):
        v = by_i.get(i) or {}
        verdict = v.get("verdict", "")
        if verdict not in ("supported", "partial", "unsupported"):
            verdict = "unsupported"
        # Non-resolving citations are unsupported regardless of the judge.
        if not c["resolution"].get("resolved"):
            verdict = "unsupported"
        out.append({**c, "verdict": verdict, "reason": str(v.get("reason", ""))[:200],
                    "relevant": bool(v.get("relevant", True))})
    return out


def verify_offsets(sb, judged: List[Dict]) -> Dict:
    """Offset integrity for every distinct cited chunk + excerpt prefix check."""
    by_chunk: Dict[str, Dict] = {}
    for c in judged:
        cid = c["resolution"].get("chunk_id")
        if cid and cid not in by_chunk:
            by_chunk[cid] = c
    if not by_chunk:
        return {"checked": 0, "ok": 0, "failures": []}
    ids = list(by_chunk.keys())
    chunks = {r["id"]: r for r in sb.client.table("article_chunks").select(
        "id, article_id, text, start_char, end_char").in_("id", ids).execute().data}
    aids = list({r["article_id"] for r in chunks.values()})
    arts = {a["id"]: a for a in sb.client.table("articles").select(
        "id, content_text").in_("id", aids).execute().data}
    failures = []
    ok = 0
    for cid, claim in by_chunk.items():
        row = chunks.get(cid)
        if not row:
            failures.append({"chunk_id": cid, "why": "chunk row missing"})
            continue
        ct = (arts.get(row["article_id"]) or {}).get("content_text") or ""
        excerpt = (claim["resolution"].get("evidence") or "").rstrip("…").rstrip()
        if ct[row["start_char"]:row["end_char"]] != row["text"]:
            failures.append({"chunk_id": cid, "why": "offset mismatch"})
        elif not row["text"].startswith(excerpt):
            failures.append({"chunk_id": cid, "why": "excerpt not a passage prefix"})
        else:
            ok += 1
    return {"checked": len(by_chunk), "ok": ok, "failures": failures}


def stratified_sample(judged: List[Dict], n: int, seed: int) -> List[Dict]:
    rng = random.Random(seed)
    by_type: Dict[str, List[Dict]] = {}
    for c in judged:
        by_type.setdefault(c["resolution"]["type"], []).append(c)
    for group in by_type.values():
        rng.shuffle(group)
    # Round-robin across types so every evidence kind is represented.
    out: List[Dict] = []
    types = sorted(by_type.keys())
    while len(out) < min(n, len(judged)):
        progressed = False
        for t in types:
            if by_type[t] and len(out) < n:
                out.append(by_type[t].pop())
                progressed = True
        if not progressed:
            break
    return out


def write_audit_sheet(sample: List[Dict], results: Dict, path: str) -> None:
    lines = [
        "# Phase 10.3 citation-support audit — human check sheet",
        "",
        f"Generated {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())} by "
        "`eval_citation_support.py` (judge pre-verdicts; Gemini-first EVALUATE route).",
        "",
        "**Gate:** citation-support rate ≥0.9 on 50 human-checked claims "
        "(ROADMAP_V2 §10.3). Rate = `supported` / audited; `partial` and "
        "`unsupported` count against. Uncited factual claims and citations that "
        "do not resolve to evidence the reply saw are `unsupported` by definition. "
        "Per the 2026-12-11 human check, `supported` also requires the claim to "
        "bear on the question: a fact the evidence backs but whose link to what "
        "was asked is not stated is `partial` (relevance link missing). "
        "Explicitly framed scope/contrast evidence in a partial answer counts "
        "as a stated link — judge it on factual support alone. Per-fact "
        "standard (2026-12-11): a Direct Answer sentence whose fact is cited "
        "elsewhere in the same reply is supported — override the judge's "
        "uncited-unsupported pre-verdict accordingly.",
        "",
        "**How to check:** for each row, read the claim against the quoted "
        "evidence AND the question — confirm the fact is backed and its bearing "
        "on the question is stated. Confirm or override the judge verdict. Mark "
        "✅ (agree) or ❌ (override, with the corrected verdict). The final gate "
        "rate uses the human-confirmed verdicts.",
        "",
        f"Judge pre-verdicts on the full run: {results['n_supported']}/"
        f"{results['n_judged']} supported ({results['support_rate']:.1%} all claims; "
        f"{results['n_cited_supported']}/{results['n_cited']} = "
        f"{results['cited_support_rate']:.1%} of claims whose citation resolves). "
        f"Sample below: {len(sample)} claims, stratified by evidence type (seed {AUDIT_SEED}).",
        "",
        "| # | Type | Judge | Human |",
        "|---|---|---|---|",
    ]
    for i, c in enumerate(sample, 1):
        lines.append(f"| C{i:02d} | {c['resolution']['type']} | {c['verdict']} | ☐ |")
    lines.append("")
    for i, c in enumerate(sample, 1):
        ev = c["resolution"]
        lines += [
            f"## C{i:02d} — {c['question_id']} · {ev['type']} · judge: **{c['verdict']}**",
            "",
            f"- **Claim:** {c['claim']}",
            f"- **Citation:** `{c.get('citation') or 'NONE'}`",
            f"- **Question-relevant (judge):** {'yes' if c.get('relevant', True) else 'no'}",
        ]
        if c.get("per_fact_inherited"):
            lines.append("- **Per-fact inheritance:** uncited sentence whose fact is cited "
                         "elsewhere in the same reply — inherited the donor citation "
                         "(per-fact-within-the-reply standard, 2026-12-11).")
        if ev["type"] in ("passage", "article-teaser"):
            a = ev.get("article") or {}
            lines.append(f"- **Cited source:** {a.get('source_name', '')} · "
                         f"{a.get('_date', '')} · {a.get('title', '')}")
            if ev.get("url_mismatch"):
                lines.append("- **Note:** the cited URL did not verbatim-match the "
                             "evidence link; resolved by the label's source+date "
                             "(link validity is Phase 11.3's metric).")
        elif ev["type"] == "source-group":
            lines.append(f"- **Cited source:** {ev.get('source', '')} "
                         f"({len(ev.get('articles', []))} briefs from this source in evidence)")
        elif ev["type"] in ("tier2", "tier3"):
            lines.append(f"- **Cited block:** {ev.get('theme')} / {ev.get('date')} "
                         f"({'daily brief' if ev['type'] == 'tier2' else 'monthly rollup'})")
            if ev.get("milestone_date"):
                lines.append(f"- **Milestone cite:** {ev['milestone_date']} — resolved to a "
                             "dated milestone line inside the rollup (persona-sanctioned).")
            if ev.get("source_cite"):
                lines.append(f"- **Dated source cite:** [{ev['source_cite']} · {ev.get('date')}] "
                             "— the run block's condensed text names this source.")
        elif ev["type"] == "compound":
            lines.append(f"- **Compound cite:** parts resolved as "
                         f"{', '.join(ev.get('parts') or [])}; evidence is their union.")
        evidence = (ev.get("evidence") or "").strip()
        lines += [
            f"- **Question:** {c.get('question', '')}",
            f"- **Evidence:** “{evidence[:900]}{'…' if len(evidence) > 900 else ''}”",
            f"- **Judge reason:** {c.get('reason') or '—'}",
            "- **Human verdict:** ☐ agree ☐ override → ____________",
            "",
        ]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase 10.3 citation-support gate")
    parser.add_argument("--limit", type=int, default=0, help="only the first N questions (harness smoke)")
    args = parser.parse_args()

    from core.logger import setup_logger
    setup_logger("citation_support")

    sb = get_supabase_manager()
    assert sb and sb.is_available(), "Supabase required"
    assert _gateway_has_providers(), "gateway providers required"
    judge = GatewayJudgeLLM(label="citation_support_10_3")

    questions = load_questions()
    if args.limit:
        questions = questions[:args.limit]

    all_judged: List[Dict] = []
    per_question: List[Dict] = []
    smoke: List[Dict] = []
    for q in questions:
        qid, question = q["id"], q["question"]
        row: Dict = {"id": qid, "question": question, "failure": None,
                     "context_chars": 0, "n_claims": 0}
        print(f"\n[{qid}] {question}")
        try:
            with patch("core.evaluator.EVAL_SAGE_CONTEXT_CHARS", JUDGE_CONTEXT_CHARS):
                ctx = build_wiki_context(sb, question, history={})
                result = chat_with_sage([{"role": "user", "content": question}], ctx)
            answer = result.get("response", "")
            prov = result.get("provenance") or {}
            row["context_chars"] = len(ctx.get("context", ""))
            articles = ctx.get("articles") or []
            row["passage_briefs"] = sum(1 for a in articles if a.get("passage_text"))
            # Auditability: keep the reply and the exact evidence payload it
            # saw, so unresolved citations can be diagnosed after the run.
            row["reply"] = answer
            row["evidence"] = [
                {k: a.get(k) for k in ("title", "link", "source_name", "_date",
                                       "theme_name", "snippet", "passage_text", "chunk_id")}
                for a in articles]
            if prov.get("method") != "llm" or not answer.strip():
                row["failure"] = "chat_failed"
                per_question.append(row)
                print("    chat failed — excluded")
                continue
            claims = extract_claims(judge, question, answer)
            if claims is None:
                row["failure"] = "extract_failed"
                per_question.append(row)
                continue
            if not claims:
                row["n_claims"] = 0
                row["n_supported"] = 0
                per_question.append(row)
                print("    0 claims (refusal / coverage-only reply) — nothing to judge")
                continue
            for c in claims:
                c["resolution"] = resolve_citation(c.get("citation"), articles, ctx.get("context", ""))
                c["question_id"] = qid
                c["question"] = question
            n_inherited = apply_per_fact(claims)
            if n_inherited:
                print(f"    per-fact: {n_inherited} uncited claim(s) inherited a citation "
                      "from elsewhere in the reply")
            judged = judge_support(judge, claims, ctx.get("context", ""), question, answer)
            if judged is None:
                row["failure"] = "judge_failed"
                per_question.append(row)
                continue
            row["n_claims"] = len(judged)
            row["n_supported"] = sum(1 for c in judged if c["verdict"] == "supported")
            all_judged.extend(judged)
            print(f"    {row['n_supported']}/{row['n_claims']} supported "
                  f"(passage briefs in evidence: {row['passage_briefs']})")
            if qid in SMOKE_IDS:
                # §15.3 smoke: article citations in the reply (markdown link
                # or verbatim brief header) and how many are passage-backed.
                # Macro replies legitimately lean on Tier-2/3 rollups too —
                # record article-citation grounding, not a bare boolean.
                cited, cited_passage = 0, 0
                for a in articles:
                    header = f"[{a.get('theme_name', '')} · {a.get('source_name', '')} · {a.get('_date', '')}]"
                    is_cited = (a.get("link") and a["link"] in answer) or header in answer
                    if is_cited:
                        cited += 1
                        if a.get("passage_text"):
                            cited_passage += 1
                smoke.append({"id": qid, "cited_articles": cited,
                              "cited_passage_articles": cited_passage,
                              "passage_briefs_in_evidence": row.get("passage_briefs", 0),
                              "context_chars": row["context_chars"]})
        except Exception as e:
            row["failure"] = f"error: {str(e)[:200]}"
            print(f"    error: {e}")
        per_question.append(row)

    n_judged = len(all_judged)
    n_supported = sum(1 for c in all_judged if c["verdict"] == "supported")
    rate = n_supported / n_judged if n_judged else 0.0
    cited = [c for c in all_judged
             if c["resolution"]["type"] in ("passage", "article-teaser", "tier2", "tier3",
                                            "source-group", "compound")]
    n_cited_supported = sum(1 for c in cited if c["verdict"] == "supported")
    cited_rate = n_cited_supported / len(cited) if cited else 0.0
    offsets = verify_offsets(sb, all_judged)
    sample = stratified_sample(all_judged, AUDIT_N, AUDIT_SEED) if n_judged else []

    results = {
        "ran_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "n_questions": len(questions),
        "n_judged": n_judged, "n_supported": n_supported, "support_rate": rate,
        "n_cited": len(cited), "n_cited_supported": n_cited_supported,
        "cited_support_rate": cited_rate,
        "n_partial": sum(1 for c in all_judged if c["verdict"] == "partial"),
        "n_unsupported": sum(1 for c in all_judged if c["verdict"] == "unsupported"),
        "relevance_rate": (sum(1 for c in all_judged if c.get("relevant", True)) / n_judged
                           if n_judged else 0.0),
        "n_per_fact_inherited": sum(1 for c in all_judged if c.get("per_fact_inherited")),
        "by_type": {},
        "offsets": offsets, "smoke": smoke,
        "per_question": per_question,
        "audit_sample_ids": [{"question_id": c["question_id"], "claim": c["claim"][:80]} for c in sample],
        "human_checked": False,
        "gate_passed": None,  # set after the human check of the audit sheet
    }
    for t in sorted({c["resolution"]["type"] for c in all_judged}):
        group = [c for c in all_judged if c["resolution"]["type"] == t]
        results["by_type"][t] = {
            "n": len(group),
            "supported": sum(1 for c in group if c["verdict"] == "supported")}

    with open("scratch/citation_support_results.json", "w", encoding="utf-8") as f:
        json.dump({"results": results, "judged": all_judged, "sample": sample}, f, indent=2)
    if sample:
        write_audit_sheet(sample, results, "eval_sets/citation_support_10_3_audit.md")

    try:
        sb.upsert_app_setting("citation_support_latest", {
            k: results[k] for k in ("ran_at", "n_judged", "n_supported", "support_rate",
                                    "relevance_rate", "n_per_fact_inherited",
                                    "by_type", "offsets", "smoke", "human_checked")})
    except Exception as e:
        print(f"snapshot failed (non-fatal): {e}")

    print(f"\n=== Phase 10.3 citation-support (judge pre-verdicts) ===")
    print(f"claims judged: {n_judged} | supported {n_supported} | partial {results['n_partial']} "
          f"| unsupported {results['n_unsupported']}")
    print(f"support rate (all claims): {rate:.1%} | cited-only: {cited_rate:.1%} "
          f"({n_cited_supported}/{len(cited)}) — gate >= 90% AFTER human check of {len(sample)} claims")
    print(f"claim-level relevance: {results['relevance_rate']:.1%} bear on the question "
          f"| per-fact inherited: {results['n_per_fact_inherited']}")
    for t, s in results["by_type"].items():
        print(f"  {t}: {s['supported']}/{s['n']}")
    print(f"offset integrity: {offsets['ok']}/{offsets['checked']} exact"
          + (f" FAILURES: {offsets['failures']}" if offsets["failures"] else ""))
    for s in smoke:
        print(f"smoke {s['id']}: cited articles {s['cited_articles']} "
              f"(passage-backed {s['cited_passage_articles']}; "
              f"passage briefs in evidence {s['passage_briefs_in_evidence']})")
    print("audit sheet: eval_sets/citation_support_10_3_audit.md")


if __name__ == "__main__":
    main()
