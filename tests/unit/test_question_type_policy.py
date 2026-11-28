"""
tests for agents/question_selector/question_type_policy.py -- the centralized
QuestionTypePolicy that decides code-vs-verbal for the next interview turn.

Sections A-E, G below map directly onto the spec's test requirements:
  A. Priority / reference-decision-table tests
  B. Boundary tests
  C. Conflict tests
  D. Availability tests
  E. Score-validity tests
  G. PPO/difficulty separation tests

Section F (streak calculation, persistence, retry/rollback) lives in
tests/unit/test_orchestrator.py-adjacent integration tests at the bottom of
this file, since it requires the full InterviewOrchestrator, not just the
pure policy module.

Run with:
    EVALUATOR_MOCK_MODE=1 pytest tests/unit/test_question_type_policy.py -v
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))  # repo root

from agents.question_selector import question_type_policy as qtp
from agents.question_selector.question_type_policy import (
    CODE, VERBAL,
    normalize_score,
    decide_preferred_type,
    apply_coding_quota,
    apply_availability,
    decide_question_type,
    REASON_MAX_CODE_STREAK,
    REASON_LOW_SCORE_RECOVERY,
    REASON_PPO_EASIER,
    REASON_VERBAL_STREAK_BREAK,
    REASON_PPO_HARDER,
    REASON_STRONG_PERFORMANCE,
    REASON_ALTERNATING_FALLBACK,
    REASON_CODING_QUOTA,
    REASON_LAST_ELIGIBLE_CODING_OPPORTUNITY,
    REASON_CODING_QUOTA_INFEASIBLE,
    REASON_QUESTION_AVAILABILITY_FALLBACK,
    REASON_NO_ELIGIBLE_QUESTION,
    REASON_INVALID_OR_MISSING_SCORE,
)
from agents.orchestrator.interview_orchestrator import InterviewOrchestrator


# ─── A. Priority / reference decision table ──────────────────────────────────

@pytest.mark.parametrize("code_streak,verbal_streak,score,action,prev,expected_type,expected_reason", [
    (2, 0, 0.90, "Harder", "code", VERBAL, REASON_MAX_CODE_STREAK),
    (0, 0, 0.30, "Same", "verbal", VERBAL, REASON_LOW_SCORE_RECOVERY),
    (0, 0, 0.90, "Easier", "verbal", VERBAL, REASON_PPO_EASIER),
    (0, 2, 0.65, "Same", "code", CODE, REASON_VERBAL_STREAK_BREAK),
    (0, 2, 0.48, "Same", "verbal", VERBAL, REASON_VERBAL_STREAK_BREAK),
    (0, 0, 0.60, "Harder", "verbal", CODE, REASON_PPO_HARDER),
    (0, 0, 0.85, "Same", "verbal", CODE, REASON_STRONG_PERFORMANCE),
    (0, 0, 0.60, "Same", "verbal", CODE, REASON_ALTERNATING_FALLBACK),
    (0, 0, 0.60, "Same", "code", VERBAL, REASON_ALTERNATING_FALLBACK),
    (0, 0, 0.60, "Same", "", VERBAL, REASON_ALTERNATING_FALLBACK),
])
def test_reference_decision_table(code_streak, verbal_streak, score, action, prev, expected_type, expected_reason):
    preferred, reason, _ = decide_preferred_type(code_streak, verbal_streak, score, action, prev)
    assert preferred == expected_type
    assert reason == expected_reason


@pytest.mark.parametrize("code_streak,action,score,expected", [
    (2, "Harder", 0.90, VERBAL),
    (0, "Easier", 0.90, VERBAL),
    (0, "Harder", 0.40, VERBAL),   # low-score recovery beats Harder
    (0, "Same", 0.85, CODE),
    (1, "Harder", 0.80, CODE),
    (1, "Harder", 0.40, VERBAL),   # low-score recovery beats Harder even with streak room
])
def test_spec_priority_examples(code_streak, action, score, expected):
    preferred, _reason, _ = decide_preferred_type(code_streak, 0, score, action, "verbal")
    assert preferred == expected


def test_verbal_streak_examples_from_spec():
    assert decide_preferred_type(0, 2, 0.65, "Same", "verbal")[0] == CODE
    assert decide_preferred_type(0, 2, 0.48, "Same", "verbal")[0] == VERBAL


# ─── B. Boundary tests ────────────────────────────────────────────────────────

def test_score_exactly_045_triggers_low_score_recovery():
    preferred, reason, _ = decide_preferred_type(0, 0, 0.45, "Same", "verbal")
    assert preferred == VERBAL
    assert reason == REASON_LOW_SCORE_RECOVERY


def test_score_just_above_045_does_not_trigger_low_score_recovery():
    preferred, reason, _ = decide_preferred_type(0, 0, 0.46, "Same", "code")
    assert reason != REASON_LOW_SCORE_RECOVERY


def test_score_just_below_050_with_verbal_streak_stays_verbal():
    preferred, reason, _ = decide_preferred_type(0, 2, 0.49, "Same", "verbal")
    assert preferred == VERBAL
    assert reason == REASON_VERBAL_STREAK_BREAK


def test_score_exactly_050_with_verbal_streak_breaks_to_code():
    preferred, reason, _ = decide_preferred_type(0, 2, 0.50, "Same", "verbal")
    assert preferred == CODE
    assert reason == REASON_VERBAL_STREAK_BREAK


def test_score_just_below_075_does_not_trigger_strong_performance():
    preferred, reason, _ = decide_preferred_type(0, 0, 0.74, "Same", "verbal")
    assert reason != REASON_STRONG_PERFORMANCE


def test_score_exactly_075_triggers_strong_performance():
    preferred, reason, _ = decide_preferred_type(0, 0, 0.75, "Same", "verbal")
    assert preferred == CODE
    assert reason == REASON_STRONG_PERFORMANCE


def test_code_streak_exactly_2_is_hard_block():
    preferred, reason, _ = decide_preferred_type(2, 0, 0.99, "Harder", "code")
    assert preferred == VERBAL
    assert reason == REASON_MAX_CODE_STREAK


def test_code_streak_1_does_not_block_harder_or_strong():
    assert decide_preferred_type(1, 0, 0.80, "Harder", "verbal")[0] == CODE
    assert decide_preferred_type(1, 0, 0.90, "Same", "verbal")[0] == CODE


def test_verbal_streak_exactly_2_triggers_streak_break_check():
    _preferred, reason, _ = decide_preferred_type(0, 2, 0.60, "Same", "verbal")
    assert reason == REASON_VERBAL_STREAK_BREAK
    _preferred, reason, _ = decide_preferred_type(0, 1, 0.60, "Same", "verbal")
    assert reason != REASON_VERBAL_STREAK_BREAK


# ─── C. Conflict tests ────────────────────────────────────────────────────────

def test_conflict_two_code_then_harder_and_high_score():
    """code_streak=2 beats Harder + high score -- hard constraint wins."""
    preferred, reason, _ = decide_preferred_type(2, 0, 0.95, "Harder", "code")
    assert (preferred, reason) == (VERBAL, REASON_MAX_CODE_STREAK)


def test_conflict_easier_with_high_score():
    preferred, reason, _ = decide_preferred_type(0, 0, 0.95, "Easier", "verbal")
    assert (preferred, reason) == (VERBAL, REASON_PPO_EASIER)


def test_conflict_two_verbal_then_low_score():
    preferred, reason, _ = decide_preferred_type(0, 2, 0.48, "Same", "verbal")
    assert (preferred, reason) == (VERBAL, REASON_VERBAL_STREAK_BREAK)


def test_conflict_two_verbal_then_ok_score():
    preferred, reason, _ = decide_preferred_type(0, 2, 0.65, "Same", "verbal")
    assert (preferred, reason) == (CODE, REASON_VERBAL_STREAK_BREAK)


def test_conflict_harder_with_low_score():
    preferred, reason, _ = decide_preferred_type(0, 0, 0.30, "Harder", "verbal")
    assert (preferred, reason) == (VERBAL, REASON_LOW_SCORE_RECOVERY)


def test_conflict_strong_score_with_streak_of_one():
    preferred, reason, _ = decide_preferred_type(1, 0, 0.90, "Same", "verbal")
    assert (preferred, reason) == (CODE, REASON_STRONG_PERFORMANCE)


def test_conflict_coding_quota_due_while_streak_already_two():
    """Quota must never override the hard streak cap -- infeasibility is recorded."""
    decision = decide_question_type(
        code_streak=2, verbal_streak=0, score=0.9, applied_action="Harder", previous_type="code",
        coding_available=True, verbal_available=True,
        coding_quota_remaining=2, turns_remaining=2,
    )
    assert decision.selected_type == VERBAL
    assert decision.reason == REASON_CODING_QUOTA_INFEASIBLE
    assert decision.details["quota_infeasible"] is True


def test_conflict_last_eligible_coding_opportunity_while_streak_two():
    """Same scenario phrased as 'last eligible opportunity' -- same safe outcome."""
    decision = decide_question_type(
        code_streak=2, verbal_streak=0, score=0.5, applied_action="Same", previous_type="code",
        coding_available=True, verbal_available=True,
        coding_quota_remaining=1, turns_remaining=1,
    )
    assert decision.selected_type == VERBAL
    assert decision.reason == REASON_CODING_QUOTA_INFEASIBLE


def test_last_eligible_coding_opportunity_forces_code_when_streak_allows():
    decision = decide_question_type(
        code_streak=0, verbal_streak=1, score=0.5, applied_action="Same", previous_type="verbal",
        coding_available=True, verbal_available=True,
        coding_quota_remaining=1, turns_remaining=1,
    )
    assert decision.selected_type == CODE
    assert decision.reason == REASON_LAST_ELIGIBLE_CODING_OPPORTUNITY


def test_coding_quota_labels_an_already_code_preference_when_not_yet_urgent():
    """Quota outstanding, not yet urgent, and the base policy already prefers
    code (strong performance): labeled CODING_QUOTA, type unchanged."""
    decision = decide_question_type(
        code_streak=0, verbal_streak=0, score=0.85, applied_action="Same", previous_type="verbal",
        coding_available=True, verbal_available=True,
        coding_quota_remaining=2, turns_remaining=10,
    )
    assert decision.selected_type == CODE
    assert decision.reason == REASON_CODING_QUOTA


def test_coding_quota_not_yet_urgent_only_labels_existing_code_preference():
    """Quota outstanding but not yet the last window: must not override a more
    specific priority (here, LOW_SCORE_RECOVERY stays verbal, unaffected)."""
    decision = decide_question_type(
        code_streak=0, verbal_streak=0, score=0.30, applied_action="Same", previous_type="verbal",
        coding_available=True, verbal_available=True,
        coding_quota_remaining=3, turns_remaining=10,
    )
    assert decision.selected_type == VERBAL
    assert decision.reason == REASON_LOW_SCORE_RECOVERY


# ─── D. Availability tests ────────────────────────────────────────────────────

def test_availability_both_types_available_applies_full_policy():
    decision = decide_question_type(
        code_streak=0, verbal_streak=0, score=0.85, applied_action="Same", previous_type="verbal",
        coding_available=True, verbal_available=True,
    )
    assert decision.selected_type == CODE
    assert decision.fallback is False
    assert decision.eligible is True


def test_availability_only_verbal_available():
    decision = decide_question_type(
        code_streak=0, verbal_streak=0, score=0.85, applied_action="Same", previous_type="verbal",
        coding_available=False, verbal_available=True,
    )
    assert decision.selected_type == VERBAL
    assert decision.fallback is True
    assert decision.reason == REASON_QUESTION_AVAILABILITY_FALLBACK


def test_availability_only_coding_available_and_permitted():
    decision = decide_question_type(
        code_streak=0, verbal_streak=0, score=0.30, applied_action="Same", previous_type="verbal",
        coding_available=True, verbal_available=False,
    )
    assert decision.selected_type == CODE
    assert decision.fallback is True
    assert decision.reason == REASON_QUESTION_AVAILABILITY_FALLBACK


def test_availability_only_coding_available_but_streak_blocks_it():
    decision = decide_question_type(
        code_streak=2, verbal_streak=0, score=0.90, applied_action="Harder", previous_type="code",
        coding_available=True, verbal_available=False,
    )
    assert decision.selected_type is None
    assert decision.eligible is False
    assert decision.reason == REASON_NO_ELIGIBLE_QUESTION


def test_availability_neither_type_available():
    decision = decide_question_type(
        code_streak=0, verbal_streak=0, score=0.5, applied_action="Same", previous_type="verbal",
        coding_available=False, verbal_available=False,
    )
    assert decision.selected_type is None
    assert decision.eligible is False
    assert decision.reason == REASON_NO_ELIGIBLE_QUESTION


def test_availability_preferred_unavailable_alternative_eligible():
    # Preferred (via PPO Easier) is verbal, but only coding is eligible and streak allows it.
    decision = decide_question_type(
        code_streak=0, verbal_streak=0, score=0.9, applied_action="Easier", previous_type="verbal",
        coding_available=True, verbal_available=False,
    )
    assert decision.preferred_type == VERBAL
    assert decision.selected_type == CODE
    assert decision.fallback is True


def test_availability_preferred_unavailable_and_alternative_prohibited():
    decision = decide_question_type(
        code_streak=0, verbal_streak=2, score=0.80, applied_action="Same", previous_type="verbal",
        coding_available=False, verbal_available=False,
    )
    assert decision.selected_type is None
    assert decision.eligible is False


# ─── E. Score-validity tests ──────────────────────────────────────────────────

@pytest.mark.parametrize("bad_score", [None, float("nan"), float("inf"), float("-inf"), "not-a-number"])
def test_invalid_scores_never_trigger_recovery_or_strong_performance(bad_score):
    norm, valid = normalize_score(bad_score)
    assert valid is False
    assert norm is None
    preferred, reason, score_valid = decide_preferred_type(0, 0, bad_score, "Same", "verbal")
    assert score_valid is False
    assert reason != REASON_LOW_SCORE_RECOVERY
    assert reason != REASON_STRONG_PERFORMANCE
    # Falls through to the deterministic alternating fallback, just relabeled.
    assert reason == REASON_INVALID_OR_MISSING_SCORE


def test_out_of_range_score_is_clamped_not_rejected():
    norm, valid = normalize_score(1.5)
    assert valid is True
    assert norm == 1.0
    norm, valid = normalize_score(-0.5)
    assert valid is True
    assert norm == 0.0


def test_valid_normalized_score_passes_through():
    norm, valid = normalize_score(0.62)
    assert valid is True
    assert norm == 0.62


def test_invalid_score_does_not_override_non_score_priorities():
    """An invalid score must never block MAX_CODE_STREAK, PPO_EASIER, or PPO_HARDER --
    those priorities don't need a score at all."""
    assert decide_preferred_type(2, 0, None, "Harder", "code")[0] == VERBAL  # still MAX_CODE_STREAK
    assert decide_preferred_type(0, 0, float("nan"), "Easier", "verbal")[0] == VERBAL  # still PPO_EASIER
    assert decide_preferred_type(0, 0, None, "Harder", "verbal")[0] == CODE  # still PPO_HARDER


