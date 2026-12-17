"""Tests for core/sage_calibration.py (Phase 11.2 human calibration).

All offline: the judge and answer engines are injected/mocked.
"""
import csv
import json
from unittest.mock import MagicMock, patch

import pytest

from core.sage_calibration import (
    CALIBRATION_JUDGE_MODEL,
    CALIBRATION_PROMPT_VERSION,
    DIMENSIONS,
    KAPPA_MIN,
    MIN_SCORED_ANSWERS,
    SPEARMAN_MIN,
    _stratified_pick,
    analyze_sheet,
    evidence_excerpt,
    export_csv,
    generate_sheet,
    import_csv,
    load_sheet,
    overall_score,
    parse_judge_response,
    quadratic_weighted_kappa,
    rejudge_sheet,
    save_sheet,
    set_human_scores,
    spearman,
)


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------

def test_kappa_perfect_and_constant_agreement():
    scores = [1, 2, 3, 4, 5]
    assert quadratic_weighted_kappa(scores, scores) == pytest.approx(1.0)
    assert quadratic_weighted_kappa([3] * 6, [3] * 6) == pytest.approx(1.0)


def test_kappa_known_disagreement_value():
    human = [1, 1, 1, 5, 5]
    judge = [1, 1, 5, 5, 5]
    # Observed disagreement 1.0, expected disagreement 2.6 -> kappa 0.6154.
    assert quadratic_weighted_kappa(human, judge) == pytest.approx(0.6153846, abs=1e-6)


def test_kappa_ignores_none_and_empty():
    assert quadratic_weighted_kappa([None, None], [1, 2]) is None
    assert quadratic_weighted_kappa([1, None, 3], [1, 2, 3]) == pytest.approx(1.0)


