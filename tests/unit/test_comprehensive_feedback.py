"""
Tests for the comprehensive-feedback feature: Qwen-generated, three-stage
(original + follow-up 1 + follow-up 2) feedback triggered ONLY when a
candidate completes the second follow-up, implemented across:

  - services/qwen/app.py (prompt builder, validator, deterministic fallback,
    endpoint) -- covered separately via direct unit tests there.
  - agents/orchestrator/interview_orchestrator.py (trigger detection, chain
    assembly, background generation, delivery) -- covered here.
  - services/storage/database.py (idempotent persistence) -- covered here
    via the orchestrator's real calls, against a temp DB.

Run with:
    EVALUATOR_MOCK_MODE=1 pytest tests/unit/test_comprehensive_feedback.py -v
"""
import asyncio
import functools
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))  # repo root

from services.storage import database as db
from agents.orchestrator.interview_orchestrator import InterviewOrchestrator


def _q(id_, diff=3, topic="pointers", qtype="verbal", parent=None):
    q = {"id": id_, "text": f"Q{id_}", "topic": topic, "difficulty": diff, "type": qtype}
    if parent:
        q["parent_question_id"] = parent
    return q


def _orch(n=3):
    o = InterviewOrchestrator(
        "sid1",
        {"id": "cand1", "experience": "intermediate"},
        {"c_topics": ["pointers"], "duration_minutes": 30, "num_questions": n,
         "interview_mode": "standard", "baseline_questions": None},
    )
    o._state["id"] = "sid1"
    o._question_queue = [_q(f"q{i}") for i in range(n)]
    o._state["questions"] = list(o._question_queue)
    return o


def _fb(score, missing=None, incorrect=None):
    return {"status": "evaluated", "grade": "Average", "covered_concepts": [], "missing_concepts": missing or [], "incorrect_claims": incorrect or []}


# ─── A. Trigger detection ──────────────────────────────────────────────────

def test_no_trigger_on_original_answer():
    o = _orch()
    o._update_session_state(o._question_queue[0], 0.9, _fb(0.9), transcript="t")
    assert "pending_comprehensive_feedback_root" not in o._state


def test_no_trigger_after_only_first_followup():
    o = _orch()
    o._update_session_state(o._question_queue[0], 0.4, _fb(0.4, missing=["x"]), transcript="t")
    fu1 = _q("fu1", qtype="verbal", parent="q0")
    o._question_queue.insert(1, fu1)
    o._update_session_state(fu1, 0.5, _fb(0.5, missing=["y"]), transcript="t")
    assert o._state.get("pending_comprehensive_feedback_root") is None
    assert o._state["consecutive_followups"] == 1


def test_trigger_fires_exactly_on_second_followup():
    o = _orch()
    o._update_session_state(o._question_queue[0], 0.4, _fb(0.4, missing=["x"]), transcript="t")
    fu1 = _q("fu1", qtype="verbal", parent="q0")
    o._question_queue.insert(1, fu1)
    o._update_session_state(fu1, 0.5, _fb(0.5, missing=["y"]), transcript="t")
    fu2 = _q("fu2", qtype="verbal", parent="fu1")
    o._question_queue.insert(2, fu2)
    o._update_session_state(fu2, 0.95, _fb(0.95), transcript="t")
    assert o._state.get("pending_comprehensive_feedback_root") == "q0"


def test_trigger_does_not_fire_on_infra_failure():
    o = _orch()
    o._update_session_state(o._question_queue[0], 0.4, _fb(0.4, missing=["x"]), transcript="t")
    fu1 = _q("fu1", qtype="verbal", parent="q0")
    o._question_queue.insert(1, fu1)
    o._update_session_state(fu1, 0.5, _fb(0.5, missing=["y"]), transcript="t")
    fu2 = _q("fu2", qtype="code", parent="fu1")
    o._question_queue.insert(2, fu2)
    o._update_session_state(fu2, 0.0, {"status": "sandbox_error", "error": "docker unreachable"}, code="x")
    assert o._state.get("pending_comprehensive_feedback_root") is None


