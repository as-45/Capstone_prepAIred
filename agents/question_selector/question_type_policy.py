"""
question_type_policy.py — Centralized, deterministic policy for choosing
between a "code" and "verbal" question for the next turn of an adaptive
interview session.

This is the ONLY place this decision is made. `agents/orchestrator/
interview_orchestrator.py` (`InterviewOrchestrator._next_type_from_action`)
calls `decide_question_type()` below and stores the result; nothing else
re-implements or duplicates this priority order.

Design principle (never violated by this module):
    PPO Strategy Agent    -> proposes a difficulty action (Easier/Same/Harder)
    Difficulty guardrails -> validate/override that proposal
    Question Selector     -> retrieves eligible questions at the *actual*
                              served difficulty (`apps/backend/main.py::
                              select_questions` / `_prepare_next_question`;
                              untouched by this module)
    QuestionTypePolicy     -> (this module) chooses code vs verbal from
                              whatever is eligible. It NEVER changes
                              difficulty, NEVER invents or repeats a
                              question, and NEVER overrides the hard
                              consecutive-coding-question cap.

Priority order (first match wins; applied in this exact order):
  2. code_streak >= MAX_CODE_STREAK                          -> verbal  (hard)
  3. score <= LOW_SCORE_THRESHOLD                             -> verbal
  4. applied difficulty action == "Easier"                    -> verbal
  5. verbal_streak >= MAX_VERBAL_STREAK_FOR_BREAK:
       score >= STREAK_BREAK_THRESHOLD                        -> code
       else                                                    -> verbal
  6. applied difficulty action == "Harder" and streak allows   -> code
  7. score >= STRONG_SCORE_THRESHOLD and streak allows          -> code
  8. alternate from `previous_type` (deterministic, no randomness)

(Priority 1, availability/eligibility, is applied last by
`decide_question_type` — a preference is never allowed to select a type
that has no eligible question. See `apply_availability`.)

A coding quota (`coding_target`, the existing mechanism already used by
`apps/backend/main.py::select_questions` and
`InterviewOrchestrator._rebuild_remaining_questions` — not reinvented here)
can nudge the result toward "code" (CODING_QUOTA / LAST_ELIGIBLE_CODING_
OPPORTUNITY) but can never violate the hard streak cap, never changes
difficulty, and never forces repetition of an already-used question — see
`apply_coding_quota`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

CODE = "code"
VERBAL = "verbal"

MAX_CODE_STREAK = 2
MAX_VERBAL_STREAK_FOR_BREAK = 2
LOW_SCORE_THRESHOLD = 0.45
STREAK_BREAK_THRESHOLD = 0.50
STRONG_SCORE_THRESHOLD = 0.75

REASON_MAX_CODE_STREAK = "MAX_CODE_STREAK"
REASON_LOW_SCORE_RECOVERY = "LOW_SCORE_RECOVERY"
REASON_PPO_EASIER = "PPO_EASIER"
REASON_VERBAL_STREAK_BREAK = "VERBAL_STREAK_BREAK"
REASON_PPO_HARDER = "PPO_HARDER"
REASON_STRONG_PERFORMANCE = "STRONG_PERFORMANCE"
REASON_ALTERNATING_FALLBACK = "ALTERNATING_FALLBACK"
REASON_CODING_QUOTA = "CODING_QUOTA"
REASON_LAST_ELIGIBLE_CODING_OPPORTUNITY = "LAST_ELIGIBLE_CODING_OPPORTUNITY"
REASON_CODING_QUOTA_INFEASIBLE = "CODING_QUOTA_INFEASIBLE"
REASON_QUESTION_AVAILABILITY_FALLBACK = "QUESTION_AVAILABILITY_FALLBACK"
REASON_NO_ELIGIBLE_QUESTION = "NO_ELIGIBLE_QUESTION"
REASON_INVALID_OR_MISSING_SCORE = "INVALID_OR_MISSING_SCORE"


def normalize_score(score) -> tuple[Optional[float], bool]:
    """Validate and clamp a score to [0, 1].

    Args:
        score: Raw score of any type (expected numeric, but handled
            defensively for None/NaN/Inf/non-numeric input).

    Returns:
        tuple[float | None, bool]: `(value, is_valid)`. An invalid score
            (None, NaN, +/-Inf, non-numeric) returns `(None, False)` —
            never `(0.0, False)`, so an invalid score can never be mistaken
            for a confirmed low score. A numeric-but-out-of-range score is
            clamped, not rejected: `(clamped_value, True)`.
    """
    if score is None:
        return None, False
    try:
        s = float(score)
    except (TypeError, ValueError):
        return None, False
    if math.isnan(s) or math.isinf(s):
        return None, False
    return max(0.0, min(1.0, s)), True


def decide_preferred_type(
    code_streak: int,
    verbal_streak: int,
    score,
    applied_action: str,
    previous_type: str,
) -> tuple[str, str, bool]:
    """Priorities 2-8: the pure preference decision (ignores eligibility,
    availability, and coding quota — those are applied afterwards by
    `decide_question_type`).

    Args:
        code_streak (int): Number of consecutive finalized coding questions.
        verbal_streak (int): Number of consecutive finalized verbal
            questions.
        score: Most recently finalized, validated score (0-1) for this
            decision. Must be the authoritative post-`ScoreValidator` score,
            never a tentative/intermediate one. Handled safely if None,
            NaN, infinite, or out of range (see `normalize_score`).
        applied_action (str): The difficulty action actually applied after
            guardrails ("Easier"/"Same"/"Harder"/"Baseline"/anything else is
            treated like "Same"). Must be the POST-guardrail action, never
            the raw PPO proposal.
        previous_type (str): `"code"` or `"verbal"` for the most recently
            finalized question, or `""` if there is none yet this session.

    Returns:
        tuple[str, str, bool]: `(preferred_type, reason_code, score_valid)`.
    """
    norm_score, score_valid = normalize_score(score)
    code_streak = int(code_streak)
    verbal_streak = int(verbal_streak)

    # Priority 2 — hard constraint; nothing below this can override it.
    if code_streak >= MAX_CODE_STREAK:
        return VERBAL, REASON_MAX_CODE_STREAK, score_valid

    # Priority 3
    if score_valid and norm_score <= LOW_SCORE_THRESHOLD:
        return VERBAL, REASON_LOW_SCORE_RECOVERY, score_valid

    # Priority 4 (difficulty and type remain independent: this only ever
    # sets a type *preference*, it never touches `current_difficulty`)
    if applied_action == "Easier":
        return VERBAL, REASON_PPO_EASIER, score_valid

    # Priority 5
    if verbal_streak >= MAX_VERBAL_STREAK_FOR_BREAK and score_valid:
        if norm_score >= STREAK_BREAK_THRESHOLD:
            return CODE, REASON_VERBAL_STREAK_BREAK, score_valid
        return VERBAL, REASON_VERBAL_STREAK_BREAK, score_valid

    # Priority 6
    if applied_action == "Harder" and code_streak < MAX_CODE_STREAK:
        return CODE, REASON_PPO_HARDER, score_valid

    # Priority 7
    if score_valid and norm_score >= STRONG_SCORE_THRESHOLD and code_streak < MAX_CODE_STREAK:
        return CODE, REASON_STRONG_PERFORMANCE, score_valid

    # Priority 8 — deterministic alternating fallback (never random)
    if previous_type == CODE:
        preferred = VERBAL
    elif previous_type == VERBAL and code_streak < MAX_CODE_STREAK:
        preferred = CODE
    else:
        # No previous finalized question this session (or alternation is
        # blocked by the streak cap) -- deterministic initial default,
        # matching the session's own pre-existing initial value
        # (`InterviewOrchestrator`'s `next_question_type` starts as "verbal").
        preferred = VERBAL

    reason = REASON_ALTERNATING_FALLBACK if score_valid else REASON_INVALID_OR_MISSING_SCORE
    return preferred, reason, score_valid


def apply_coding_quota(
    preferred_type: str,
    reason: str,
    code_streak: int,
    coding_quota_remaining: Optional[int],
    turns_remaining: Optional[int],
    coding_available: bool,
) -> tuple[str, str, bool]:
    """Soft coding-quota overlay on top of `decide_preferred_type`'s output.

    Preserves the existing quota semantics already used by
    `apps/backend/main.py::select_questions` (a minimum number of coding
    questions for the session) — this does not reinvent that mechanism, it
    only lets the per-turn type preference stay aware of it. Never overrides
    the hard `MAX_CODE_STREAK` constraint, never changes difficulty, and
    never forces repetition of an already-used question (those remain the
    Question Selector's responsibility, untouched here).

    Args:
        preferred_type (str): Output of `decide_preferred_type`.
        reason (str): Matching reason code from `decide_preferred_type`.
        code_streak (int): Number of consecutive finalized coding questions.
        coding_quota_remaining (int | None): Coding questions still owed
            this session, or None if no quota is configured (the default,
            unconstrained behavior).
        turns_remaining (int | None): Primary-question turns left,
            including the one being decided now.
        coding_available (bool): Whether an eligible, unseen coding
            question exists right now.

    Returns:
        tuple[str, str, bool]: `(preferred_type, reason, quota_infeasible)`.
    """
    if coding_quota_remaining is None or coding_quota_remaining <= 0:
        return preferred_type, reason, False

    is_last_window = turns_remaining is not None and turns_remaining <= coding_quota_remaining
    if is_last_window:
        if code_streak < MAX_CODE_STREAK and coding_available:
            return CODE, REASON_LAST_ELIGIBLE_CODING_OPPORTUNITY, False
        # Quota cannot be met without breaking the hard streak cap (or no
        # coding question is available) -- record it, never silently break
        # the streak rule or force an ineligible question.
        return preferred_type, reason, True

    # Not yet urgent: only annotate an already-coding preference. Never
    # preempt a more specific priority (e.g. LOW_SCORE_RECOVERY, PPO_EASIER)
    # just because a quota is outstanding — that is not yet the last chance.
    if preferred_type == CODE:
        return CODE, REASON_CODING_QUOTA, False
    return preferred_type, reason, False


def apply_availability(
    preferred_type: str,
    reason: str,
    code_streak: int,
    coding_available: bool,
    verbal_available: bool,
) -> tuple[Optional[str], str, bool, bool]:
    """Priority 1 / availability-and-eligibility: applied last, never
    before the preference is decided, and never by silently changing the
    served difficulty to "find" a type.

    Args:
        preferred_type (str): The type preferred before availability.
        reason (str): The reason code associated with `preferred_type`.
        code_streak (int): Number of consecutive finalized coding questions
            (re-checked here so an availability fallback can never violate
            the hard cap either — Case D).
        coding_available (bool): Whether an eligible, unseen coding
            question exists right now.
        verbal_available (bool): Whether an eligible, unseen verbal
            question exists right now.

    Returns:
        tuple[str | None, str, bool, bool]: `(selected_type, reason,
            fallback_occurred, eligible)`. `selected_type` is None only
            when neither type has an eligible question (`eligible=False`).
    """
    if not coding_available and not verbal_available:
        return None, REASON_NO_ELIGIBLE_QUESTION, False, False

    if preferred_type == CODE:
        if coding_available:
            return CODE, reason, False, True
        if verbal_available:
            return VERBAL, REASON_QUESTION_AVAILABILITY_FALLBACK, True, True
        return None, REASON_NO_ELIGIBLE_QUESTION, False, False

    # preferred_type == VERBAL
    if verbal_available:
        return VERBAL, reason, False, True
    if coding_available and code_streak < MAX_CODE_STREAK:
        return CODE, REASON_QUESTION_AVAILABILITY_FALLBACK, True, True
    # Only coding is available but the hard streak cap forbids it (Case D):
    # never silently serve a third consecutive coding question.
    return None, REASON_NO_ELIGIBLE_QUESTION, False, False


@dataclass
class QuestionTypeDecision:
    """Structured result of `decide_question_type`."""

    selected_type: Optional[str]   # "code" | "verbal" | None (no eligible question)
    preferred_type: str            # what the priority policy wanted, before availability
    reason: str                    # primary reason code for `selected_type`
    fallback: bool                 # True if selected_type != preferred_type due to availability
    eligible: bool                 # False => selected_type is None (Case E)
    score_valid: bool              # False => the input score was missing/invalid
    details: dict = field(default_factory=dict)  # full diagnostic record for logging/observability


def decide_question_type(
    code_streak: int,
    verbal_streak: int,
    score,
    applied_action: str,
    previous_type: str,
    coding_available: bool,
    verbal_available: bool,
    coding_quota_remaining: Optional[int] = None,
    turns_remaining: Optional[int] = None,
    proposed_action: Optional[str] = None,
) -> QuestionTypeDecision:
    """Centralized, deterministic code-vs-verbal decision for the next turn.

    Combines, in order: the priority preference (`decide_preferred_type`),
    the coding-quota overlay (`apply_coding_quota`), and the availability
    overlay (`apply_availability`). Difficulty is never read or written
    here — only `applied_action` (the difficulty action already decided and
    guardrail-approved elsewhere) is consulted, as an input, never altered.

    Args:
        code_streak (int): Consecutive finalized coding questions.
        verbal_streak (int): Consecutive finalized verbal questions.
        score: Most recently finalized, validated score (0-1).
        applied_action (str): Difficulty action actually applied after
            guardrails (never the raw PPO proposal).
        previous_type (str): Type of the most recently finalized question,
            or "".
        coding_available (bool): Whether an eligible, unseen coding
            question exists right now (at the actual served difficulty).
        verbal_available (bool): Whether an eligible, unseen verbal
            question exists right now (at the actual served difficulty).
        coding_quota_remaining (int | None): Coding questions still owed
            this session, or None if unconfigured.
        turns_remaining (int | None): Primary-question turns left,
            including this one.
        proposed_action (str | None): The raw PPO/heuristic proposal before
            guardrails, kept only for logging/analysis — never consulted
            for the decision itself.

    Returns:
        QuestionTypeDecision
    """
    preferred, reason, score_valid = decide_preferred_type(
        code_streak, verbal_streak, score, applied_action, previous_type,
    )
    preferred, reason, quota_infeasible = apply_coding_quota(
        preferred, reason, code_streak, coding_quota_remaining, turns_remaining, coding_available,
    )
    if quota_infeasible:
        reason = REASON_CODING_QUOTA_INFEASIBLE

    selected, final_reason, fallback, eligible = apply_availability(
        preferred, reason, code_streak, coding_available, verbal_available,
    )

    details = {
        "code_streak": int(code_streak),
        "verbal_streak": int(verbal_streak),
        "score": score,
        "score_valid": score_valid,
        "applied_action": applied_action,
        "proposed_action": proposed_action,
        "previous_type": previous_type,
        "coding_available": coding_available,
        "verbal_available": verbal_available,
        "coding_quota_remaining": coding_quota_remaining,
        "turns_remaining": turns_remaining,
        "quota_infeasible": quota_infeasible,
        "preferred_type": preferred,
    }

    return QuestionTypeDecision(
        selected_type=selected,
        preferred_type=preferred,
        reason=final_reason,
        fallback=fallback,
        eligible=eligible,
        score_valid=score_valid,
        details=details,
    )