def test_spearman_perfect_inverse_and_constant():
    assert spearman([1, 2, 3, 4], [1, 2, 3, 4]) == pytest.approx(1.0)
    assert spearman([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1.0)
    assert spearman([2, 2, 2], [1, 2, 3]) is None


def test_spearman_ties_are_ranked_on_average():
    rho = spearman([1, 1, 2, 2], [1, 2, 2, 2])
    assert rho is not None and -1.0 <= rho <= 1.0


def test_overall_score_rounds_half_up():
    assert overall_score({"support": 5, "specificity": 4,
                          "citation_validity": 4, "usefulness": 5}) == 5
    assert overall_score({"support": 3, "specificity": 3,
                          "citation_validity": 4, "usefulness": 4}) == 4
    assert overall_score({"support": 1, "specificity": 2,
                          "citation_validity": 2, "usefulness": 3}) == 2
    assert overall_score({"support": 1, "specificity": None,
                          "citation_validity": 2, "usefulness": 3}) is None


def test_overall_score_skips_na_citation_validity():
    # cite-v2: a label-free answer (correct refusal) has no citation score;
    # the mean runs over the remaining three dimensions.
    assert overall_score({"support": 5, "specificity": 4,
                          "citation_validity": None, "usefulness": 4}) == 4
    assert overall_score({"support": None, "specificity": 4,
                          "citation_validity": None, "usefulness": 4}) is None


# ---------------------------------------------------------------------------
# Judge parsing / evidence excerpt
# ---------------------------------------------------------------------------

def _judge_json(**overrides):
    payload = {"support": 4, "specificity": 3, "citation_validity": 5,
               "usefulness": 4, "rationale": "Specific and supported."}
    payload.update(overrides)
    return json.dumps(payload)


def test_parse_judge_response_valid_and_prose_wrapped():
    for text in (_judge_json(), "Here you go:\n" + _judge_json() + "\nDone."):
        scores, failure = parse_judge_response(text)
        assert failure is None
        assert scores["support"] == 4 and scores["usefulness"] == 4
        # citation_validity is added deterministically after parsing.
        assert scores["rationale"].startswith("Specific")


def test_parse_judge_response_missing_dimension_fails():
    payload = json.dumps({"support": 4, "specificity": 3,
                          "citation_validity": 5})
    scores, failure = parse_judge_response(payload)
    assert scores is None and failure == "parse_failure"


def test_parse_judge_response_out_of_range_fails():
    scores, failure = parse_judge_response(_judge_json(usefulness=6))
    assert scores is None and failure == "parse_failure"


def test_parse_judge_response_garbage_fails():
    assert parse_judge_response("not json") == (None, "parse_failure")


def test_parse_judge_response_does_not_require_citation_validity():
    payload = json.dumps({"support": 4, "specificity": 3,
                          "usefulness": 5, "rationale": "ok"})
    scores, failure = parse_judge_response(payload)
    assert failure is None
    assert "citation_validity" not in scores


def test_deterministic_citation_score():
    from core.sage_calibration import deterministic_citation_score

    # cite-v2: no labels is N/A, not a 2 (a correct refusal is not a
    # citation failure).
    score, stats = deterministic_citation_score("", "ctx")
    assert score is None and stats["na"] is True
    two = "[Alpha One 2026-01-01] [Beta Two 2026-02-02]"
    both = "Alpha One 2026-01-01 and Beta Two 2026-02-02"
    assert deterministic_citation_score(two, both)[0] == 5
    one = "Alpha One 2026-01-01 only"
    score, stats = deterministic_citation_score(two, one)
    assert score == 3 and stats == {"total": 2, "found": 1, "ratio": 0.5}
    assert deterministic_citation_score(two, "unrelated")[0] == 1
    # cite-v2: a single reachable label is a valid citation (v1 capped at 4).
    single = "[Alpha One 2026-01-01]"
    assert deterministic_citation_score(single, "Alpha One 2026-01-01")[0] == 5


def test_citation_check_ignores_date_only_markers():
    from core.sage_calibration import citation_check, deterministic_citation_score

    answer = ("[Milestone: 2026-05-20] and [Run 2026-08-04] bracket the claim "
              "[Alpha One 2026-01-01].")
    context = ("Milestones: 2026-05-20. Run 2026-08-04. Alpha One 2026-01-01.")
    checks = citation_check(answer, context)
    assert [c["citation"] for c in checks] == ["Alpha One 2026-01-01"]
    assert deterministic_citation_score(answer, context)[0] == 5


def test_score_calibration_answer_adds_deterministic_citation_score():
    from core.sage_calibration import score_calibration_answer

    scores, failure = score_calibration_answer(
        "Q", "[Alpha One 2026-01-01]", "Alpha One 2026-01-01",
        complete=lambda prompt: (_judge_json(), "model"),
    )
    assert failure is None
    assert scores["citation_validity"] == 5  # cite-v2: one label can score 5
    assert scores["citation_source"] == "deterministic"
    assert scores["citation_stats"]["total"] == 1


def test_gateway_complete_pins_the_calibration_model():
    from types import SimpleNamespace

    from core.sage_calibration import CALIBRATION_JUDGE_MODEL, _gateway_complete

    captured = []

    class _FakeGateway:
        async def execute(self, request):
            captured.append(request)
            return SimpleNamespace(
                result=_judge_json(),
                is_success=lambda: True,
                provenance=SimpleNamespace(method="llm", model=CALIBRATION_JUDGE_MODEL),
            )

    with patch("core.ai_gateway.gateway.get_gateway", return_value=_FakeGateway()):
        text, model = _gateway_complete("prompt")
    assert model == CALIBRATION_JUDGE_MODEL
    assert captured[0].preferred_model == CALIBRATION_JUDGE_MODEL
    assert captured[0].metadata["prompt_version"] == CALIBRATION_PROMPT_VERSION


def test_score_calibration_answer_failures_are_excluded_not_zeroed():
    from core.sage_calibration import score_calibration_answer

    assert score_calibration_answer("Q", "", "E") == (None, "empty_answer")

    def _boom(prompt):
        raise RuntimeError("judge down")

    assert score_calibration_answer("Q", "A", "E", complete=_boom) == (None, "infra_error")

    scores, failure = score_calibration_answer(
        "Q", "A", "E", complete=lambda prompt: ("not json", "model"),
    )
    assert scores is None and failure == "parse_failure"


def test_citation_check_marks_found_and_missing_labels():
    from core.sage_calibration import citation_check

    answer = (
        "Claim one [[Frontier Models & Benchmarks · Month 2026-05]; "
        "[Simon Willison · 2026-05-28](https://example.com/x)]. "
        "Claim two [Unknown Source · 2026-07-01]."
    )
    context = (
        "[Frontier Models & Benchmarks · Month 2026-05] something. "
        "[Simon Willison · 2026-05-28] more."
    )
    checks = citation_check(answer, context)
    by_label = {c["citation"]: c["found"] for c in checks}
    assert by_label["Frontier Models & Benchmarks · Month 2026-05"] is True
    assert by_label["Simon Willison · 2026-05-28"] is True
    assert by_label["Unknown Source · 2026-07-01"] is False
    assert citation_check("", context) == []


def test_evidence_excerpt_keeps_short_text_and_tail_of_long_text():
    assert evidence_excerpt("short", max_chars=100) == "short"
    long = "x" * 500
    excerpt = evidence_excerpt(long, max_chars=100)
    assert excerpt.endswith("x" * 100)
    assert excerpt.startswith("[...context truncated")


# ---------------------------------------------------------------------------
# Sampling / sheet construction
# ---------------------------------------------------------------------------

def test_plan_items_is_60_with_unanswerables():
    from core.sage_calibration import plan_items

    plan = plan_items()
    assert len(plan) == 60
    strata = [p["stratum"] for p in plan]
    assert strata.count("unanswerable") == 10
    assert strata.count("macro") == 16
    assert len({p["id"] for p in plan}) == 60


def test_stratified_pick_is_evenly_spaced_and_capped():
    rows = [{"id": i} for i in range(10)]
    picked = _stratified_pick(rows, 4)
    assert [r["id"] for r in picked] == [0, 3, 6, 9]
    assert _stratified_pick(rows, 20) == rows


def _sheet(n=30, human_shift=0, judge_failure_every=0):
    answers = []
    for i in range(n):
        human = {d: 3 for d in DIMENSIONS}
        judge = {d: 3 + human_shift for d in DIMENSIONS}
        judge["model"] = CALIBRATION_JUDGE_MODEL
        judge["prompt_version"] = CALIBRATION_PROMPT_VERSION
        if judge_failure_every and i % judge_failure_every == 0:
            judge = None
        answers.append({
            "id": f"q{i}", "question": f"Q{i}", "answer": "A",
            "evidence": "E", "judge": judge,
            "judge_failure": None if judge else "infra_error",
            "human": human | {"notes": ""},
        })
    return {"answers": answers}


def test_analyze_sheet_perfect_agreement_passes_gate():
    result = analyze_sheet(_sheet(30))
    assert result["n_scored"] == 30
    assert result["overall"]["kappa"] == pytest.approx(1.0)
    assert result["gate_passed"] is True
    assert result["revise_rubric"] is False


def test_analyze_sheet_insufficient_scores_fails_gate():
    result = analyze_sheet(_sheet(MIN_SCORED_ANSWERS - 1))
    assert result["enough_scores"] is False
    assert result["gate_passed"] is False


def test_analyze_sheet_disagreement_fails_gate():
    # Constant human 1 vs constant judge 5: kappa 0, Spearman undefined.
    sheet = _sheet(30)
    for a in sheet["answers"]:
        a["human"] = {d: 1 for d in DIMENSIONS}
        a["judge"] = {d: 5 for d in DIMENSIONS}
    result = analyze_sheet(sheet)
    assert result["overall"]["kappa"] == pytest.approx(0.0)
    assert result["overall"]["spearman"] is None
    assert result["gate_passed"] is False
    assert result["revise_rubric"] is True


def test_analyze_sheet_excludes_unscored_and_judge_failures():
    sheet = _sheet(10)
    for a in sheet["answers"][:3]:
        a["human"] = {d: None for d in DIMENSIONS}
    sheet["answers"][3]["judge"] = None
    sheet["answers"][3]["judge_failure"] = "infra_error"
    result = analyze_sheet(sheet)
    assert result["n_scored"] == 6
    assert result["n_judge_failures"] == 1
    assert result["n_total"] == 10


# ---------------------------------------------------------------------------
# Sheet I/O / human scoring / CSV
# ---------------------------------------------------------------------------

def test_analyze_does_not_snapshot_before_any_human_scores(tmp_path):
    from core.sage_calibration import analyze

    path = tmp_path / "sheet.json"
    sheet = _sheet(2)
    for answer in sheet["answers"]:
        answer["human"] = {d: None for d in DIMENSIONS} | {"notes": ""}
    save_sheet(sheet, path)
    manager = _manager()
    with patch("core.supabase_client.get_supabase_manager", return_value=manager):
        result = analyze(path)
    assert result["n_scored"] == 0
    manager.upsert_app_setting.assert_not_called()


def test_analyze_sheet_reports_anchor_and_human_validation():
    sheet = _sheet(MIN_SCORED_ANSWERS)
    assert analyze_sheet(sheet)["human_validated"] is True  # legacy: no anchor
    sheet["anchor"] = {"type": "human"}
    assert analyze_sheet(sheet)["human_validated"] is True
    sheet["anchor"] = {"type": "llm_first_pass"}
    result = analyze_sheet(sheet)
    assert result["human_validated"] is False
    assert result["anchor"]["type"] == "llm_first_pass"


def test_analyze_suppresses_snapshot_for_non_human_anchor(tmp_path):
    from core.sage_calibration import analyze

    path = tmp_path / "sheet.json"
    sheet = _sheet(MIN_SCORED_ANSWERS)
    sheet["anchor"] = {"type": "llm_first_pass"}
    save_sheet(sheet, path)
    manager = _manager()
    with patch("core.supabase_client.get_supabase_manager", return_value=manager):
        result = analyze(path)
    manager.upsert_app_setting.assert_not_called()
    assert result["snapshot_suppressed"] is True


def test_analyze_snapshots_human_validated_run(tmp_path):
    from core.sage_calibration import analyze

    path = tmp_path / "sheet.json"
    sheet = _sheet(MIN_SCORED_ANSWERS)
    sheet["anchor"] = {"type": "human"}
    save_sheet(sheet, path)
    manager = _manager()
    with patch("core.supabase_client.get_supabase_manager", return_value=manager):
        result = analyze(path)
    manager.upsert_app_setting.assert_called_once()
    assert "snapshot_suppressed" not in result


def test_analyze_sheet_gate_uses_reader_verified_basis():
    """Mixed sheet: the gate is computed on reader rows only.

    The 10 LLM-anchored rows would agree perfectly and inflate the gate;
    the 30 reader rows carry a constant judge-vs-reader offset (kappa 0).
    """
    sheet = _sheet(40)
    reader_ids = [a["id"] for a in sheet["answers"][:30]]
    sheet["anchor"] = {"type": "llm_first_pass", "reader_verified_rows": reader_ids}
    for a in sheet["answers"][:30]:
        a["human"] = {d: 3 for d in DIMENSIONS}
        a["judge"] = {d: 4 for d in DIMENSIONS}
    result = analyze_sheet(sheet)
    assert result["gate_basis"] == "reader_verified_rows"
    assert result["n_basis"] == 30
    assert result["n_scored"] == 30
    assert result["overall"]["kappa"] == pytest.approx(0.0)
    assert result["human_validated"] is True


def test_analyze_sheet_reader_basis_below_minimum_is_not_validated():
    sheet = _sheet(40)
    reader_ids = [a["id"] for a in sheet["answers"][: MIN_SCORED_ANSWERS - 1]]
    sheet["anchor"] = {"type": "llm_first_pass", "reader_verified_rows": reader_ids}
    result = analyze_sheet(sheet)
    assert result["gate_basis"] == "reader_verified_rows"
    assert result["n_basis"] == MIN_SCORED_ANSWERS - 1
    assert result["enough_scores"] is False
    assert result["human_validated"] is False


def test_analyze_snapshots_reader_verified_gate(tmp_path):
    from core.sage_calibration import analyze

    path = tmp_path / "sheet.json"
    sheet = _sheet(MIN_SCORED_ANSWERS + 5)
    reader_ids = [a["id"] for a in sheet["answers"][:MIN_SCORED_ANSWERS]]
    sheet["anchor"] = {"type": "llm_first_pass", "reader_verified_rows": reader_ids}
    save_sheet(sheet, path)
    manager = _manager()
    with patch("core.supabase_client.get_supabase_manager", return_value=manager):
        result = analyze(path)
    manager.upsert_app_setting.assert_called_once()
    assert result["gate_basis"] == "reader_verified_rows"
    assert "snapshot_suppressed" not in result


def test_set_human_scores_updates_only_the_target(tmp_path):
    sheet = _sheet(2)
    assert set_human_scores(sheet, "q0", [5, 4, 4, 5], "clear") is True
    assert sheet["answers"][0]["human"]["support"] == 5
    assert sheet["answers"][0]["human"]["notes"] == "clear"
    assert sheet["answers"][1]["human"]["support"] == 3
    assert set_human_scores(sheet, "missing", [1, 1, 1, 1]) is False
    with pytest.raises(ValueError):
        set_human_scores(sheet, "q0", [5, 4, 4])
    with pytest.raises(ValueError):
        set_human_scores(sheet, "q0", [5, 4, 4, 9])


def test_set_human_scores_allows_citation_na_only():
    sheet = _sheet(1)
    assert set_human_scores(sheet, "q0", [5, 4, None, 4]) is True
    assert sheet["answers"][0]["human"]["citation_validity"] is None
    with pytest.raises(ValueError):
        set_human_scores(sheet, "q0", [None, 4, 4, 4])


def test_csv_import_treats_blank_citation_as_na(tmp_path):
    sheet_path = tmp_path / "sheet.json"
    csv_path = tmp_path / "scores.csv"
    sheet = _sheet(1)
    for answer in sheet["answers"]:
        answer["human"] = {d: None for d in DIMENSIONS} | {"notes": ""}
    save_sheet(sheet, sheet_path)
    export_csv(path=sheet_path, csv_path=csv_path)
    with open(csv_path, "r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    rows[0].update({"human_support": "5", "human_specificity": "4",
                    "human_usefulness": "4"})  # citation left blank = N/A
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    merged = import_csv(path=sheet_path, csv_path=csv_path)
    assert merged["updated"] == 1
    human = load_sheet(sheet_path)["answers"][0]["human"]
    assert human["support"] == 5
    assert human["citation_validity"] is None


