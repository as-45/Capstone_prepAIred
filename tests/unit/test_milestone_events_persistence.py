"""
Phase 7 tests: milestone-event persistence/idempotency at the database layer, and
the orchestrator's real-time hook that detects+persists newly-achieved milestones
at the authoritative finalization point.

Run with:
    EVALUATOR_MOCK_MODE=1 pytest tests/unit/test_milestone_events_persistence.py -v
"""

from __future__ import annotations

import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

from agents.orchestrator.interview_orchestrator import InterviewOrchestrator
from services.storage.database import (
    acknowledge_milestone_event,
    create_milestone_event,
    get_milestone_events,
    get_or_create_candidate,
    init_db,
)


@pytest.fixture
def temp_db(tmp_path: Path):
    db_file = tmp_path / "test_prepaired.db"
    init_db(db_file)
    return db_file


# ── Database layer ───────────────────────────────────────────────────────────

def test_create_milestone_event_is_idempotent(temp_db: Path):
    """Creating the same session+milestone_key twice must not create a second row --
    the second call reports is_new=False and returns the original event."""
    e1 = create_milestone_event("cand1", "sess1", "completed_easy", db_path=temp_db)
    assert e1["is_new"] is True

    e2 = create_milestone_event("cand1", "sess1", "completed_easy", db_path=temp_db)
    assert e2["is_new"] is False
    assert e2["id"] == e1["id"]

    events = get_milestone_events("sess1", db_path=temp_db)
    assert len(events) == 1


def test_different_milestone_keys_create_separate_events(temp_db: Path):
    create_milestone_event("cand1", "sess1", "completed_easy", db_path=temp_db)
    create_milestone_event("cand1", "sess1", "completed_medium", db_path=temp_db)
    events = get_milestone_events("sess1", db_path=temp_db)
    assert {e["milestone_key"] for e in events} == {"completed_easy", "completed_medium"}


def test_acknowledge_is_idempotent_and_preserves_first_timestamp(temp_db: Path):
    e = create_milestone_event("cand1", "sess1", "reached_hard", db_path=temp_db)
    assert e["acknowledged_at"] is None

    acked = acknowledge_milestone_event(e["id"], db_path=temp_db)
    assert acked["acknowledged_at"] is not None
    first_ts = acked["acknowledged_at"]

    acked_again = acknowledge_milestone_event(e["id"], db_path=temp_db)
    assert acked_again["acknowledged_at"] == first_ts  # not overwritten


def test_acknowledge_unknown_event_returns_none(temp_db: Path):
    assert acknowledge_milestone_event(str(uuid.uuid4()), db_path=temp_db) is None


def test_events_survive_across_connections_restart_simulation(temp_db: Path):
    """A fresh `get_connection` (simulating a backend restart, where no in-memory
    state survives) must still see previously-persisted events."""
    create_milestone_event("cand1", "sess1", "completed_easy", db_path=temp_db)
    # New "process" reads with no shared Python state at all, just the DB file.
    events = get_milestone_events("sess1", db_path=temp_db)
    assert len(events) == 1
    assert events[0]["milestone_key"] == "completed_easy"


# ── Orchestrator real-time hook ──────────────────────────────────────────────

def _code_q(qid, diff):
    return {"id": qid, "text": f"Q{qid}", "topic": "arrays", "difficulty": diff, "type": "verbal"}