def test_skip_does_not_arm_trigger():
    """_count_skipped_turn (a different code path) must never arm the trigger --
    a skipped follow-up 2 never went through evaluation."""
    o = _orch()
    o._update_session_state(o._question_queue[0], 0.4, _fb(0.4, missing=["x"]), transcript="t")
    fu1 = _q("fu1", qtype="verbal", parent="q0")
    o._question_queue.insert(1, fu1)
    o._update_session_state(fu1, 0.5, _fb(0.5, missing=["y"]), transcript="t")
    fu2 = _q("fu2", qtype="verbal", parent="fu1")
    o._question_queue.insert(2, fu2)
    o._count_skipped_turn(fu2)
    assert o._state["consecutive_followups"] == 2
    assert o._state.get("pending_comprehensive_feedback_root") is None


# ─── B. Root-finding and chain assembly ────────────────────────────────────

def test_find_root_question_id_walks_two_hop_chain():
    o = _orch()
    fu1 = _q("fu1", qtype="verbal", parent="q0")
    fu2 = _q("fu2", qtype="verbal", parent="fu1")
    o._question_queue += [fu1, fu2]
    assert o._find_root_question_id("fu2") == "q0"
    assert o._find_root_question_id("fu1") == "q0"
    assert o._find_root_question_id("q0") == "q0"


def test_build_comprehensive_feedback_request_assembles_all_three_stages():
    o = _orch()
    o._update_session_state(o._question_queue[0], 0.4, _fb(0.4, missing=["open addressing"]), transcript="orig answer")
    fu1 = _q("fu1", qtype="verbal", parent="q0")
    o._question_queue.insert(1, fu1)
    o._update_session_state(fu1, 0.5, _fb(0.5, missing=["load factor"]), transcript="fu1 answer")
    fu2 = _q("fu2", qtype="verbal", parent="fu1")
    o._question_queue.insert(2, fu2)
    o._update_session_state(fu2, 0.95, _fb(0.95), transcript="fu2 answer")

    payload = o._build_comprehensive_feedback_request("q0")
    assert payload is not None
    assert payload["question_type"] == "verbal"
    assert payload["original"]["answer_text"] == "orig answer"
    assert payload["followup_1"]["answer_text"] == "fu1 answer"
    assert payload["followup_2"]["answer_text"] == "fu2 answer"
    assert payload["original"]["missing_concepts"] == ["open addressing"]
    # q0 was wrong first try, correct on fu2 -> 1.5 credits (existing credit rule).
    assert payload["credits_earned"] == 1.5


def test_build_comprehensive_feedback_request_none_if_chain_incomplete():
    o = _orch()
    o._update_session_state(o._question_queue[0], 0.9, _fb(0.9), transcript="t")
    assert o._build_comprehensive_feedback_request("q0") is None


# ─── C. Retry/rollback must not leave a stale trigger armed ───────────────

def test_retry_of_second_followup_rollback_clears_trigger():
    o = _orch()
    o._update_session_state(o._question_queue[0], 0.4, _fb(0.4, missing=["x"]), transcript="t")
    fu1 = _q("fu1", qtype="verbal", parent="q0")
    o._question_queue.insert(1, fu1)
    o._update_session_state(fu1, 0.5, _fb(0.5, missing=["y"]), transcript="t")

    fu2 = _q("fu2", qtype="verbal", parent="fu1")
    o._question_queue.insert(2, fu2)
    o._current_q_index = 2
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
        "pending_comprehensive_feedback_root": o._state.get("pending_comprehensive_feedback_root"),
    }
    o._update_session_state(fu2, 0.95, _fb(0.95), transcript="first try")
    assert o._state.get("pending_comprehensive_feedback_root") == "q0"

    # Retry: rollback must undo the tentatively-armed trigger.
    o._rollback_tentative_attempt()
    assert o._state.get("pending_comprehensive_feedback_root") is None
    assert o._state["consecutive_followups"] == 1


# ─── D. Background generation + idempotent persistence + delivery ────────