def test_save_and_load_sheet_round_trip(tmp_path):
    path = tmp_path / "sheet.json"
    sheet = _sheet(2)
    save_sheet(sheet, path)
    loaded = load_sheet(path)
    assert loaded["answers"][0]["id"] == "q0"
    assert load_sheet(tmp_path / "missing.json") is None


def test_csv_export_import_round_trip(tmp_path):
    sheet_path = tmp_path / "sheet.json"
    csv_path = tmp_path / "scores.csv"
    sheet = _sheet(2)
    for answer in sheet["answers"]:
        answer["human"] = {d: None for d in DIMENSIONS} | {"notes": ""}
    save_sheet(sheet, sheet_path)
    export_csv(path=sheet_path, csv_path=csv_path)

    with open(csv_path, "r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["human_support"] == ""
    rows[0].update({
        "human_support": "5", "human_specificity": "4",
        "human_citation_validity": "4", "human_usefulness": "5",
        "human_notes": "good",
    })
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)

    merged = import_csv(path=sheet_path, csv_path=csv_path)
    assert merged["updated"] == 1
    loaded = load_sheet(sheet_path)
    assert loaded["answers"][0]["human"]["support"] == 5
    assert loaded["answers"][0]["human"]["notes"] == "good"
    assert loaded["answers"][1]["human"]["support"] is None