@pytest.mark.asyncio
async def test_finalizing_a_qualifying_turn_persists_a_milestone_event(temp_db: Path):
    """Two consecutive finalized >=0.75 answers at difficulty>=2 with a high rolling
    average must persist a 'completed_easy' event by the time next_question returns,
    and the event must already be in the DB (not just in-memory) at that point."""
    with patch("services.storage.database.DEFAULT_DB_PATH", temp_db):
        cand = get_or_create_candidate("milestone_live@test.com", "Milestone Tester", db_path=temp_db)
        cid = cand["id"]

        o = InterviewOrchestrator(
            session_id=str(uuid.uuid4()),
            candidate={"id": cid, "email": "milestone_live@test.com", "name": "Milestone Tester", "experience": "intermediate"},
            config={"num_questions": 3, "duration_minutes": 15},
            evaluator_fn=lambda *a, **k: {
                "final_score": 0.80, "grade": "A", "justification": "x",
                "covered_concepts": [], "missing_concepts": [], "incorrect_claims": [],
                "strong_points": [], "communication_tips": [], "score_breakdown": {},
            },
        )
        # Served at difficulty 3 (the Medium tier itself, _MEDIUM_TIER_DIFFICULTY) --
        # not 2, which is the Easy tier's own ceiling (_MEDIUM_ELIGIBLE_DIFFICULTY,
        # used only for the completed_easy promotion-eligibility check, not for
        # "reached_medium"; see _compute_milestones). num_questions=3 keeps
        # baseline_min at 0 (baseline disabled, baseline_complete=True from the
        # start), so these answers are never excluded as baseline-phase either.
        o._question_queue = [_code_q("q0", 3), _code_q("q1", 3), _code_q("q2", 3)]
        o._state["questions"] = list(o._question_queue)
        o._select_questions_fn = None  # keep this exact synthetic queue; no RL-triggered re-selection
        await o.start()

        await o.handle_voice_answer("answer one", "q0")
        res = await o.handle_next_question()  # finalizes q0 -- served at diff>=3, so
        # "reached_medium" (purely descriptive of served difficulty) fires immediately,
        # but "completed_easy" (needs a 2-answer streak) must not fire yet.
        first_keys = {e["milestone_key"] for e in res.get("milestone_events", [])}
        assert "completed_easy" not in first_keys
        assert "reached_medium" in first_keys

        await o.handle_voice_answer("answer two", "q1")
        res2 = await o.handle_next_question()  # finalizes q1 -- now 2 consecutive >=0.75 @ diff>=3

        keys = {e["milestone_key"] for e in res2.get("milestone_events", [])}
        assert "completed_easy" in keys

        # Durably persisted, not just returned in-memory.
        db_events = get_milestone_events(o._state["id"], db_path=temp_db)
        assert any(e["milestone_key"] == "completed_easy" for e in db_events)


@pytest.mark.asyncio
async def test_duplicate_next_question_does_not_reissue_the_same_milestone(temp_db: Path):
    """handle_next_question is documented idempotent on duplicate events -- calling
    it again after it already finalized a turn must not re-report (or re-persist) a
    milestone that was already achieved."""
    with patch("services.storage.database.DEFAULT_DB_PATH", temp_db):
        cand = get_or_create_candidate("milestone_dup@test.com", "Dup Tester", db_path=temp_db)
        cid = cand["id"]

        o = InterviewOrchestrator(
            session_id=str(uuid.uuid4()),
            candidate={"id": cid, "email": "milestone_dup@test.com", "name": "Dup Tester", "experience": "intermediate"},
            config={"num_questions": 3, "duration_minutes": 15},
            evaluator_fn=lambda *a, **k: {
                "final_score": 0.80, "grade": "A", "justification": "x",
                "covered_concepts": [], "missing_concepts": [], "incorrect_claims": [],
                "strong_points": [], "communication_tips": [], "score_breakdown": {},
            },
        )
        o._question_queue = [_code_q("q0", 2), _code_q("q1", 2), _code_q("q2", 2)]
        o._state["questions"] = list(o._question_queue)
        o._select_questions_fn = None  # keep this exact synthetic queue; no RL-triggered re-selection
        await o.start()
        await o.handle_voice_answer("one", "q0")
        await o.handle_next_question()
        await o.handle_voice_answer("two", "q1")
        res = await o.handle_next_question()
        assert any(e["milestone_key"] == "completed_easy" for e in res.get("milestone_events", []))

        # pending_next is now False (already advanced) -- a duplicate call is a no-op
        # per handle_next_question's own documented behavior.
        dup_res = await o.handle_next_question()
        assert dup_res.get("milestone_events", []) == [] or not any(
            e["milestone_key"] == "completed_easy" for e in dup_res.get("milestone_events", [])
        )

        db_events = [e for e in get_milestone_events(o._state["id"], db_path=temp_db) if e["milestone_key"] == "completed_easy"]
        assert len(db_events) == 1  # never duplicated in the DB