# ─── G. PPO / difficulty separation tests (pure-policy level) ────────────────

def test_policy_never_reads_or_writes_difficulty():
    """None of the policy's functions accept or return a numeric difficulty
    value at all -- `applied_action` is the only difficulty-related input,
    and it is always a string ("Easier"/"Same"/"Harder"/"Baseline")."""
    import inspect
    for fn in (qtp.decide_preferred_type, qtp.apply_coding_quota,
               qtp.apply_availability, qtp.decide_question_type):
        params = inspect.signature(fn).parameters
        assert "difficulty" not in params
        assert "current_difficulty" not in params


def test_easier_preference_does_not_itself_change_difficulty():
    # decide_question_type has no difficulty parameter/return at all -- Easier
    # only ever changes `selected_type`, proven by the function signature itself.
    decision = decide_question_type(
        code_streak=0, verbal_streak=0, score=0.9, applied_action="Easier", previous_type="verbal",
        coding_available=True, verbal_available=True,
    )
    assert not hasattr(decision, "difficulty")
    assert not hasattr(decision, "current_difficulty")


def test_harder_preference_does_not_itself_change_difficulty():
    decision = decide_question_type(
        code_streak=0, verbal_streak=0, score=0.5, applied_action="Harder", previous_type="verbal",
        coding_available=True, verbal_available=True,
    )
    assert not hasattr(decision, "difficulty")


