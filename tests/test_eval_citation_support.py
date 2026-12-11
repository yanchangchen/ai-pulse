"""Phase 10.4 — citation-harness upgrade tests (offline).

Covers: per-fact-within-the-reply inheritance (fact-token matching via
donor claim text OR resolved evidence), conservative guards, and the
claim-level relevance flag parsing.
"""
import json
from unittest.mock import MagicMock

from eval_citation_support import (
    _fact_tokens, apply_per_fact, judge_support, resolve_citation,
)


def _claim(text, citation=None, resolved=False, evidence=""):
    return {"claim": text, "citation": citation,
            "resolution": {"type": "passage" if resolved else "uncited",
                           "resolved": resolved, "evidence": evidence}}


# ---------------------------------------------------------------------------
# fact tokens
# ---------------------------------------------------------------------------

def test_fact_tokens_numbers_models_proper_nouns():
    ft = _fact_tokens("Qwen3.8-27B retained 93% of the teacher's score on Lao.")
    assert "qwen3.8-27b" in ft
    assert "93%" in ft
    assert "lao" in ft
    assert "teacher" not in ft  # common lowercase word
    assert "the" not in ft


def test_fact_tokens_empty():
    assert _fact_tokens("") == set()
    assert _fact_tokens("the model was released") == set()


# ---------------------------------------------------------------------------
# per-fact inheritance
# ---------------------------------------------------------------------------

def test_inherits_via_donor_claim_tokens():
    uncited = _claim("The language capability distilled from Kimi-K3.1-Pro into Qwen3.8-27B was Lao.")
    donor = _claim("A LoRA adapter trained on ~3,800 translations from Kimi-K3.1-Pro enabled Qwen3.8-27B to write Lao.",
                   citation="[Together AI Blog · 2026-11-26](https://x)", resolved=True,
                   evidence="The student writes Lao on every test sentence.")
    n = apply_per_fact([uncited, donor])
    assert n == 1
    assert uncited["per_fact_inherited"] is True
    assert uncited["citation"] == donor["citation"]
    assert uncited["resolution"]["resolved"] is True


def test_inherits_via_donor_evidence_text():
    uncited = _claim("Qwen3.8-27B retained 93% of the teacher's score on the Lao language task.")
    donor = _claim("A LoRA adapter trained on ~3,800 translations from Kimi-K3.1-Pro enabled Qwen3.8-27B to write Lao.",
                   citation="[Together AI Blog · 2026-11-26](https://x)", resolved=True,
                   evidence="The gap: Qwen3.8-27B answers in Thai when asked for Lao… "
                            "scores 44.3, which is 93% of the teacher's score")
    n = apply_per_fact([uncited, donor])
    assert n == 1
    assert uncited["per_fact_inherited"] is True


def test_no_inheritance_when_fact_absent():
    uncited = _claim("The White House demanded a classifier routing prompts to Opus 4.8.")
    donor = _claim("Anthropic added a new security measure.",
                   citation="[Wired AI · 2026-07-04]", resolved=True,
                   evidence="there were strings attached")
    assert apply_per_fact([uncited, donor]) == 0
    assert not uncited.get("per_fact_inherited")
    assert uncited["citation"] is None


def test_no_inheritance_from_unresolved_donor():
    uncited = _claim("Meta released Muse Glimmer with 30B parameters.")
    donor = _claim("Meta released Muse Glimmer, a 30B model.",
                   citation="[Ghost · 2026-01-01]", resolved=False)
    assert apply_per_fact([uncited, donor]) == 0


def test_lone_common_proper_noun_does_not_inherit():
    uncited = _claim("Meta announced something.")
    donor = _claim("Meta released Muse Glimmer, a 30B model.",
                   citation="[X · 2026-01-01]", resolved=True, evidence="30B")
    assert apply_per_fact([uncited, donor]) == 0


def test_lone_numeric_token_can_inherit():
    uncited = _claim("It scored 93%.")
    donor = _claim("The student scores 44.3.", citation="[X · 2026-01-01]",
                   resolved=True, evidence="which is 93% of the teacher's score")
    assert apply_per_fact([uncited, donor]) == 1


def test_cited_claims_untouched():
    cited = _claim("Meta released Muse Glimmer.", citation="[X · 2026-01-01]",
                   resolved=True, evidence="Muse Glimmer")
    other = _claim("Meta released Muse Glimmer.", citation="[Y · 2026-02-02]",
                   resolved=True, evidence="Muse Glimmer")
    assert apply_per_fact([cited, other]) == 0
    assert cited["citation"] == "[X · 2026-01-01]"


# ---------------------------------------------------------------------------
# run-format fallback (10.4 finding: article date cited in Run format)
# ---------------------------------------------------------------------------