@pytest.mark.asyncio
async def test_baseline_phase_answers_never_trigger_reached_medium_even_at_qualifying_difficulty(temp_db: Path):
    """Regression test for the reported bug: a question served under the FIXED
    baseline calibration schedule (e.g. _baseline_phase_difficulty's Q2+ = 3, the
    Medium tier itself) must not fire "reached_medium" -- nothing was adaptively
    "reached" yet, RL/guardrails have not taken over. The milestone must only
    fire once an answer is served post-baseline (baseline_complete=True), i.e.
    genuinely under adaptive control, matching the project's plan: baseline
    calibrates on the first questions, then RL decides difficulty from then on,
    and only THAT phase's progression is ever celebrated."""
    with patch("services.storage.database.DEFAULT_DB_PATH", temp_db):
        cand = get_or_create_candidate("baseline_phase@test.com", "Baseline Tester", db_path=temp_db)
        cid = cand["id"]

        o = InterviewOrchestrator(
            session_id=str(uuid.uuid4()),
            candidate={"id": cid, "email": "baseline_phase@test.com", "name": "Baseline Tester", "experience": "intermediate"},
            # num_questions=15 -> demo_rl mode -> baseline_min=2, baseline_max=3,
            # baseline_complete starts False, exactly like a real live session.
            config={"num_questions": 15, "duration_minutes": 30},
        )
        assert o._state["baseline_complete"] is False

        # Q1: baseline's own Easy-tier difficulty (2). Still baseline (answered_main=1 < baseline_min=2).
        q0 = _code_q("q0", 2)
        o._question_queue = [q0]
        o._state["questions"] = [q0]
        o._update_session_state(q0, 0.95, {"status": "evaluated"}, transcript="t")
        assert o._state["answers"][-1]["baseline_phase"] is True
        assert o._state["baseline_complete"] is False  # still baseline after this one answer

        # Q2: baseline's own Medium-tier probe (3), per _baseline_phase_difficulty's
        # documented "Q1=easy(2), Q2+=mid(3)" schedule -- numerically qualifies for
        # "reached_medium" by value, but must NOT count: baseline_complete is still
        # False at the moment this answer is recorded (manually confirmed below,
        # mirroring what _adapt_difficulty would do after 2 baseline answers without
        # a strong/consistent signal -- see _baseline_established).
        q1 = _code_q("q1", 3)
        o._question_queue.append(q1)
        o._state["questions"].append(q1)
        o._update_session_state(q1, 0.95, {"status": "evaluated"}, transcript="t")
        assert o._state["answers"][-1]["baseline_phase"] is True

        milestones_during_baseline = o._check_and_persist_new_milestones()
        assert not any(e["milestone_key"] == "reached_medium" for e in milestones_during_baseline)
        assert "reached_medium" not in o._state.get("milestones_achieved", set())

        # Now baseline genuinely completes (simulating what _adapt_difficulty does)
        # and a real post-baseline, RL-driven answer is served at the Medium tier.
        o._state["baseline_complete"] = True
        q2 = _code_q("q2", 3)
        o._question_queue.append(q2)
        o._state["questions"].append(q2)
        o._update_session_state(q2, 0.95, {"status": "evaluated"}, transcript="t")
        assert o._state["answers"][-1]["baseline_phase"] is False

        milestones_after_baseline = o._check_and_persist_new_milestones()
        assert any(e["milestone_key"] == "reached_medium" for e in milestones_after_baseline)


@pytest.mark.asyncio
async def test_skip_question_never_creates_a_milestone():
    """A skipped question scores 0.0 and is never appended to answers at all --
    it must never, by itself, be able to trigger a milestone."""
    o = InterviewOrchestrator(
        "sid", {"id": "c1", "experience": "intermediate"}, {"num_questions": 2, "duration_minutes": 15},
    )
    o._question_queue = [_code_q("q0", 2), _code_q("q1", 2)]
    o._state["questions"] = list(o._question_queue)
    o._select_questions_fn = None  # keep this exact synthetic queue; no RL-triggered re-selection
    await o.start()
    res = await o.skip_question("q0")
    assert "milestone_events" not in res or not res.get("milestone_events")