def test_proposed_action_is_retained_for_observability_only():
    """proposed_action must be recorded in `details` but never consulted for the decision --
    swapping it while holding applied_action fixed must not change the outcome."""
    d1 = decide_question_type(
        code_streak=0, verbal_streak=0, score=0.9, applied_action="Same", previous_type="verbal",
        coding_available=True, verbal_available=True, proposed_action="Harder",
    )
    d2 = decide_question_type(
        code_streak=0, verbal_streak=0, score=0.9, applied_action="Same", previous_type="verbal",
        coding_available=True, verbal_available=True, proposed_action="Easier",
    )
    assert d1.selected_type == d2.selected_type == d1.preferred_type == d2.preferred_type
    assert d1.details["proposed_action"] == "Harder"
    assert d2.details["proposed_action"] == "Easier"


# ─── Orchestrator-level integration: streak persistence, rollback, PPO wiring ─

def _q(id_, diff=3, topic="pointers", qtype="verbal"):
    return {"id": id_, "text": f"Q{id_}", "topic": topic, "difficulty": diff, "type": qtype}


def _orch(n=6):
    o = InterviewOrchestrator(
        "sid",
        {"id": "c1", "experience": "intermediate"},
        {"c_topics": ["pointers"], "duration_minutes": 30, "num_questions": n,
         "interview_mode": "standard", "baseline_questions": None},
    )
    o._question_queue = [_q(f"q{i}", diff=3) for i in range(n)]
    o._state["questions"] = list(o._question_queue)
    return o