# ---------------------------------------------------------------------------
# Generation / rejudge (mocked engines)
# ---------------------------------------------------------------------------

def _manager():
    m = MagicMock()
    m.is_available.return_value = True
    return m


def test_generate_sheet_writes_schema_with_null_human_scores(tmp_path):
    path = tmp_path / "sheet.json"
    plan_item = {
        "id": "macro-t3-m01", "set": "sage_macro_faithfulness",
        "arm": "tier3", "stratum": "macro",
        "question_obj": {"id": "m01", "question": "Question?", "expected_months": []},
    }
    judge = {d: 4 for d in DIMENSIONS}
    judge["model"] = "gemini-3.5-flash-lite"
    judge["prompt_version"] = CALIBRATION_PROMPT_VERSION
    with patch("core.sage_calibration.plan_items", return_value=[plan_item]), \
         patch("core.supabase_client.get_supabase_manager", return_value=_manager()), \
         patch("core.evaluator._gateway_has_providers", return_value=True), \
         patch("core.sage_eval.run_sage_question", return_value={
             "answer_text": "An answer.", "context_text": "E" * 200,
             "failure": None,
         }), \
         patch("core.sage_calibration.score_calibration_answer",
               return_value=(judge, None)):
        sheet = generate_sheet(path=path)

    assert sheet["id"] == "sage-human-calibration"
    assert sheet["questions"][0]["id"] == "macro-t3-m01"
    answer = sheet["answers"][0]
    assert answer["answer"] == "An answer."
    assert answer["judge"]["support"] == 4
    assert "evidence_excerpt" in answer and "citation_check" in answer
    assert all(answer["human"][d] is None for d in DIMENSIONS)
    assert load_sheet(path) is not None


