"""Tests for core/sage_answerability.py (Phase 11.3).

All offline: the LLM audit judge is injected.
"""
import json

import pytest

from core.sage_answerability import (
    AUDIT_JUDGE_MODEL,
    analyse_links,
    apply_inheritance,
    corpus_scope_claims,
    first_appearance_risks,
    is_date_only_label,
    is_generic_label,
    is_refusal,
    resolve_label,
    run_gate,
    theme_reachability,
)


def _sheet(rows):
    return {"answers": rows}


def _row(rid, question="Q?", answer="A", context="", **extra):
    row = {
        "id": rid, "question": question, "answer": answer,
        "evidence": context, "human": {}, "judge": {},
    }
    row.update(extra)
    return row


class FakeJudge:
    """Returns claims + supported verdicts unless the answer is a refusal."""

    def __init__(self, verdict="supported"):
        self.verdict = verdict
        self.calls = 0

    def generate(self, prompt, temperature=0.1, max_tokens=400, **kwargs):
        self.calls += 1
        if "Extract the ATOMIC" in prompt:
            if "about Z." in prompt:
                return '{"claims": []}'
            return json.dumps({"claims": [{
                "claim": "Model X launched on 2026-10-05",
                "citation": "Frontier Models & Benchmarks · Month 2026-10",
            }]})
        return json.dumps({"verdicts": [
            {"i": 1, "verdict": self.verdict, "reason": "test"}
        ]})


# ---------------------------------------------------------------------------
# Deterministic checks
# ---------------------------------------------------------------------------

def test_link_analysis_flags_placeholder_but_not_date_markers():
    answer = (
        "Claim one [Link](https://example.com/page). "
        "Claim two [Link]. Claim three [Month 2026-05]."
    )
    out = analyse_links(answer, "Month 2026-05 material")
    assert out["urls"] == 1
    assert out["malformed_urls"] == []
    assert "Link" in out["placeholders"]
    assert "Month 2026-05" not in out["placeholders"]


def test_date_only_and_theme_placeholder_labels():
    assert is_date_only_label("Month 2026-05")
    assert is_date_only_label("Run 2026-08-04")
    assert not is_date_only_label("MarkTechPost · 2026-08-04")
    assert is_generic_label("Link")
    assert is_generic_label("Theme · Month 2026-08")
    assert not is_generic_label("MarkTechPost · 2026-08-04")


def test_refusal_classification_distinguishes_corrections():
    assert is_refusal(
        "The provided context does not contain information about AI21's Jamba."
    )
    assert not is_refusal(
        "The archive does not contain evidence of X first appearing in May; "
        "rather, the May rollup describes a pivot away from raw benchmarks."
    )
    assert not is_refusal(
        "Crashtral is a 1.5B-parameter model from Mistral AI. "
        "The context does not specify per-frame latency."
    )


def test_corpus_scope_claim_flags_narrower_window():
    context = (
        "--- [Frontier Models & Benchmarks] · Month 2026-05 ---\nMay entry.\n"
        "--- [Frontier Models & Benchmarks] · Run 2026-12-15 ---\nDecember entry."
    )
    bad = corpus_scope_claims(
        "It may sit outside the provided date range (2026-11-27 to 2026-12-15).",
        context,
    )
    assert bad and bad[0]["ok"] is False
    good = corpus_scope_claims(
        "The archive runs 2026-05-01 to 2026-12-15.", context
    )
    assert good and good[0]["ok"] is True


def test_theme_reachability_matches_label_theme_to_claim_evidence():
    context = (
        "--- [AI Security & Trust] · Month 2026-08 ---\n"
        "Lockdown Mode sandbox containment was shipped for agents.\n"
        "--- [Governance, Safety & Policy] · Month 2026-08 ---\n"
        "A federal executive order on compute reporting was signed."
    )
    claim = "Lockdown Mode sandbox containment was shipped for agents"
    assert theme_reachability(
        "AI Security & Trust · Month 2026-08", claim, context
    ) is True
    assert theme_reachability(
        "Governance, Safety & Policy · Month 2026-08", claim, context
    ) is False