def test_streak_sequence_code_code_verbal():
    o = _orch()
    qc1, qc2, qv = _q("c1", qtype="code"), _q("c2", qtype="code"), _q("v1", qtype="verbal")
    o._update_session_state(qc1, 0.9, {"status": "accepted", "passed": True}, code="x")
    assert o._state["code_streak"] == 1 and o._state["verbal_streak"] == 0
    o._update_session_state(qc2, 0.9, {"status": "accepted", "passed": True}, code="x")
    assert o._state["code_streak"] == 2 and o._state["verbal_streak"] == 0
    o._update_session_state(qv, 0.8, {"status": "evaluated"}, transcript="t")
    assert o._state["code_streak"] == 0 and o._state["verbal_streak"] == 1
    assert o._state["last_question_type"] == "verbal"


def test_streak_sequence_verbal_verbal_code():
    o = _orch()
    qv1, qv2, qc = _q("v1", qtype="verbal"), _q("v2", qtype="verbal"), _q("c1", qtype="code")
    o._update_session_state(qv1, 0.8, {"status": "evaluated"}, transcript="t")
    o._update_session_state(qv2, 0.8, {"status": "evaluated"}, transcript="t")
    assert o._state["verbal_streak"] == 2
    o._update_session_state(qc, 0.9, {"status": "accepted", "passed": True}, code="x")
    assert o._state["code_streak"] == 1 and o._state["verbal_streak"] == 0
    assert o._state["last_question_type"] == "code"