def test_generate_sheet_refuses_to_overwrite_human_scores(tmp_path):
    path = tmp_path / "sheet.json"
    sheet = _sheet(1)
    save_sheet(sheet, path)
    with pytest.raises(ValueError):
        generate_sheet(force=True, path=path)


def test_fill_failures_replaces_only_failed_rows(tmp_path):
    from core.sage_calibration import fill_failures

    path = tmp_path / "sheet.json"
    sheet = _sheet(2)
    sheet["answers"][0]["generation_failure"] = "chat_failed"
    sheet["answers"][0]["answer"] = ""
    sheet["answers"][0]["human"]["support"] = 5
    save_sheet(sheet, path)

    fresh = {
        "id": "q0", "question": "Q0", "answer": "New answer", "evidence": "E",
        "evidence_excerpt": "E", "citation_check": [],
        "context_chars": 1, "generation_failure": None,
        "judge": {d: 4 for d in DIMENSIONS}, "judge_failure": None,
        "human": {d: None for d in DIMENSIONS} | {"notes": ""},
    }
    plan = [
        {"id": "q0", "question_obj": {"id": "q0", "question": "Q0"}},
        {"id": "q1", "question_obj": {"id": "q1", "question": "Q1"}},
    ]
    with patch("core.sage_calibration.plan_items", return_value=plan), \
         patch("core.supabase_client.get_supabase_manager", return_value=_manager()), \
         patch("core.evaluator._gateway_has_providers", return_value=True), \
         patch("core.sage_calibration._generate_answer_item", return_value=fresh):
        result = fill_failures(path=path)
    assert result["filled"] == 1
    loaded = load_sheet(path)
    assert loaded["answers"][0]["answer"] == "New answer"
    assert loaded["answers"][0]["human"]["support"] == 5
    assert loaded["answers"][1]["answer"] == "A"


