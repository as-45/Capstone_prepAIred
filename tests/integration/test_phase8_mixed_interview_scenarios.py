"""
Phase 8: end-to-end integration coverage combining Phases 1-7 in one mixed
(verbal + coding) interview, driven through the real InterviewOrchestrator +
SQLite persistence layer exactly as apps/backend/main.py would (verbal evaluation
mocked the same way test_full_interview_lifecycle.py does; coding submissions use
the real handle_code_submission path with an injected sandbox status, since this
environment has no reachable Docker daemon -- see the Phase 1 plan's explicit
BLOCKED note for real-Docker verification).

Note: the orchestrator's _prepare_next_question re-orders the *remaining* queue
live based on type/difficulty preference, even with a fixed synthetic queue and
no selector function (that only disables wholesale *replacement* of the tail, not
this re-ordering) -- so this test never assumes a fixed v1/v2/c1/c2 serving order.
It drives each turn by the question actually returned at that point.

Run with:
    EVALUATOR_MOCK_MODE=1 pytest tests/integration/test_phase8_mixed_interview_scenarios.py -v
"""

from __future__ import annotations

import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from agents.orchestrator.interview_orchestrator import InterviewOrchestrator
from services.storage.database import (
    get_candidate_history,
    get_milestone_events,
    get_or_create_candidate,
    get_question_attempts,
    init_db,
)


@pytest.fixture
def temp_db(tmp_path: Path):
    db_file = tmp_path / "test_prepaired.db"
    init_db(db_file)
    return db_file


def _verbal_q(qid, diff, topic="pointers"):
    return {"id": qid, "text": f"Explain {qid}", "topic": topic, "difficulty": diff, "type": "verbal"}


def _coding_q(qid, diff, topic="arrays"):
    return {
        "id": qid, "text": f"Implement {qid}", "topic": topic, "difficulty": diff, "type": "code",
        "test_cases": [
            {"id": "tc_pub_1", "input": "1\n", "expected": "1\n", "is_hidden": False, "is_mandatory": True},
            {"id": "tc_hidden_1", "input": "2\n", "expected": "2\n", "is_hidden": True, "is_mandatory": False},
        ],
    }


STRONG_VERBAL_EVAL = {
    "final_score": 0.80, "covered_concepts": ["x"], "missing_concepts": [],
    "what_was_incorrect": [], "justification": "Good.",
}


@pytest.mark.asyncio
async def test_mixed_interview_milestones_stars_idempotency_and_redaction(temp_db: Path):
    with patch("services.storage.database.DEFAULT_DB_PATH", temp_db):
        cand = get_or_create_candidate("mixed_e2e@test.com", "Mixed E2E", db_path=temp_db)
        cid = cand["id"]

        orch = InterviewOrchestrator(
            session_id=str(uuid.uuid4()),
            candidate={"id": cid, "email": "mixed_e2e@test.com", "name": "Mixed E2E", "experience": "intermediate"},
            config={"num_questions": 4, "duration_minutes": 20},
        )
        orch._question_queue = [
            _verbal_q("v1", 2), _verbal_q("v2", 2), _coding_q("c1", 2), _coding_q("c2", 3),
        ]
        orch._state["questions"] = list(orch._question_queue)
        orch._select_questions_fn = None  # no wholesale queue replacement (live reordering still happens)

        current = await orch.start()
        coding_turn_results = []     # (qid, handle_code_submission return) in serving order
        milestone_events_seen = []
        verbal_turns_done = 0

        while True:
            qid, qtype = current["id"], current["type"]

            if qtype == "verbal":
                with patch.object(orch, "_evaluate_verbal", new_callable=AsyncMock, return_value=STRONG_VERBAL_EVAL), \
                     patch.object(orch, "_generate_feedback", new_callable=AsyncMock, return_value=STRONG_VERBAL_EVAL):
                    await orch.handle_voice_answer(f"strong answer for {qid}", qid)
                verbal_turns_done += 1
                res = await orch.handle_next_question()
            else:
                sub_id = str(uuid.uuid4())
                code = "int main(){return 0;}"
                if len(coding_turn_results) == 0:
                    # First coding question: exercise duplicate client_submission_id dedup.
                    r_first = await orch.handle_code_submission(code, qid, True, 2, 2, "", "", status="accepted", client_submission_id=sub_id)
                    r_dup = await orch.handle_code_submission(code, qid, True, 2, 2, "", "", status="accepted", client_submission_id=sub_id)
                    assert r_dup["feedback"]["duplicate_submission"] is True
                    assert len(get_question_attempts(cid, qid, db_path=temp_db)) == 1
                    assert r_first["feedback"].get("stars") is None  # stars are report-time-only, not on raw feedback
                    coding_turn_results.append((qid, r_first))
                else:
                    # Second coding question: exercise the memory-limit cap.
                    r = await orch.handle_code_submission(
                        "int main(){int*p=malloc(1<<30);return 0;}", qid, False, 1, 4,
                        "", "", status="memory_limit", client_submission_id=sub_id,
                    )
                    assert any(t["rule"] == "memory_limit_cap" for t in r["feedback"].get("validation_trace", []))
                    assert r["feedback"]["final_score"] <= 0.30 + 1e-6
                    coding_turn_results.append((qid, r))
                res = await orch.handle_next_question()

            milestone_events_seen.extend(res.get("milestone_events", []))

            # Stale resend: whatever question we just left, resubmitting to it as code
            # must be rejected now that the turn has advanced past it.
            stale = await orch.handle_code_submission("int main(){return 0;}", qid, True, 2, 2, "", "",
                                                        status="accepted", client_submission_id=str(uuid.uuid4()))
            assert stale["type"] == "error"

            if res["type"] == "session_end":
                break
            current = res["payload"]

        assert verbal_turns_done == 2
        assert len(coding_turn_results) == 2

        # Two consecutive strong (>=0.75) verbal answers at served difficulty>=2 must
        # have completed the Easy->Medium milestone at some point in this session,
        # and it must be durably persisted (not just returned in-memory).
        seen_keys = {e["milestone_key"] for e in milestone_events_seen}
        assert "reached_medium" in seen_keys
        assert "completed_easy" in seen_keys
        assert any(e["milestone_key"] == "completed_easy" for e in get_milestone_events(orch._state["id"], db_path=temp_db))

        report = await orch.end()

        # Hidden test content was never exposed to the client: the orchestrator's own
        # decorated payload for the coding questions redacts hidden test cases.
        for q in orch._question_queue:
            if q.get("type") != "code":
                continue
            decorated = orch._decorate_question_payload(dict(q), orch._question_queue.index(q))
            hidden_tc = next(tc for tc in decorated["test_cases"] if tc.get("is_hidden"))
            assert "input" not in hidden_tc and "expected" not in hidden_tc

        assert report["milestones"]["completed_easy"] is True
        q_by_id = {q["question_id"]: q for q in report["question_results"]}
        for qid, _ in coding_turn_results:
            assert "stars" in q_by_id[qid]
        # The memory-limit question (the second coding submission) must reflect the
        # explicit cap, not a generic wrong-answer penalty.
        memory_limit_qid = coding_turn_results[1][0]
        assert q_by_id[memory_limit_qid]["score"] <= 0.35

        # Regression: existing persistence/history features still work after a full
        # mixed session with all the new machinery exercised.
        history = get_candidate_history(cid, db_path=temp_db)
        attempted_ids = {h["question_id"] for h in history}
        assert {"v1", "v2", "c1", "c2"} <= attempted_ids