def test_infrastructure_failure_does_not_touch_streak_or_last_type():
    o = _orch()
    qv = _q("v1", qtype="verbal")
    o._update_session_state(qv, 0.8, {"status": "evaluated"}, transcript="t")
    assert o._state["last_question_type"] == "verbal"
    qc = _q("c1", qtype="code")
    o._update_session_state(qc, 0.0, {"status": "sandbox_error", "error": "Docker unreachable"}, code="x")
    # Streak/previous-type bookkeeping must be untouched by the infra failure.
    assert o._state["code_streak"] == 0
    assert o._state["verbal_streak"] == 1
    assert o._state["last_question_type"] == "verbal"
    assert len(o._state["infrastructure_errors"]) == 1


@pytest.mark.asyncio
async def test_skip_question_does_not_change_streak():
    o = _orch()
    qc = _q("q0", qtype="code")
    o._update_session_state(qc, 0.9, {"status": "accepted", "passed": True}, code="x")
    assert o._state["code_streak"] == 1
    await o.skip_question("q1")
    assert o._state["code_streak"] == 1
    assert o._state["verbal_streak"] == 0


def test_retry_rollback_restores_streak_and_last_type():
    """A retried attempt's streak/type bump must be fully undone, so a later
    finalization of a *different*-type best attempt doesn't double-count."""
    import asyncio
    o = _orch()
    qv = _q("v0", qtype="verbal")
    o._update_session_state(qv, 0.8, {"status": "evaluated"}, transcript="t")
    assert o._state["verbal_streak"] == 1 and o._state["last_question_type"] == "verbal"

    # Simulate a tentative code-turn attempt on question index 1, then a retry.
    o._current_q_index = 1
    qc = _q("c0", qtype="code")
    o._pre_attempt_state = {
        "scores_len": len(o._state["scores"]), "answers_len": len(o._state["answers"]),
        "current_difficulty": o._state.get("current_difficulty"),
        "difficulty_history_len": len(o._state.get("difficulty_history", [])),
        "main_questions_count": int(o._state.get("main_questions_count", 0)),
        "followups_count": int(o._state.get("followups_count", 0)),
        "consecutive_followups": int(o._state.get("consecutive_followups", 0)),
        "followup_history_len": len(o._state.get("followup_history", [])),
        "code_streak": int(o._state.get("code_streak", 0)),
        "verbal_streak": int(o._state.get("verbal_streak", 0)),
        "last_question_type": str(o._state.get("last_question_type", "")),
    }
    o._update_session_state(qc, 0.2, {"status": "wrong_answer"}, code="bad")
    assert o._state["code_streak"] == 1  # tentatively bumped

    o._rollback_tentative_attempt()
    # Rolled back to exactly the pre-attempt state -- no leftover code streak.
    assert o._state["code_streak"] == 0
    assert o._state["verbal_streak"] == 1
    assert o._state["last_question_type"] == "verbal"


