"""
Phase 1/2 hardening tests for the C-submission pipeline:
  - hidden test-case redaction in the client-facing question payload
  - duplicate/stale submission idempotency (client_submission_id, stale question_id)
  - the bounded execution cache in apps/backend/main.py

Run with:
    EVALUATOR_MOCK_MODE=1 pytest tests/unit/test_c_submission_idempotency.py -v
"""

from __future__ import annotations

import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

from agents.orchestrator.interview_orchestrator import InterviewOrchestrator
from services.storage.database import get_or_create_candidate, get_question_attempts, init_db


def _coding_question(qid="q_code_1", diff=3):
    return {
        "id": qid,
        "text": "Write a function that sums two integers.",
        "topic": "cvariables",
        "difficulty": diff,
        "type": "code",
        "test_cases": [
            {"id": "tc_public_1", "input": "3 4\n", "expected": "7\n", "is_hidden": False, "is_mandatory": True},
            {"id": "tc_hidden_1", "input": "100 250\n", "expected": "350\n", "is_hidden": True, "is_mandatory": False},
        ],
    }


def _orch(n=2):
    o = InterviewOrchestrator(
        "sid",
        {"id": "c1", "experience": "intermediate"},
        {"num_questions": n, "duration_minutes": 15},
    )
    o._question_queue = [_coding_question(f"q_code_{i}") for i in range(n)]
    o._state["questions"] = list(o._question_queue)
    o._select_questions_fn = None  # keep this exact synthetic queue; no RL-triggered re-selection
    return o


# ── Hidden test-case redaction ───────────────────────────────────────────────

def test_decorated_question_payload_redacts_hidden_test_case_input_and_expected():
    """The client-facing question payload must never carry a hidden test case's real
    input/expected -- only the public test cases and a bare is_hidden marker."""
    o = _orch(n=1)
    q = o._decorate_question_payload(dict(o._question_queue[0]), 0)

    tcs = {tc["id"]: tc for tc in q["test_cases"]}
    assert tcs["tc_public_1"]["input"] == "3 4\n"
    assert tcs["tc_public_1"]["expected"] == "7\n"

    hidden = tcs["tc_hidden_1"]
    assert hidden["is_hidden"] is True
    assert "input" not in hidden
    assert "expected" not in hidden


def test_decorating_payload_does_not_mutate_the_source_of_truth_question_bank():
    """Redaction must rebuild a new test_cases list, never mutate the original question's
    test_cases in place -- that list is also the server-side re-execution source of truth
    (via InterviewOrchestrator._get_current_question), which must stay fully unredacted."""
    o = _orch(n=1)
    raw_q = o._question_queue[0]
    original_hidden_tc = raw_q["test_cases"][1]
    assert original_hidden_tc["id"] == "tc_hidden_1"

    o._decorate_question_payload(dict(raw_q), 0)

    # The orchestrator's own queue entry (the re-execution source of truth) must be intact.
    still_there = o._get_current_question("q_code_0")["test_cases"][1]
    assert still_there["input"] == "100 250\n"
    assert still_there["expected"] == "350\n"


# ── Duplicate / stale submission idempotency ────────────────────────────────

@pytest.fixture
def temp_db(tmp_path: Path):
    db_file = tmp_path / "test_prepaired.db"
    init_db(db_file)
    return db_file


@pytest.mark.asyncio
async def test_duplicate_client_submission_id_does_not_create_a_second_attempt_row(temp_db: Path):
    """A resent WS message carrying the same client_submission_id for the same
    (session, question) must not insert a second DB row or bump attempt_number --
    it's the same logical submission, not a retry."""
    with patch("services.storage.database.DEFAULT_DB_PATH", temp_db):
        cand = get_or_create_candidate("dup_sub@test.com", "Dup Tester", db_path=temp_db)
        cid = cand["id"]

        o = InterviewOrchestrator(
            session_id=str(uuid.uuid4()),
            candidate={"id": cid, "email": "dup_sub@test.com", "name": "Dup Tester", "experience": "intermediate"},
            config={"num_questions": 2, "duration_minutes": 15},
        )
        o._question_queue = [_coding_question("q_code_0")]
        o._state["questions"] = list(o._question_queue)
        o._select_questions_fn = None  # keep this exact synthetic queue; no RL-triggered re-selection
        await o.start()

        code = "int main(){return 0;}"
        sub_id = str(uuid.uuid4())

        res1 = await o.handle_code_submission(code, "q_code_0", False, 1, 2, "", "", status="wrong_answer", client_submission_id=sub_id)
        res2 = await o.handle_code_submission(code, "q_code_0", False, 1, 2, "", "", status="wrong_answer", client_submission_id=sub_id)

        assert res1.get("type") != "error"
        assert res2.get("type") != "error"
        assert res2["feedback"]["duplicate_submission"] is True
        assert res1["feedback"]["attempt_number"] == res2["feedback"]["attempt_number"] == 1

        rows = get_question_attempts(cid, "q_code_0", db_path=temp_db)
        assert len(rows) == 1