def _brief(date="2026-10-22", theme="Hardware, Compute & LLMOps"):
    return {"_date": date, "theme_name": theme, "source_name": "NVIDIA AI Blog",
            "title": "Pioneers Across Europe Deploy Earth-2", "link": "https://x/p",
            "snippet": "AXA uses Earth-2 FourCastNet 3 for cyclone risk."}


def test_run_format_falls_back_to_article_brief():
    ctx = "wiki text mentioning Hardware, Compute & LLMOps and 2026-10-22, no block marker"
    r = resolve_citation("[Hardware, Compute & LLMOps · Run 2026-10-22]", [_brief()], ctx)
    assert r["resolved"] is True
    assert r["type"] == "article-teaser"
    assert r["run_format_fallback"] is True
    assert "AXA" in r["evidence"]


def test_run_format_no_block_no_brief_is_unresolved():
    ctx = "wiki text mentioning Hardware, Compute & LLMOps and 2026-10-22"
    r = resolve_citation("[Hardware, Compute & LLMOps · Run 2026-10-22]", [], ctx)
    assert r["resolved"] is False  # never the whole context


def test_run_month_format_falls_back_to_brief_in_month():
    ctx = "wiki text mentioning Theme X and 2026-07, no rollup block"
    r = resolve_citation("[Theme X · Run 2026-07]", [_brief(date="2026-07-15", theme="Theme X")], ctx)
    assert r["resolved"] is True
    assert r["run_format_fallback"] is True
    assert r["month_precision"] is True


# ---------------------------------------------------------------------------
# per-fact: number word forms, citation haystack, donor size guard
# ---------------------------------------------------------------------------

def test_inherits_numeric_word_form():
    uncited = _claim("40% of developers use it as part of their job.")
    donor = _claim("Forty percent of developers surveyed say they use it as part of their job.",
                   citation="[The Verge AI · 2026-11-12](https://x/gdc)", resolved=True,
                   evidence="Forty percent of developers surveyed say they use it as part of their job")
    assert apply_per_fact([uncited, donor]) == 1
    assert uncited["per_fact_inherited"] is True


def test_inherits_via_citation_url_tokens():
    uncited = _claim("40% of game developers use generative AI, per the GDC Festival of Gaming survey.")
    donor = _claim("Forty percent of developers surveyed use it as part of their job.",
                   citation="[The Verge AI · 2026-11-12](https://www.theverge.com/games/1032085/gdc-festival-of-gaming-annual-survey-ai-layoffs)",
                   resolved=True, evidence="Forty percent of developers surveyed say they use it")
    assert apply_per_fact([uncited, donor]) == 1


def test_oversized_donor_evidence_skipped():
    uncited = _claim("The University of Manchester uses NVIDIA Earth-2 for air pollution in the UK.")
    donor = _claim("AXA uses Earth-2 FourCastNet 3 for cyclone risk.",
                   citation="[T · Run 2026-10-22]", resolved=True,
                   evidence="Manchester NVIDIA Earth-2 UK " + "x" * 7000)
    assert apply_per_fact([uncited, donor]) == 0  # whole-context fallback guard


# ---------------------------------------------------------------------------
# relevance flag parsing
# ---------------------------------------------------------------------------

def _judge(resp):
    j = MagicMock()
    j.generate.return_value = resp
    return j


def test_judge_support_parses_relevant_flag():
    claims = [_claim("Fact A.", citation="[T · Run 2026-07-01]", resolved=True)]
    claims[0]["resolution"] = {"type": "tier2", "resolved": True, "theme": "T", "date": "2026-07-01"}
    resp = json.dumps({"verdicts": [{"i": 1, "verdict": "supported", "relevant": False,
                                     "reason": "backed but off-axis"}]})
    out = judge_support(_judge(resp), claims, "ctx", "question?", "answer")
    assert out[0]["verdict"] == "supported"
    assert out[0]["relevant"] is False


def test_judge_support_relevant_defaults_true():
    claims = [_claim("Fact A.", citation="[T · Run 2026-07-01]", resolved=True)]
    claims[0]["resolution"] = {"type": "tier2", "resolved": True, "theme": "T", "date": "2026-07-01"}
    resp = json.dumps({"verdicts": [{"i": 1, "verdict": "supported", "reason": "ok"}]})
    out = judge_support(_judge(resp), claims, "ctx", "question?", "answer")
    assert out[0]["relevant"] is True


def test_judge_support_unresolved_still_unsupported():
    claims = [_claim("Fact A.")]  # uncited, unresolved
    resp = json.dumps({"verdicts": [{"i": 1, "verdict": "supported", "relevant": True,
                                     "reason": "judge lenient"}]})
    out = judge_support(_judge(resp), claims, "ctx", "question?", "answer")
    assert out[0]["verdict"] == "unsupported"