@pytest.mark.asyncio
async def test_proposed_vs_applied_action_both_observable_and_distinct():
    """A guardrail override must leave proposed_difficulty_action as the raw
    proposal while applied_difficulty_action reflects the override."""
    o = _orch()
    o._state["baseline_complete"] = True
    o._state["rl_enabled"] = True
    o._state["current_difficulty"] = 3
    o._strategy = None  # force the non-RL heuristic recovery path
    # score=0.5 -> heuristic recovery proposes "Same" (neither >0.8 nor <0.4).
    # G2 (perf<0.80, conf<0.30, hes>0.70) with hes>0.85 forces "Easier" instead --
    # a genuine proposed != applied mismatch.
    o._state["last_confidence_score"] = 0.1  # hes = 1 - conf = 0.9

    new_diff, reason, action = await o._adapt_difficulty(0.5)
    assert o._state["proposed_difficulty_action"] == "Same"
    assert o._state["applied_difficulty_action"] == "Easier"
    assert o._state["applied_difficulty_action"] == action
    assert o._state["guardrail_applied"] == "guardrail_G2"
    assert o._state["last_validated_score"] == 0.5


@pytest.mark.asyncio
async def test_next_type_availability_reflects_post_rebuild_queue():
    """_next_type_from_action must compute coding_available/verbal_available from
    the queue AFTER any difficulty-triggered _rebuild_remaining_questions call
    within the same _adapt_difficulty invocation -- not the stale pre-rebuild
    queue. Regression test for the stale-availability ordering bug."""
    o = _orch(n=4)
    o._state["baseline_complete"] = True
    o._state["rl_enabled"] = True
    o._state["current_difficulty"] = 3
    o._strategy = None  # force deterministic non-RL heuristic recovery path
    o._current_q_index = 0
    # Pre-rebuild upcoming queue is all-verbal: if availability were read
    # before the rebuild, coding_available would be (incorrectly) False.
    o._question_queue[1:] = [_q(f"v{i}", qtype="verbal") for i in range(1, 4)]

    rebuilt_queue = [_q("new_code", diff=4, qtype="code")] + [
        _q("new_v0", diff=4, qtype="verbal")
    ]
    o._select_questions_fn = lambda *a, **kw: list(rebuilt_queue)

    # score=0.9 -> heuristic recovery proposes "Harder" (score > 0.8);
    # guardrail G6 (strong candidate) independently confirms "Harder" too,
    # so the outcome is deterministic regardless of guardrail state.
    new_diff, reason, action = await o._adapt_difficulty(0.9)

    assert action == "Harder"
    assert new_diff == 4  # difficulty changed -> rebuild was triggered
    assert o._question_queue[1]["id"] == "new_code"  # rebuild actually ran
    # The policy decision must reflect the POST-rebuild queue's coding question.
    assert o._state["question_type_decision"]["details"]["coding_available"] is True