@pytest.mark.asyncio
async def test_duplicate_submission_does_not_double_count_session_state(temp_db: Path):
    """Regression for a real bug found via Phase 8 integration testing:
    handle_code_submission unconditionally called _update_session_state (and ran RL
    adaptation) even on a deduped duplicate, silently double-counting
    main_questions_count/answers/scores and running _adapt_difficulty twice for one
    logical answer. A resend must leave session-level counters exactly as the
    original submission left them."""
    with patch("services.storage.database.DEFAULT_DB_PATH", temp_db):
        cand = get_or_create_candidate("dup_state@test.com", "Dup State Tester", db_path=temp_db)
        cid = cand["id"]

        o = InterviewOrchestrator(
            session_id=str(uuid.uuid4()),
            candidate={"id": cid, "email": "dup_state@test.com", "name": "Dup State Tester", "experience": "intermediate"},
            config={"num_questions": 2, "duration_minutes": 15},
        )
        o._question_queue = [_coding_question("q_code_0"), _coding_question("q_code_1")]
        o._state["questions"] = list(o._question_queue)
        o._select_questions_fn = None
        await o.start()

        sub_id = str(uuid.uuid4())
        code = "int main(){return 0;}"
        await o.handle_code_submission(code, "q_code_0", True, 2, 2, "", "", status="accepted", client_submission_id=sub_id)

        main_q_after_first = o._state.get("main_questions_count")
        scores_after_first = list(o._state.get("scores", []))
        answers_after_first = len(o._state.get("answers", []))

        dup_res = await o.handle_code_submission(code, "q_code_0", True, 2, 2, "", "", status="accepted", client_submission_id=sub_id)
        assert dup_res["feedback"]["duplicate_submission"] is True

        assert o._state.get("main_questions_count") == main_q_after_first
        assert list(o._state.get("scores", [])) == scores_after_first
        assert len(o._state.get("answers", [])) == answers_after_first

        # And the turn is still correctly finalizable afterwards (duplicate handling
        # didn't leave any state half-applied, and finalization -- which only re-runs
        # _update_session_state when there was more than one real attempt -- correctly
        # sees just the one real attempt here and doesn't increment again).
        next_res = await o.handle_next_question()
        assert next_res["type"] == "question"
        assert o._state.get("main_questions_count") == main_q_after_first


@pytest.mark.asyncio
async def test_different_submission_id_with_new_code_creates_a_second_attempt_row(temp_db: Path):
    """A genuinely new submission (different client_submission_id, different code) for
    the same question is a real new attempt and must be recorded as one."""
    with patch("services.storage.database.DEFAULT_DB_PATH", temp_db):
        cand = get_or_create_candidate("dup_sub2@test.com", "Dup Tester 2", db_path=temp_db)
        cid = cand["id"]

        o = InterviewOrchestrator(
            session_id=str(uuid.uuid4()),
            candidate={"id": cid, "email": "dup_sub2@test.com", "name": "Dup Tester 2", "experience": "intermediate"},
            config={"num_questions": 2, "duration_minutes": 15},
        )
        o._question_queue = [_coding_question("q_code_0")]
        o._state["questions"] = list(o._question_queue)
        o._select_questions_fn = None  # keep this exact synthetic queue; no RL-triggered re-selection
        await o.start()

        await o.handle_code_submission("int main(){return 1;}", "q_code_0", False, 0, 2, "", "", status="wrong_answer", client_submission_id=str(uuid.uuid4()))
        await o.handle_retry("q_code_0")
        res2 = await o.handle_code_submission("int main(){return 0;}", "q_code_0", True, 2, 2, "", "", status="accepted", client_submission_id=str(uuid.uuid4()))

        assert res2["feedback"].get("duplicate_submission") is False
        rows = get_question_attempts(cid, "q_code_0", db_path=temp_db)
        assert len(rows) == 2


