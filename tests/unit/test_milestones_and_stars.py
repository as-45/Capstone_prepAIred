"""
Phase 5 (derived milestone labels) and Phase 7 (derived star rating) tests.

Both are pure, read-only computations over already-finalized (score, difficulty)
data -- they must never themselves decide anything about live difficulty, and must
reproduce exactly from the same inputs (no hidden state, no randomness).

Run with:
    EVALUATOR_MOCK_MODE=1 pytest tests/unit/test_milestones_and_stars.py -v
"""

import pytest

from agents.orchestrator.interview_orchestrator import _compute_milestones, _compute_stars


def _qr(score, difficulty):
    return {"score": score, "difficulty": difficulty}


# ── Milestones ───────────────────────────────────────────────────────────────

def test_no_milestones_when_session_never_reaches_medium():
    q_results = [_qr(0.9, 1), _qr(0.85, 1), _qr(0.95, 1)]
    m = _compute_milestones(q_results)
    assert m["reached_medium"] is False
    assert m["reached_hard"] is False
    assert m["completed_easy"] is False
    assert m["completed_medium"] is False
    assert m["completed_hard"] is None


def test_completed_easy_requires_both_streak_and_rolling_average():
    # Two consecutive >=0.75 answers at difficulty>=2, but rolling avg of last 5 is low
    # because of earlier weak scores -- must NOT count as completed_easy.
    q_results = [_qr(0.1, 2), _qr(0.1, 2), _qr(0.1, 2), _qr(0.76, 2), _qr(0.77, 2)]
    m = _compute_milestones(q_results)
    rolling = (0.1 + 0.1 + 0.1 + 0.76 + 0.77) / 5
    assert rolling < 0.70
    assert m["completed_easy"] is False


def test_completed_easy_true_when_streak_and_rolling_average_both_satisfied():
    # Difficulty 2 satisfies completed_easy's eligibility floor (_MEDIUM_ELIGIBLE_DIFFICULTY,
    # the Easy tier's own ceiling -- these are Easy-tier answers being aced), but does
    # NOT by itself mean "reached_medium" (which requires the Medium tier itself, >=3) --
    # acing Easy is exactly the condition that gets you promoted TO Medium, not evidence
    # you were already served Medium questions.
    q_results = [_qr(0.72, 2), _qr(0.70, 2), _qr(0.71, 2), _qr(0.80, 2), _qr(0.78, 2)]
    m = _compute_milestones(q_results)
    assert m["reached_medium"] is False
    assert m["completed_easy"] is True


def test_reached_medium_requires_the_medium_tier_itself_not_just_easy_eligibility():
    # Regression test: _MEDIUM_ELIGIBLE_DIFFICULTY (2, Easy tier's own ceiling) must
    # never be confused with _MEDIUM_TIER_DIFFICULTY (3, Medium tier itself). Before
    # this fix, any answer served at the baseline's own Easy-tier difficulty (2) was
    # misreported as "reached_medium", firing a misleading "Medium difficulty reached"
    # celebration during what was still baseline calibration.
    q_results = [_qr(0.95, 2), _qr(0.95, 2)]
    m = _compute_milestones(q_results)
    assert m["reached_medium"] is False
    q_results_at_three = [_qr(0.95, 3)]
    assert _compute_milestones(q_results_at_three)["reached_medium"] is True


def test_a_single_strong_answer_is_not_enough_streak_must_be_consecutive():
    q_results = [_qr(0.80, 2), _qr(0.30, 2), _qr(0.90, 2)]  # strong, weak, strong -- never consecutive
    m = _compute_milestones(q_results)
    assert m["completed_easy"] is False


def test_served_difficulty_below_eligibility_does_not_count_even_with_high_scores():
    # Strong consecutive scores, but served at difficulty 1 (below the >=2 eligibility
    # for Easy->Medium) -- must not count.
    q_results = [_qr(0.90, 1), _qr(0.95, 1), _qr(0.92, 1), _qr(0.91, 1), _qr(0.93, 1)]
    m = _compute_milestones(q_results)
    assert m["completed_easy"] is False
    assert m["reached_medium"] is False


def test_completed_medium_uses_the_075_rolling_threshold_and_difficulty_3():
    q_results = [_qr(0.70, 3), _qr(0.72, 3), _qr(0.78, 3), _qr(0.90, 3), _qr(0.92, 3)]
    rolling = (0.70 + 0.72 + 0.78 + 0.90 + 0.92) / 5
    assert rolling >= 0.75
    m = _compute_milestones(q_results)
    assert m["completed_medium"] is True
    assert m["reached_hard"] is False  # never served difficulty >= 4


def test_reached_hard_is_purely_descriptive_of_served_difficulty():
    q_results = [_qr(0.40, 4)]  # weak score, but still actually served at the Hard tier
    m = _compute_milestones(q_results)
    assert m["reached_hard"] is True
    assert m["completed_medium"] is False  # no qualifying streak


def test_missing_difficulty_entries_are_skipped_not_crashing():
    q_results = [_qr(0.9, None), _qr(0.95, 2), _qr(0.92, 2)]
    m = _compute_milestones(q_results)  # must not raise
    assert isinstance(m["reached_medium"], bool)


# ── Stars ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("score,expected", [
    (0.699, 0), (0.700, 1), (0.849, 1), (0.850, 2), (0.949, 2), (0.950, 3),
])
def test_star_boundaries_are_exact_and_inclusive_on_lower_bound(score, expected):
    assert _compute_stars(score, is_coding=False) == expected


def test_coding_three_stars_requires_full_test_pass():
    # 3/4 tests passed, score 0.75 -> 1 star regardless of the coding gate.
    assert _compute_stars(0.75, is_coding=True, tests_passed=3, tests_total=4) == 1
    # 4/4 passed and validated score 0.95 -> 3 stars.
    assert _compute_stars(0.95, is_coding=True, tests_passed=4, tests_total=4) == 3


def test_injected_high_score_with_incomplete_tests_cannot_reach_three_stars():
    # A validated score of 0.99 but one required test failed -- capped at 2, not 3.
    assert _compute_stars(0.99, is_coding=True, tests_passed=3, tests_total=4) == 2


def test_coding_gate_does_not_apply_to_verbal_answers():
    assert _compute_stars(0.97, is_coding=False, tests_passed=None, tests_total=None) == 3


def test_coding_three_stars_requires_a_nonempty_test_suite():
    # tests_total=0 (no test suite at all) must not accidentally satisfy "full pass".
    assert _compute_stars(0.99, is_coding=True, tests_passed=0, tests_total=0) == 2
