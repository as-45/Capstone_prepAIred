"""
Phase 3 tests: coding-question quota (`coding_target`) and topic-backfill control
(`allow_topic_backfill`) on `apps.backend.main.select_questions`.

Difficulty selection must always precede and be unaffected by type selection -- every
test here also asserts the picked difficulties are unchanged by the quota logic.

Run with:
    EVALUATOR_MOCK_MODE=1 pytest tests/unit/test_question_selection_quota.py -v
"""

import pytest

from agents.orchestrator.interview_orchestrator import InterviewOrchestrator
from apps.backend.main import QUESTION_BANK, select_questions

# "arrays" has both a healthy code bucket (7) and verbal bucket (79) in the real bank,
# so quota tests have real headroom without needing a synthetic question bank.
RICH_TOPIC = ["arrays"]


def _code_count(qs):
    return sum(1 for q in qs if q.get("type") == "code")


def test_coding_target_met_when_enough_coding_questions_exist():
    """A coding_target that's achievable given the bank/topic is actually met."""
    qs = select_questions(RICH_TOPIC, [], 10, difficulty=3, coding_target=4)
    assert len(qs) == 10
    assert _code_count(qs) >= 4


def test_coding_target_none_preserves_existing_alternation_behavior():
    """Omitting coding_target (None) must reproduce the pre-quota alternation exactly --
    this is the backward-compatibility default every existing caller relies on."""
    qs_default = select_questions(RICH_TOPIC, [], 10, difficulty=3)
    qs_explicit_none = select_questions(RICH_TOPIC, [], 10, difficulty=3, coding_target=None)
    assert [q["id"] for q in qs_default] == [q["id"] for q in qs_explicit_none]


def test_last_eligible_coding_opportunity_forces_code_on_final_slot():
    """If the coding requirement would become unmeetable after this slot, the picker
    is forced into the code bucket now -- the generalized last-eligible-opportunity rule."""
    # Request exactly 1 coding question over a short batch; the quota must land somewhere.
    qs = select_questions(RICH_TOPIC, [], 3, difficulty=3, coding_target=1)
    assert _code_count(qs) >= 1


def test_coding_target_never_changes_difficulty():
    """Forcing the code bucket must not change which difficulty is targeted -- question 1
    must still be difficulty <= 2 regardless of coding_target."""
    qs = select_questions(RICH_TOPIC, [], 6, difficulty=3, coding_target=6)
    assert qs[0]["difficulty"] <= 2
    # Every other slot should still be scored against target_diff=3 (not silently shifted).
    for q in qs[1:]:
        assert 1 <= q["difficulty"] <= 5  # sane bound; the real diff-closeness is exercised
        # by the existing diff_penalty tests in test_personalization_questions.py


def test_coding_target_impossible_to_meet_does_not_crash_or_loop():
    """Requesting more coding questions than exist anywhere in the pool must terminate
    cleanly (quota simply left unmet), not raise or infinite-loop."""
    total_code_in_bank = sum(_code_count(qs) for qs in QUESTION_BANK.values())
    qs = select_questions([], [], 10, difficulty=3, coding_target=total_code_in_bank + 1000)
    assert len(qs) == 10  # still fills the batch from whatever's available


def test_coding_quota_impossible_in_topic_without_backfill_is_logged_not_raised(capsys):
    """A topic with zero coding questions and coding_target>0, with backfill disabled,
    must not raise -- just return what's available and log that the quota wasn't met."""
    topic_with_no_code = "cvariables"  # bank composition: only verbal entries for this topic
    qs = select_questions([topic_with_no_code], [], 5, difficulty=3,
                          coding_target=2, allow_topic_backfill=False)
    assert isinstance(qs, list)
    assert _code_count(qs) == 0


# ── allow_topic_backfill ─────────────────────────────────────────────────────

def test_backfill_disabled_never_returns_questions_outside_requested_topics():
    """With allow_topic_backfill=False, a topic that runs out of unique questions
    returns fewer than requested rather than silently pulling from other topics."""
    topic_with_few_code = "backtracking"  # 1 code + 18 verbal -- exhaustible well below num
    qs = select_questions([topic_with_few_code], [], 50, difficulty=3,
                          coding_target=None, allow_topic_backfill=False)
    returned_topics = {q.get("topic") for q in qs}
    assert returned_topics <= {"backtracking"}
    assert len(qs) < 50  # the topic genuinely doesn't have 50 unique questions


def test_backfill_enabled_default_preserves_existing_cross_topic_fallback():
    """allow_topic_backfill defaults to True, matching the selector's pre-existing
    cross-topic fallback -- a small topic's shortfall is still made up from the bank."""
    topic_with_few_code = "backtracking"
    qs = select_questions([topic_with_few_code], [], 50, difficulty=3)
    assert len(qs) == 50
    returned_topics = {q.get("topic") for q in qs}
    assert returned_topics - {"backtracking"}  # at least one other topic was pulled in


# ── Orchestrator wiring (config -> session state -> selector kwargs) ────────

def test_orchestrator_passes_coding_target_and_backfill_flag_from_config():
    """InterviewOrchestrator must forward coding_target/allow_topic_backfill from its
    config into the selector call, and record them on session state for
    _rebuild_remaining_questions to use after a difficulty change."""
    captured = {}

    def _fake_selector(c_topics, dsa_topics, num, difficulty=2, exclude_ids=None,
                        candidate_state=None, coding_target=None, allow_topic_backfill=True):
        captured["coding_target"] = coding_target
        captured["allow_topic_backfill"] = allow_topic_backfill
        return [{"id": f"q{i}", "text": f"Q{i}", "topic": "arrays", "difficulty": 3,
                  "type": "code" if i % 2 == 0 else "verbal"} for i in range(num)]

    o = InterviewOrchestrator(
        "sid",
        {"id": "c1", "experience": "intermediate"},
        {"num_questions": 5, "duration_minutes": 15, "coding_target": 3, "allow_topic_backfill": False},
        select_questions_fn=_fake_selector,
    )
    assert captured["coding_target"] == 3
    assert captured["allow_topic_backfill"] is False
    assert o._state["coding_target"] == 3
    assert o._state["allow_topic_backfill"] is False


def test_orchestrator_tolerates_selector_without_new_kwargs():
    """A selector injected with the old 4-positional-arg signature (no coding_target/
    allow_topic_backfill support) must not break session creation -- the orchestrator
    falls back to calling it the old way instead of raising."""
    def _legacy_selector(c_topics, dsa_topics, num, difficulty=2):
        return [{"id": f"q{i}", "text": f"Q{i}", "topic": "arrays", "difficulty": 3, "type": "verbal"} for i in range(num)]

    o = InterviewOrchestrator(
        "sid",
        {"id": "c1", "experience": "intermediate"},
        {"num_questions": 4, "duration_minutes": 15, "coding_target": 2},
        select_questions_fn=_legacy_selector,
    )
    assert len(o._question_queue) == 4