@pytest.mark.asyncio
async def test_stale_question_submission_rejected_after_turn_advances(temp_db: Path):
    """Once the session has moved past a question (via next_question), a late/duplicate
    code_submission for that old question_id must be rejected, not silently re-scored."""
    with patch("services.storage.database.DEFAULT_DB_PATH", temp_db):
        cand = get_or_create_candidate("stale_sub@test.com", "Stale Tester", db_path=temp_db)
        cid = cand["id"]

        o = InterviewOrchestrator(
            session_id=str(uuid.uuid4()),
            candidate={"id": cid, "email": "stale_sub@test.com", "name": "Stale Tester", "experience": "intermediate"},
            config={"num_questions": 2, "duration_minutes": 15},
        )
        o._question_queue = [_coding_question("q_code_0"), _coding_question("q_code_1")]
        o._state["questions"] = list(o._question_queue)
        o._select_questions_fn = None  # keep this exact synthetic queue; no RL-triggered re-selection
        await o.start()

        await o.handle_code_submission("int main(){return 0;}", "q_code_0", True, 2, 2, "", "", status="accepted", client_submission_id=str(uuid.uuid4()))
        next_res = await o.handle_next_question()
        assert next_res["type"] == "question"
        assert next_res["payload"]["id"] == "q_code_1"

        stale_res = await o.handle_code_submission("int main(){return 0;}", "q_code_0", True, 2, 2, "", "", status="accepted", client_submission_id=str(uuid.uuid4()))
        assert stale_res["type"] == "error"

        # The stale resend must not have added a second row to the already-finalized question.
        rows = get_question_attempts(cid, "q_code_0", db_path=temp_db)
        assert len(rows) == 1


# ── Execution cache (apps/backend/main.py) ───────────────────────────────────

def test_exec_cache_hit_on_identical_source_and_miss_on_different_source():
    from apps.backend import main as backend_main

    backend_main._EXEC_CACHE.clear()
    test_cases = [{"id": "tc1", "input": "1\n", "expected": "1\n", "is_hidden": False}]
    key_a = backend_main._exec_cache_key("sid", "qid", "int main(){return 0;}", test_cases)
    key_b = backend_main._exec_cache_key("sid", "qid", "int main(){return 1;}", test_cases)
    assert key_a != key_b

    backend_main._exec_cache_put(key_a, {"status": "accepted", "passed": True})
    assert backend_main._exec_cache_get(key_a) == {"status": "accepted", "passed": True}
    assert backend_main._exec_cache_get(key_b) is None


def test_exec_cache_never_stores_infrastructure_failures():
    from apps.backend import main as backend_main

    backend_main._EXEC_CACHE.clear()
    key = backend_main._exec_cache_key("sid", "qid", "code", [])
    backend_main._exec_cache_put(key, {"status": "sandbox_error", "passed": False})
    assert backend_main._exec_cache_get(key) is None

    backend_main._exec_cache_put(key, {"status": "policy_blocked", "passed": False})
    assert backend_main._exec_cache_get(key) is None


def test_exec_cache_test_suite_version_change_invalidates_entry():
    from apps.backend import main as backend_main

    backend_main._EXEC_CACHE.clear()
    old_tests = [{"id": "tc1", "input": "1\n", "expected": "1\n", "is_hidden": False}]
    new_tests = [{"id": "tc1", "input": "1\n", "expected": "2\n", "is_hidden": False}]  # question bank edited
    key_old = backend_main._exec_cache_key("sid", "qid", "int main(){return 0;}", old_tests)
    key_new = backend_main._exec_cache_key("sid", "qid", "int main(){return 0;}", new_tests)

    backend_main._exec_cache_put(key_old, {"status": "accepted", "passed": True})
    assert backend_main._exec_cache_get(key_new) is None


def test_exec_cache_size_bound_evicts_oldest():
    from apps.backend import main as backend_main

    backend_main._EXEC_CACHE.clear()
    original_max = backend_main._EXEC_CACHE_MAX_SIZE
    backend_main._EXEC_CACHE_MAX_SIZE = 3
    try:
        keys = [backend_main._exec_cache_key("sid", "qid", f"code_{i}", []) for i in range(5)]
        for k in keys:
            backend_main._exec_cache_put(k, {"status": "accepted", "passed": True})
        assert backend_main._exec_cache_get(keys[0]) is None  # evicted (oldest)
        assert backend_main._exec_cache_get(keys[1]) is None  # evicted (oldest)
        assert backend_main._exec_cache_get(keys[4]) is not None  # most recent, retained
    finally:
        backend_main._EXEC_CACHE_MAX_SIZE = original_max
        backend_main._EXEC_CACHE.clear()