@pytest.mark.asyncio
async def test_generate_background_persists_and_delivers_once(tmp_path):
    db_file = tmp_path / "test_comprehensive.db"
    db.init_db(str(db_file))

    o = _orch()
    o._update_session_state(o._question_queue[0], 0.4, _fb(0.4, missing=["x"]), transcript="orig")
    fu1 = _q("fu1", qtype="verbal", parent="q0")
    o._question_queue.insert(1, fu1)
    o._update_session_state(fu1, 0.5, _fb(0.5, missing=["y"]), transcript="fu1")
    fu2 = _q("fu2", qtype="verbal", parent="fu1")
    o._question_queue.insert(2, fu2)
    o._update_session_state(fu2, 0.95, _fb(0.95), transcript="fu2")
    root = o._state.pop("pending_comprehensive_feedback_root")
    assert root == "q0"

    claim = functools.partial(db.claim_comprehensive_feedback_slot, db_path=str(db_file))
    save = functools.partial(db.save_comprehensive_feedback, db_path=str(db_file))
    with patch("services.storage.database.claim_comprehensive_feedback_slot", claim), \
         patch("services.storage.database.save_comprehensive_feedback", save):
        # No Qwen microservice is running in this test -> httpx calls fail ->
        # falls through to the local deterministic fallback synthesizer.
        await o._generate_comprehensive_feedback_background(root)

    row = db.get_comprehensive_feedback("sid1", "q0", db_path=str(db_file))
    assert row is not None
    assert row["status"] == "completed"
    assert "overall_summary" in row["report"]

    delivered = o._check_and_deliver_comprehensive_feedback()
    assert delivered is not None
    assert delivered["question_id"] == "q0"
    assert delivered["status"] == "completed"
    assert "overall_summary" in delivered["report"]

    # Delivered exactly once -- a second poll (e.g. the next turn) gets nothing new.
    assert o._check_and_deliver_comprehensive_feedback() is None

    # Idempotency: a duplicate trigger (reconnect) must not regenerate or overwrite.
    with patch("services.storage.database.claim_comprehensive_feedback_slot", claim), \
         patch("services.storage.database.save_comprehensive_feedback", save):
        await o._generate_comprehensive_feedback_background(root)
    row2 = db.get_comprehensive_feedback("sid1", "q0", db_path=str(db_file))
    assert row2["report"] == row["report"]  # unchanged, not regenerated


def test_handle_next_question_immediately_marks_generating_before_background_completes():
    """Part 7.2's lifecycle: the client must learn generation has STARTED
    right away (a 'generating' push), not just silently wait for the final
    report -- this is checked synchronously, before the background task (which
    we don't await here) has any chance to run."""
    o = _orch()
    o._update_session_state(o._question_queue[0], 0.4, _fb(0.4, missing=["x"]), transcript="t")
    fu1 = _q("fu1", qtype="verbal", parent="q0")
    o._question_queue.insert(1, fu1)
    o._update_session_state(fu1, 0.5, _fb(0.5, missing=["y"]), transcript="t")
    fu2 = _q("fu2", qtype="verbal", parent="fu1")
    o._question_queue.insert(2, fu2)
    o._current_q_index = 2
    o._pre_attempt_state = None
    o._state["pending_next"] = True
    o._update_session_state(fu2, 0.95, _fb(0.95), transcript="t")
    assert o._state.get("pending_comprehensive_feedback_root") == "q0"

    # Patch out the actual async generation so this test stays synchronous and
    # fast -- only the immediate "generating" marker is under test here.
    async def _noop(_self, _root):
        return None
    with patch.object(InterviewOrchestrator, "_generate_comprehensive_feedback_background", _noop):
        import asyncio
        asyncio.run(o.handle_next_question())

    delivered = o._check_and_deliver_comprehensive_feedback()
    assert delivered == {"question_id": "q0", "status": "generating", "report": None}


@pytest.mark.asyncio
async def test_background_generation_failure_delivers_failed_status(tmp_path):
    """If the answer chain is somehow incomplete when generation runs (a
    defensive edge case), the client must be told 'failed' explicitly --
    never left waiting forever with no terminal state."""
    db_file = tmp_path / "test_fail.db"
    db.init_db(str(db_file))
    o = _orch()
    # Deliberately incomplete chain: only the original was ever answered.
    o._update_session_state(o._question_queue[0], 0.9, _fb(0.9), transcript="orig")

    claim = functools.partial(db.claim_comprehensive_feedback_slot, db_path=str(db_file))
    save = functools.partial(db.save_comprehensive_feedback, db_path=str(db_file))
    with patch("services.storage.database.claim_comprehensive_feedback_slot", claim), \
         patch("services.storage.database.save_comprehensive_feedback", save):
        await o._generate_comprehensive_feedback_background("q0")

    row = db.get_comprehensive_feedback("sid1", "q0", db_path=str(db_file))
    assert row["status"] == "failed"

    delivered = o._check_and_deliver_comprehensive_feedback()
    assert delivered == {"question_id": "q0", "status": "failed", "report": None}
