"""
Tests for the finalized credit-allocation feature in
agents/orchestrator/interview_orchestrator.py:

    5 credits   -- fully correct on the original first attempt
    3 credits   -- correct using the first follow-up
    1.5 credits -- correct using the second follow-up
    0 credits   -- not correct after the available follow-ups

These point values are fixed per an explicit user specification and must
never change. Identical scale for coding and verbal questions. Max possible
first-attempt credits = 5 * number of eligible (asked) main questions.

Run with:
    EVALUATOR_MOCK_MODE=1 pytest tests/unit/test_credit_allocation.py -v
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))  # repo root

from agents.orchestrator.interview_orchestrator import (
    InterviewOrchestrator,
    _compute_credits,
    _is_authoritatively_correct,
    _CREDIT_BY_ATTEMPT_INDEX,
    _MAX_FIRST_ATTEMPT_CREDIT,
)


# ─── Fixed-value guardrails ───────────────────────────────────────────────

def test_fixed_credit_values_are_exactly_5_3_1_5():
    assert _CREDIT_BY_ATTEMPT_INDEX == (5.0, 3.0, 1.5)
    assert _MAX_FIRST_ATTEMPT_CREDIT == 5.0


# ─── Helpers to build minimal answer/question fixtures ───────────────────

def _main_q(qid, qtype="verbal"):
    return {"id": qid, "type": qtype, "topic": "t"}


def _fu_q(qid, parent_id, qtype="verbal"):
    return {"id": qid, "type": qtype, "topic": "t", "parent_question_id": parent_id, "source": "qwen_followup"}


def _verbal_ans(qid, score, missing=None, incorrect=None, weakest_gap=None):
    return {
        "question_id": qid,
        "score": score,
        "feedback": {
            "missing_concepts": missing or [],
            "incorrect_claims": incorrect or [],
            "weakest_gap": weakest_gap,
        },
    }


def _code_ans(qid, status):
    return {"question_id": qid, "score": 1.0 if status == "accepted" else 0.0, "feedback": {"status": status}}


# ─── A. Correct on original first attempt -> 5 ────────────────────────────

def test_verbal_correct_first_attempt_awards_5():
    q = {"q1": _main_q("q1")}
    ans = [_verbal_ans("q1", 0.90)]
    result = _compute_credits(ans, q)
    assert result["per_question"]["q1"] == {"credit": 5.0, "earned_at_attempt": 0}
    assert result["total_earned_credits"] == 5.0
    assert result["max_possible_first_attempt_credits"] == 5.0


def test_coding_correct_first_attempt_awards_5():
    q = {"c1": _main_q("c1", qtype="code")}
    ans = [_code_ans("c1", "accepted")]
    result = _compute_credits(ans, q)
    assert result["per_question"]["c1"]["credit"] == 5.0


# ─── B. Correct via first follow-up -> 3 ──────────────────────────────────

def test_verbal_correct_via_first_followup_awards_3():
    q = {
        "q1": _main_q("q1"),
        "fu1": _fu_q("fu1", "q1"),
    }
    ans = [
        _verbal_ans("q1", 0.50, missing=["x"]),   # wrong on first attempt
        _verbal_ans("fu1", 0.92),                  # correct on follow-up 1
    ]
    result = _compute_credits(ans, q)
    assert result["per_question"]["q1"] == {"credit": 3.0, "earned_at_attempt": 1}
    assert result["total_earned_credits"] == 3.0


def test_coding_correct_via_first_followup_awards_3():
    q = {"c1": _main_q("c1", qtype="code"), "fu1": _fu_q("fu1", "c1", qtype="code")}
    ans = [_code_ans("c1", "wrong_answer"), _code_ans("fu1", "accepted")]
    result = _compute_credits(ans, q)
    assert result["per_question"]["c1"]["credit"] == 3.0


# ─── C. Correct via second follow-up -> 1.5 ───────────────────────────────

def test_verbal_correct_via_second_followup_awards_1_5():
    q = {
        "q1": _main_q("q1"),
        "fu1": _fu_q("fu1", "q1"),
        "fu2": _fu_q("fu2", "fu1"),  # chained to the first follow-up, not the root
    }
    ans = [
        _verbal_ans("q1", 0.40, incorrect=["wrong"]),
        _verbal_ans("fu1", 0.55, missing=["y"]),
        _verbal_ans("fu2", 0.95),
    ]
    result = _compute_credits(ans, q)
    assert result["per_question"]["q1"] == {"credit": 1.5, "earned_at_attempt": 2}
    assert result["total_earned_credits"] == 1.5


# ─── D. Never correct within available follow-ups -> 0 ───────────────────

def test_never_correct_after_both_followups_awards_0():
    q = {
        "q1": _main_q("q1"),
        "fu1": _fu_q("fu1", "q1"),
        "fu2": _fu_q("fu2", "fu1"),
    }
    ans = [
        _verbal_ans("q1", 0.20),
        _verbal_ans("fu1", 0.30),
        _verbal_ans("fu2", 0.40),
    ]
    result = _compute_credits(ans, q)
    assert result["per_question"]["q1"] == {"credit": 0.0, "earned_at_attempt": None}
    assert result["total_earned_credits"] == 0.0


def test_no_followup_available_and_wrong_first_attempt_awards_0():
    q = {"q1": _main_q("q1")}
    ans = [_verbal_ans("q1", 0.20)]
    result = _compute_credits(ans, q)
    assert result["per_question"]["q1"]["credit"] == 0.0


# ─── E. Max possible = 5 * number of eligible (asked) questions ──────────

def test_max_possible_scales_with_number_of_main_questions_only():
    q = {
        "q1": _main_q("q1"), "fu1": _fu_q("fu1", "q1"),
        "q2": _main_q("q2"), "q3": _main_q("q3", qtype="code"),
    }
    ans = [
        _verbal_ans("q1", 0.40), _verbal_ans("fu1", 0.90),  # 3 credits
        _verbal_ans("q2", 0.91),                              # 5 credits
        _code_ans("q3", "wrong_answer"),                      # 0 credits
    ]
    result = _compute_credits(ans, q)
    # 3 main questions asked -> max is 5*3, NOT inflated by the follow-up turn.
    assert result["max_possible_first_attempt_credits"] == 15.0
    assert result["total_earned_credits"] == 8.0


# ─── F. Identical scale for coding and verbal (no type-specific multiplier) ─

def test_identical_point_scale_for_coding_and_verbal():
    q = {"v1": _main_q("v1", qtype="verbal"), "c1": _main_q("c1", qtype="code")}
    ans = [_verbal_ans("v1", 0.90), _code_ans("c1", "accepted")]
    result = _compute_credits(ans, q)
    assert result["per_question"]["v1"]["credit"] == result["per_question"]["c1"]["credit"] == 5.0


# ─── G. Never award the actual/max difference as a separate bonus ────────

def test_report_never_computes_a_difference_field():
    q = {"q1": _main_q("q1"), "q2": _main_q("q2")}
    ans = [_verbal_ans("q1", 0.90), _verbal_ans("q2", 0.10)]
    result = _compute_credits(ans, q)
    assert "difference" not in result
    assert "bonus" not in result
    assert result["total_earned_credits"] == 5.0
    assert result["max_possible_first_attempt_credits"] == 10.0


# ─── H. _is_authoritatively_correct correctness-signal unit checks ───────

def test_coding_correctness_requires_accepted_status_not_just_high_score():
    q = {"type": "code"}
    # A high raw score alone (e.g. partial credit) must not count as correct
    # for credit purposes without the sandbox's own accepted verdict.
    ans = {"score": 0.95, "feedback": {"status": "wrong_answer"}}
    assert _is_authoritatively_correct(ans, q) is False
    ans_ok = {"score": 0.5, "feedback": {"status": "accepted"}}
    assert _is_authoritatively_correct(ans_ok, q) is True


def test_verbal_correctness_requires_no_gap_no_missing_no_misconception():
    q = {"type": "verbal"}
    assert _is_authoritatively_correct({"score": 0.90, "feedback": {}}, q) is True
    assert _is_authoritatively_correct(
        {"score": 0.90, "feedback": {"missing_concepts": ["x"]}}, q
    ) is False
    assert _is_authoritatively_correct(
        {"score": 0.90, "feedback": {"weakest_gap": "Collision resolution"}}, q
    ) is False
    assert _is_authoritatively_correct(
        {"score": 0.80, "feedback": {}}, q
    ) is False  # below the 0.85 strong-answer threshold


# ─── I. Orchestrator-level integration through the real report pipeline ──

def _orch_for_credits(n=3):
    o = InterviewOrchestrator(
        "sid",
        {"id": "c1", "experience": "intermediate"},
        {"c_topics": ["pointers"], "duration_minutes": 30, "num_questions": n,
         "interview_mode": "standard", "baseline_questions": None},
    )
    o._question_queue = [{"id": f"q{i}", "text": f"Q{i}", "topic": "pointers", "difficulty": 3, "type": "verbal"} for i in range(n)]
    o._state["questions"] = list(o._question_queue)
    return o


def test_generate_report_exposes_credits_fields_end_to_end():
    o = _orch_for_credits(n=2)
    qv0 = o._question_queue[0]
    qv1 = o._question_queue[1]
    o._update_session_state(qv0, 0.92, {"status": "evaluated"}, transcript="t")
    o._update_session_state(qv1, 0.20, {"status": "evaluated", "missing_concepts": ["gap"]}, transcript="t")

    report = o._generate_report()

    assert report["credits_earned"] == 5.0
    assert report["max_possible_first_attempt_credits"] == 10.0
    assert "credits_detail" in report
    root_rows = [r for r in report["question_results"] if r["question_id"] in ("q0", "q1")]
    credits_by_qid = {r["question_id"]: r["credits"] for r in root_rows}
    assert credits_by_qid["q0"] == 5.0
    assert credits_by_qid["q1"] == 0.0


def test_generate_report_missing_concepts_detail_has_real_counts():
    # Both answers miss "gap" (2/2 questions); only the second also misses "other".
    o = _orch_for_credits(n=2)
    qv0 = o._question_queue[0]
    qv1 = o._question_queue[1]
    o._update_session_state(qv0, 0.50, {"status": "evaluated", "missing_concepts": ["gap"]}, transcript="t")
    o._update_session_state(qv1, 0.20, {"status": "evaluated", "missing_concepts": ["gap", "other"]}, transcript="t")

    report = o._generate_report()

    detail = {d["concept"]: d for d in report["missing_concepts_detail"]}
    assert detail["gap"]["missed_count"] == 2
    assert detail["gap"]["questions_total"] == 2
    assert detail["other"]["missed_count"] == 1
    # Same ranking as the existing plain-name list, just with counts attached.
    assert report["missing_concepts"][0] == "gap"
