"""
Phase 2 tests: topic-aware routing and evidence-based recovery
(agents/question_selector/topic_router.py). PPO/guardrails themselves are
never touched by this module -- these tests only exercise the routing layer
built around them.
"""

from agents.evidence.concept_evidence import DEMONSTRATED, INSUFFICIENT, TENTATIVE_GAP, normalize_concept_text
from agents.question_selector import topic_router
from agents.question_selector.topic_router import (
    concept_priority_bonus,
    decide_recovery_target,
    log_routing_decision,
    should_attempt_recovery,
)


def _question(qid="1", topic="arrays", difficulty=2, concept="single pass iteration"):
    return {
        "id": qid, "topic": topic, "difficulty": difficulty,
        "rubric": {"logic_markers": {"mandatory": [], "concept_groups": [[concept]]}},
    }


# ── should_attempt_recovery (stop-probing rule) ─────────────────────────────

def test_should_attempt_recovery_true_when_room_and_not_demonstrated():
    assert should_attempt_recovery(
        concept_state=TENTATIVE_GAP, recovery_attempts_so_far=0,
        remaining_primary_slots=5, remaining_topics_needing_coverage=1,
    ) is True


def test_should_attempt_recovery_false_when_already_demonstrated():
    assert should_attempt_recovery(
        concept_state=DEMONSTRATED, recovery_attempts_so_far=0,
        remaining_primary_slots=5, remaining_topics_needing_coverage=0,
    ) is False


def test_should_attempt_recovery_false_when_already_retried():
    assert should_attempt_recovery(
        concept_state=TENTATIVE_GAP, recovery_attempts_so_far=1,
        remaining_primary_slots=5, remaining_topics_needing_coverage=0,
    ) is False


def test_should_attempt_recovery_false_when_budget_needed_for_other_topics():
    """Repeated recovery in one topic must not consume the entire interview."""
    assert should_attempt_recovery(
        concept_state=INSUFFICIENT, recovery_attempts_so_far=0,
        remaining_primary_slots=2, remaining_topics_needing_coverage=2,
    ) is False


# ── decide_recovery_target (Cases A/B/C) ────────────────────────────────────

def test_decide_recovery_target_no_weak_signal():
    decision = decide_recovery_target(
        weakest_gap=None, missing_concepts=[], current_difficulty=3, topic_key="arrays",
        bank_questions=[], exclude_ids=set(), recovery_attempts_by_concept={},
        remaining_primary_slots=5, remaining_topics_needing_coverage=0,
    )
    assert decision.attempted is False
    assert decision.reason_code == topic_router.REASON_NO_WEAK_SIGNAL


def test_decide_recovery_target_case_b_medium_finds_prerequisite():
    """Case B: Medium (difficulty 3) struggle -> look for an Easy (2) question on the same concept."""
    bank = [_question("easy_q", difficulty=2, concept="pointer arithmetic"), _question("hard_q", difficulty=4, concept="pointer arithmetic")]
    decision = decide_recovery_target(
        weakest_gap="pointer arithmetic", missing_concepts=[], current_difficulty=3, topic_key="arrays",
        bank_questions=bank, exclude_ids=set(), recovery_attempts_by_concept={},
        remaining_primary_slots=5, remaining_topics_needing_coverage=0,
    )
    assert decision.attempted is True
    assert decision.is_prerequisite is True
    assert decision.target_difficulty == 2
    assert decision.question["id"] == "easy_q"
    assert decision.reason_code == topic_router.REASON_PREREQUISITE_TARGETED


def test_decide_recovery_target_case_a_already_at_lowest_difficulty():
    """Case A: already at difficulty 1 -- never invent an even-easier question."""
    bank = [_question("q1", difficulty=1, concept="base case")]
    decision = decide_recovery_target(
        weakest_gap="base case", missing_concepts=[], current_difficulty=1, topic_key="arrays",
        bank_questions=bank, exclude_ids={"q1"}, recovery_attempts_by_concept={},
        remaining_primary_slots=5, remaining_topics_needing_coverage=0,
    )
    assert decision.attempted is False
    assert decision.reason_code == topic_router.REASON_AT_LOWEST_DIFFICULTY


def test_decide_recovery_target_falls_back_to_same_level_when_no_prerequisite():
    bank = [_question("same_level", difficulty=3, concept="recursion")]
    decision = decide_recovery_target(
        weakest_gap="recursion", missing_concepts=[], current_difficulty=3, topic_key="arrays",
        bank_questions=bank, exclude_ids=set(), recovery_attempts_by_concept={},
        remaining_primary_slots=5, remaining_topics_needing_coverage=0,
    )
    assert decision.attempted is True
    assert decision.is_prerequisite is False
    assert decision.reason_code == topic_router.REASON_SAME_LEVEL_RETARGETED