def test_fill_failures_adds_missing_plan_items(tmp_path):
    from core.sage_calibration import fill_failures

    path = tmp_path / "sheet.json"
    save_sheet(_sheet(1), path)
    fresh = {
        "id": "q1", "question": "Q1", "answer": "New", "evidence": "E",
        "evidence_excerpt": "E", "citation_check": [], "context_chars": 1,
        "generation_failure": None, "judge": None, "judge_failure": None,
        "human": {d: None for d in DIMENSIONS} | {"notes": ""},
    }
    plan = [
        {"id": "q0", "question_obj": {"id": "q0", "question": "Q0"}},
        {"id": "q1", "question_obj": {"id": "q1", "question": "Q1"}},
    ]
    with patch("core.sage_calibration.plan_items", return_value=plan), \
         patch("core.supabase_client.get_supabase_manager", return_value=_manager()), \
         patch("core.evaluator._gateway_has_providers", return_value=True), \
         patch("core.sage_calibration._generate_answer_item", return_value=fresh):
        result = fill_failures(path=path)
    assert result["added"] == 1 and result["filled"] == 0
    assert len(load_sheet(path)["answers"]) == 2


def test_rejudge_preserves_human_scores(tmp_path):
    path = tmp_path / "sheet.json"
    sheet = _sheet(2)
    sheet["answers"][0]["human"]["support"] = 5
    for answer in sheet["answers"]:
        answer["judge"]["prompt_version"] = "11.2-v0"
    save_sheet(sheet, path)
    new_judge = {d: 5 for d in DIMENSIONS}
    new_judge["model"] = "gemini-3.5-flash-lite"
    new_judge["prompt_version"] = CALIBRATION_PROMPT_VERSION
    with patch("core.sage_calibration.score_calibration_answer",
               return_value=(new_judge, None)):
        rejudge_sheet(path, interval=0)
    loaded = load_sheet(path)
    assert loaded["answers"][0]["human"]["support"] == 5
    assert loaded["answers"][0]["judge"]["support"] == 5
    assert loaded["judge"]["prompt_version"] == CALIBRATION_PROMPT_VERSION
    assert loaded["answers"][0]["judge"]["prompt_version"] == CALIBRATION_PROMPT_VERSION


