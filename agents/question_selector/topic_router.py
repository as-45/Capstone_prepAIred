"""
topic_router.py — Phase 2: topic-aware question routing and evidence-based
recovery, built around (never replacing) the existing PPO difficulty pipeline.

Design principle (never violated by this module):
    PPO Strategy Agent     -> proposes a difficulty action (unchanged; see
                               `agents/orchestrator/interview_orchestrator.py
                               ::_adapt_difficulty`).
    Difficulty guardrails  -> validate/override that proposal (unchanged;
                               `rl/guardrails.py`).
    QuestionTypePolicy     -> chooses code vs verbal (unchanged;
                               `question_type_policy.py`).
    TopicRouter (this)     -> at the *actual served difficulty* PPO and the
                              guardrails already decided, and the *actual
                              type* QuestionTypePolicy already decided, picks
                              WHICH concept/question within that difficulty+
                              type to prioritize. It never changes a
                              difficulty action, never changes a type
                              decision, and never invents question
                              availability -- when Phase 1's
                              `concept_evidence.find_targeted_question`
                              returns `None`, this module records why and
                              lets the existing `select_questions` scoring
                              fall through to its normal (pre-Phase-2)
                              behavior for that slot.

This keeps the existing `proposed_difficulty_action` / `applied_difficulty_action`
distinction authoritative for difficulty: this module adds its own, separate
`routing_action` / `routing_override` pair (see `RoutingDecision`) rather than
reusing or overloading the difficulty ones.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from agents.evidence.concept_evidence import (
    DEMONSTRATED,
    INSUFFICIENT,
    TENTATIVE_GAP,
    find_targeted_question,
    normalize_concept_text,
)

# Reason codes (mirrors the REASON_* convention in question_type_policy.py)
REASON_NO_WEAK_SIGNAL = "NO_WEAK_SIGNAL"
REASON_ALREADY_RETRIED = "ALREADY_RETRIED_ONCE"
REASON_BUDGET_RESERVED_FOR_OTHER_TOPICS = "BUDGET_RESERVED_FOR_OTHER_TOPICS"
REASON_CONCEPT_ALREADY_SUFFICIENT = "CONCEPT_ALREADY_SUFFICIENT"
REASON_PREREQUISITE_TARGETED = "PREREQUISITE_TARGETED"
REASON_SAME_LEVEL_RETARGETED = "SAME_LEVEL_RETARGETED"
REASON_NO_SUITABLE_QUESTION = "NO_SUITABLE_QUESTION_AVAILABLE"
REASON_AT_LOWEST_DIFFICULTY = "ALREADY_AT_LOWEST_DIFFICULTY"

MAX_RECOVERY_ATTEMPTS_PER_CONCEPT = 1


@dataclass
class RoutingDecision:
    """One routing decision, logged in full for explainability (Phase 3)."""
    attempted: bool
    reason_code: str
    concept_key: Optional[str] = None
    concept_display: Optional[str] = None
    target_difficulty: Optional[int] = None
    is_prerequisite: bool = False
    question: Optional[Dict[str, Any]] = None


def should_attempt_recovery(
    *,
    concept_state: Optional[str],
    recovery_attempts_so_far: int,
    remaining_primary_slots: int,
    remaining_topics_needing_coverage: int,
) -> bool:
    """Stop-probing gate (Phase 2.4): is another targeted look at this concept worthwhile?

    Args:
        concept_state (Optional[str]): The concept's current classification
            (`concept_evidence.DEMONSTRATED` / `TENTATIVE_GAP` / `INSUFFICIENT`),
            or `None` if unknown.
        recovery_attempts_so_far (int): How many times THIS session has
            already targeted this exact concept for recovery.
        remaining_primary_slots (int): Primary questions left to serve.
        remaining_topics_needing_coverage (int): Count of other selected
            topics that still have unassessed concepts -- reserving budget
            for them takes priority over a third/fourth look at one concept.

    Returns:
        bool: Whether recovery should be attempted for this concept now.
    """
    if concept_state == DEMONSTRATED:
        return False
    if recovery_attempts_so_far >= MAX_RECOVERY_ATTEMPTS_PER_CONCEPT:
        return False
    # Always leave at least one slot per other topic still needing coverage.
    if remaining_primary_slots <= remaining_topics_needing_coverage:
        return False
    return True


def decide_recovery_target(
    *,
    weakest_gap: Optional[str],
    missing_concepts: Sequence[str],
    current_difficulty: int,
    topic_key: str,
    bank_questions: Sequence[Dict[str, Any]],
    exclude_ids: set,
    recovery_attempts_by_concept: Dict[str, int],
    remaining_primary_slots: int,
    remaining_topics_needing_coverage: int,
    concept_state_lookup: Optional[Dict[str, str]] = None,
) -> RoutingDecision:
    """Decide whether/how to target a prerequisite or same-level reassessment (Phase 2.4, Cases A-C).

    Uses the just-answered question's own served difficulty to pick a tier:
    Easy (<=2): a lower difficulty is a true prerequisite only if
        `current_difficulty > 1`; otherwise there is nothing simpler and
        recovery means re-targeting the SAME concept at the same difficulty
        (if the bank has another question for it), not inventing a lower one.
    Medium/Hard (>=3): the prerequisite tier is `current_difficulty - 1`
        (Case B/C: check the next tier down for the same concept).

    Args:
        weakest_gap (Optional[str]): The evaluator's single designated
            weakest point for this attempt, if populated; preferred over
            `missing_concepts[0]` when present.
        missing_concepts (Sequence[str]): This attempt's missing concepts,
            used as a fallback concept source.
        current_difficulty (int): The difficulty the struggled question was
            actually served at (1-5).
        topic_key (str): The question's topic.
        bank_questions (Sequence[Dict[str, Any]]): The topic's question pool
            to search (e.g. `QUESTION_BANK[topic_key]`).
        exclude_ids (set): Question ids already used this session.
        recovery_attempts_by_concept (Dict[str, int]): Session-scoped counter
            of prior recovery attempts per concept_key.
        remaining_primary_slots (int): Primary questions left in the session.
        remaining_topics_needing_coverage (int): See `should_attempt_recovery`.
        concept_state_lookup (Optional[Dict[str, str]]): concept_key ->
            current classification, if already computed this turn.

    Returns:
        RoutingDecision: `attempted=False` with a `reason_code` explaining
            why not, or `attempted=True` with the targeted concept/question.
    """
    concept_text = (weakest_gap or "").strip() or (missing_concepts[0] if missing_concepts else "")
    if not concept_text:
        return RoutingDecision(attempted=False, reason_code=REASON_NO_WEAK_SIGNAL)

    concept_key = normalize_concept_text(concept_text)
    attempts_so_far = recovery_attempts_by_concept.get(concept_key, 0)
    concept_state = (concept_state_lookup or {}).get(concept_key)

    if not should_attempt_recovery(
        concept_state=concept_state,
        recovery_attempts_so_far=attempts_so_far,
        remaining_primary_slots=remaining_primary_slots,
        remaining_topics_needing_coverage=remaining_topics_needing_coverage,
    ):
        if concept_state == DEMONSTRATED:
            reason = REASON_CONCEPT_ALREADY_SUFFICIENT
        elif attempts_so_far >= MAX_RECOVERY_ATTEMPTS_PER_CONCEPT:
            reason = REASON_ALREADY_RETRIED
        else:
            reason = REASON_BUDGET_RESERVED_FOR_OTHER_TOPICS
        return RoutingDecision(attempted=False, reason_code=reason, concept_key=concept_key)

    is_prerequisite = current_difficulty > 1
    target_difficulty = max(1, current_difficulty - 1) if is_prerequisite else current_difficulty

    question = find_targeted_question(
        topic_key, concept_key, target_difficulty, bank_questions,
        exclude_ids=exclude_ids,
        max_difficulty=target_difficulty if is_prerequisite else None,
    )
    if question is None and is_prerequisite:
        # No lower-tier question for this exact concept -- fall back to a
        # same-level reassessment rather than giving up outright.
        target_difficulty = current_difficulty
        is_prerequisite = False
        question = find_targeted_question(topic_key, concept_key, target_difficulty, bank_questions, exclude_ids=exclude_ids)

    if question is None:
        reason = REASON_AT_LOWEST_DIFFICULTY if current_difficulty <= 1 else REASON_NO_SUITABLE_QUESTION
        return RoutingDecision(attempted=False, reason_code=reason, concept_key=concept_key, target_difficulty=target_difficulty)

    return RoutingDecision(
        attempted=True,
        reason_code=REASON_PREREQUISITE_TARGETED if is_prerequisite else REASON_SAME_LEVEL_RETARGETED,
        concept_key=concept_key,
        concept_display=concept_text,
        target_difficulty=target_difficulty,
        is_prerequisite=is_prerequisite,
        question=question,
    )


def concept_priority_bonus(
    question: Dict[str, Any],
    *,
    topic_evidence: Optional[Dict[str, Dict[str, Any]]] = None,
    recovery_target_concept: Optional[str] = None,
    asked_concepts_this_session: Optional[set] = None,
) -> float:
    """Additional `select_questions` scoring term (Phase 2.3), additive and bounded.

    Mirrors the existing `adaptation_bonus` pattern in
    `apps/backend/main.py::select_questions` exactly (a signed float added
    into that function's per-candidate score; lower score wins). Defaults to
    0.0 -- fully backward compatible -- when no evidence/recovery-target
    state is supplied, so every existing caller/test of `select_questions`
    that doesn't pass the new `candidate_state` keys sees zero behavior
    change.

    Args:
        question (Dict[str, Any]): A candidate question from the bank (must
            have `rubric`/`mandatory_concepts`/`expected_concepts` for
            `question_concept_groups` to find anything; questions without
            any concept metadata get bonus 0.0).
        topic_evidence (Optional[Dict[str, Dict[str, Any]]]): concept_key ->
            `classify_concept(...)` result, scoped to this question's topic
            (i.e. one entry of `summarize_topic_evidence(...)[topic]`).
        recovery_target_concept (Optional[str]): concept_key currently being
            targeted for recovery this turn, if any (strong pull).
        asked_concepts_this_session (Optional[set]): concept_keys already
            assessed this session, to avoid re-prioritizing a concept that
            was already freshly covered.

    Returns:
        float: Negative = more attractive (prioritized), positive = less
            attractive (deprioritized), 0.0 = neutral/no evidence available.
    """
    from agents.evidence.concept_evidence import question_concept_groups

    groups = question_concept_groups(question)
    if not groups:
        return 0.0
    keys = {g.key for g in groups}
    asked = asked_concepts_this_session or set()

    if recovery_target_concept and recovery_target_concept in keys:
        return -0.45

    if not topic_evidence:
        return 0.0

    states = [topic_evidence.get(k, {}).get("state") for k in keys]
    if any(s in (INSUFFICIENT, TENTATIVE_GAP) for s in states) and not (keys & asked):
        return -0.20
    if states and all(s == DEMONSTRATED for s in states):
        return 0.15
    return 0.0


def log_routing_decision(
    *,
    candidate_id: str,
    session_id: str,
    primary_question_number: int,
    topic: str,
    target_concept: Optional[str],
    concept_state: Optional[str],
    independent_evidence_count: int,
    ppo_recommendation: Optional[str],
    applied_difficulty_action: Optional[str],
    served_question_id: str,
    served_difficulty: Optional[int],
    is_followup: bool,
    parent_question_id: Optional[str],
    prerequisite_assessed: bool,
    routing_overridden_ppo: bool,
    override_reason: Optional[str],
    coverage_result: str,
    remaining_primary_slots: int,
    topic_coverage_status: Optional[str],
) -> Dict[str, Any]:
    """Build one structured routing-decision log record (Phase 3).

    Pure function: returns a plain dict for the caller (the orchestrator, via
    its existing `self._logger`) to log/persist. Never writes to the
    candidate-facing response payload -- Phase 3 explicitly forbids exposing
    this as candidate-facing UI content.
    """
    return {
        "event": "routing_decision",
        "candidate_id": candidate_id,
        "session_id": session_id,
        "primary_question_number": primary_question_number,
        "topic": topic,
        "target_concept": target_concept,
        "concept_state": concept_state,
        "independent_evidence_count": independent_evidence_count,
        "ppo_recommendation": ppo_recommendation,
        "applied_difficulty_action": applied_difficulty_action,
        "served_question_id": served_question_id,
        "served_difficulty": served_difficulty,
        "is_followup": is_followup,
        "parent_question_id": parent_question_id,
        "prerequisite_assessed": prerequisite_assessed,
        "routing_overridden_ppo": routing_overridden_ppo,
        "override_reason": override_reason,
        "coverage_result": coverage_result,
        "remaining_primary_slots": remaining_primary_slots,
        "topic_coverage_status": topic_coverage_status,
    }