def test_decide_recovery_target_no_suitable_question_available():
    """1.4/2.4 missing-question handling: never fabricate a question id."""
    decision = decide_recovery_target(
        weakest_gap="nonexistent concept", missing_concepts=[], current_difficulty=3, topic_key="arrays",
        bank_questions=[], exclude_ids=set(), recovery_attempts_by_concept={},
        remaining_primary_slots=5, remaining_topics_needing_coverage=0,
    )
    assert decision.attempted is False
    assert decision.question is None


def test_decide_recovery_target_respects_stop_probing_gate():
    bank = [_question("q1", difficulty=2, concept="recursion")]
    decision = decide_recovery_target(
        weakest_gap="recursion", missing_concepts=[], current_difficulty=3, topic_key="arrays",
        bank_questions=bank, exclude_ids=set(),
        recovery_attempts_by_concept={normalize_concept_text("recursion"): 1},
        remaining_primary_slots=5, remaining_topics_needing_coverage=0,
    )
    assert decision.attempted is False
    assert decision.reason_code == topic_router.REASON_ALREADY_RETRIED


def test_decide_recovery_target_concept_already_sufficient():
    decision = decide_recovery_target(
        weakest_gap="recursion", missing_concepts=[], current_difficulty=3, topic_key="arrays",
        bank_questions=[_question("q1", difficulty=2, concept="recursion")], exclude_ids=set(),
        recovery_attempts_by_concept={}, remaining_primary_slots=5, remaining_topics_needing_coverage=0,
        concept_state_lookup={normalize_concept_text("recursion"): DEMONSTRATED},
    )
    assert decision.attempted is False
    assert decision.reason_code == topic_router.REASON_CONCEPT_ALREADY_SUFFICIENT


# ── concept_priority_bonus (select_questions scoring integration) ───────────

def test_concept_priority_bonus_zero_when_no_evidence_state():
    """Full backward compatibility: no evidence/recovery state -> 0.0, so every
    existing select_questions caller/test sees unchanged behavior."""
    assert concept_priority_bonus(_question()) == 0.0


def test_concept_priority_bonus_strong_pull_toward_recovery_target():
    key = normalize_concept_text("single pass iteration")
    bonus = concept_priority_bonus(_question(), recovery_target_concept=key)
    assert bonus < 0


def test_concept_priority_bonus_prioritizes_insufficient_concept():
    key = normalize_concept_text("single pass iteration")
    bonus = concept_priority_bonus(_question(), topic_evidence={key: {"state": INSUFFICIENT}})
    assert bonus < 0


def test_concept_priority_bonus_deprioritizes_demonstrated_concept():
    key = normalize_concept_text("single pass iteration")
    bonus = concept_priority_bonus(_question(), topic_evidence={key: {"state": DEMONSTRATED}})
    assert bonus > 0


def test_concept_priority_bonus_no_bonus_for_already_asked_concept():
    key = normalize_concept_text("single pass iteration")
    bonus = concept_priority_bonus(
        _question(), topic_evidence={key: {"state": INSUFFICIENT}}, asked_concepts_this_session={key},
    )
    assert bonus == 0.0


def test_concept_priority_bonus_zero_for_question_with_no_concepts():
    assert concept_priority_bonus({"id": "x", "topic": "arrays", "difficulty": 2}) == 0.0


# ── log_routing_decision (Phase 3) ──────────────────────────────────────────

def test_log_routing_decision_shape():
    record = log_routing_decision(
        candidate_id="c1", session_id="s1", primary_question_number=3, topic="arrays",
        target_concept="recursion", concept_state=TENTATIVE_GAP, independent_evidence_count=1,
        ppo_recommendation="Easier", applied_difficulty_action="Easier", served_question_id="q1",
        served_difficulty=2, is_followup=False, parent_question_id=None, prerequisite_assessed=True,
        routing_overridden_ppo=False, override_reason=None, coverage_result="served",
        remaining_primary_slots=10, topic_coverage_status="1/2 topics fully covered",
    )
    assert record["event"] == "routing_decision"
    assert record["candidate_id"] == "c1"
    assert record["served_question_id"] == "q1"
    assert record["routing_overridden_ppo"] is False