def test_rejudge_skips_current_version_and_preserves_score_on_failure(tmp_path):
    path = tmp_path / "sheet.json"
    sheet = _sheet(2)
    save_sheet(sheet, path)
    with patch("core.sage_calibration.score_calibration_answer") as judge:
        rejudge_sheet(path, interval=0)  # both rows already at the current prompt version
    judge.assert_not_called()

    sheet["answers"][0]["judge"]["prompt_version"] = "11.2-v0"
    save_sheet(sheet, path)
    with patch("core.sage_calibration.score_calibration_answer",
               return_value=(None, "infra_error")):
        rejudge_sheet(path, interval=0)
    loaded = load_sheet(path)
    assert loaded["answers"][0]["judge"]["support"] == 3
    assert loaded["answers"][0]["judge_failure"] == "infra_error"


def test_rejudge_reruns_when_judge_model_changes(tmp_path):
    """A model swap invalidates rows even at the same prompt version."""
    path = tmp_path / "sheet.json"
    sheet = _sheet(2)
    sheet["answers"][0]["judge"]["model"] = "some-older-model"
    save_sheet(sheet, path)
    new_judge = {d: 4 for d in DIMENSIONS}
    new_judge["model"] = CALIBRATION_JUDGE_MODEL
    new_judge["prompt_version"] = CALIBRATION_PROMPT_VERSION
    with patch("core.sage_calibration.score_calibration_answer",
               return_value=(new_judge, None)) as judge:
        rejudge_sheet(path, interval=0)
    # Only the stale-model row is rejudged; the current-model row is kept.
    assert judge.call_count == 1
    loaded = load_sheet(path)
    assert loaded["answers"][0]["judge"]["model"] == CALIBRATION_JUDGE_MODEL