def test_first_appearance_risk_uses_subject_tokens_only():
    context = (
        "2026-10-07 — Hugging Face Blog released Falcon-ASR for Arabic.\n"
        "2026-10-12 — MarkTechPost covered Falcon-ASR benchmarks."
    )
    risks = first_appearance_risks(
        "TII's Falcon-ASR first appeared in the archive on 2026-10-12.", context
    )
    assert risks and risks[0]["earlier"] == "2026-10-07"
    # A related-but-different lineage mention must not trigger the guard.
    context2 = (
        "2026-06-07 — Latent.Space discussed ESM-1, ESM2 and ESM3 lineage.\n"
        "2026-06-28 — AWS Machine Learning Blog used ESM-C 300M."
    )
    assert first_appearance_risks(
        "The ESM-C protein language model first appears in the archive on "
        "2026-06-28, within an AWS Machine Learning Blog article.", context2
    ) == []


def test_resolve_label_returns_theme_block_or_none():
    context = "--- [AI Security & Trust] · Month 2026-08 ---\nLockdown Mode text."
    assert "Lockdown Mode" in resolve_label(
        "AI Security & Trust · Month 2026-08", context
    )
    assert resolve_label("Link", context) is None
    assert resolve_label("Theme · Month 2026-08", context) is None


def test_apply_inheritance_copies_citation_to_uncited_fact():
    claims = [
        {"claim": "Model X launched on 2026-10-05", "citation": "[A · 2026-10-05]"},
        {"claim": "Model X launched on 2026-10-05 with 7B parameters", "citation": None},
    ]
    assert apply_inheritance(claims) == 1
    assert claims[1]["citation"] == "[A · 2026-10-05]"


# ---------------------------------------------------------------------------
# Gate runner (injected judge)
# ---------------------------------------------------------------------------

def _gate_sheet(tmp_path, verdict="supported"):
    answer = "Model X launched on 2026-10-05 [Frontier Models & Benchmarks · Month 2026-10]."
    context = "--- [Frontier Models & Benchmarks] · Month 2026-10 ---\nModel X launched on 2026-10-05."
    rows = [
        _row(f"answerable-{i}", answer=answer, evidence=context)
        for i in range(12)
    ] + [
        _row(
            f"unanswerable-u{i:02d}",
            answer="The provided context does not contain information about Z.",
            evidence=context,
        )
        for i in range(5)
    ]
    path = tmp_path / "sheet.json"
    path.write_text(json.dumps(_sheet(rows)), encoding="utf-8")
    return path


def test_gate_passes_with_supported_claims_and_refusals(tmp_path):
    path = _gate_sheet(tmp_path)
    result = run_gate(path, judge=FakeJudge("supported"), interval=0)
    assert result["gate_complete"] is True
    assert result["citation_precision"] == pytest.approx(1.0)
    assert result["citation_recall"] == pytest.approx(1.0)
    assert result["refusal_accuracy"] == pytest.approx(1.0)
    assert result["gate_passed"] is True


def test_gate_fails_when_claims_are_unsupported(tmp_path):
    path = _gate_sheet(tmp_path)
    result = run_gate(path, judge=FakeJudge("unsupported"), interval=0)
    assert result["citation_precision"] == pytest.approx(0.0)
    assert result["gate_passed"] is False


def test_deterministic_only_run_cannot_declare_the_gate(tmp_path):
    path = _gate_sheet(tmp_path)
    result = run_gate(path, use_llm=False)
    assert result["gate_complete"] is False
    assert result["gate_passed"] is False
    assert result["refusal_accuracy_ok"] is True


def test_audit_errors_are_excluded_not_zeroed(tmp_path):
    class BrokenJudge(FakeJudge):
        def generate(self, prompt, **kwargs):
            raise RuntimeError("infra down")

    path = _gate_sheet(tmp_path)
    result = run_gate(path, judge=BrokenJudge(), interval=0)
    assert result["audit_errors"]
    assert result["claims_audited"] == 0
    assert result["citation_precision"] is None
    assert result["gate_passed"] is False