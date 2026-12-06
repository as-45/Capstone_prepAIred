"""
Tests for the aggregate, dashboard-level credit allocation in
services/storage/analytics.py -- the lifetime "credits earned / max possible"
totals shown on the Dashboard KPI tile, recomputed from persisted
`question_attempts` rows (credits are never written to SQL directly; only
the per-session in-memory report and the orchestrator's own
`_compute_credits` -- tests/unit/test_credit_allocation.py -- compute them
live). Same fixed 5/3/1.5/0 scale and correctness rules, applied here across
a candidate's full stored history instead of one live session.

Run with:
    EVALUATOR_MOCK_MODE=1 pytest tests/unit/test_analytics_credits.py -v
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))  # repo root

from services.storage.analytics import (
    _compute_credits_for_session,
    _compute_credits_totals,
    _dedupe_retries,
    _is_authoritatively_correct_row,
    build_dashboard,
)
from services.storage.database import get_or_create_candidate, init_db, save_attempt, save_session


def _row(qid, session_id="s1", attempt_type="primary", parent=None, answer_type="verbal",
         score=0.5, missing=None, incorrect=None, weakest_gap=None, is_best=False, feedback_json=None):
    return {
        "session_id": session_id, "question_id": qid, "attempt_type": attempt_type,
        "parent_question_id": parent, "answer_type": answer_type, "score": score,
        "missing_concepts": missing or [], "incorrect_claims": incorrect or [],
        "weakest_gap": weakest_gap, "is_best": is_best, "feedback_json": feedback_json or {},
    }


# ─── A. Pure correctness-signal and dedup unit tests ──────────────────────

def test_verbal_correctness_matches_orchestrator_rule():
    assert _is_authoritatively_correct_row(_row("q1", score=0.90)) is True
    assert _is_authoritatively_correct_row(_row("q1", score=0.80)) is False  # below 0.85
    assert _is_authoritatively_correct_row(_row("q1", score=0.90, missing=["x"])) is False
    assert _is_authoritatively_correct_row(_row("q1", score=0.90, weakest_gap="Collision resolution")) is False


def test_coding_correctness_requires_accepted_status():
    assert _is_authoritatively_correct_row(_row("q1", answer_type="code", score=0.95, feedback_json={"status": "wrong_answer"})) is False
    assert _is_authoritatively_correct_row(_row("q1", answer_type="code", score=0.4, feedback_json={"status": "accepted"})) is True


def test_dedupe_retries_prefers_is_best_over_most_recent():
    rows = [_row("q1", score=0.3, is_best=False), _row("q1", score=0.95, is_best=True), _row("q1", score=0.6, is_best=False)]
    finalized = _dedupe_retries(rows)
    assert finalized["q1"]["score"] == 0.95


def test_dedupe_retries_falls_back_to_most_recent_when_none_is_best():
    rows = [_row("q1", score=0.2, is_best=False), _row("q1", score=0.3, is_best=False)]
    finalized = _dedupe_retries(rows)
    assert finalized["q1"]["score"] == 0.3  # last in chronological order


# ─── B. Per-session chain computation ──────────────────────────────────────

def test_session_credit_correct_first_attempt():
    rows = [_row("q0", score=0.9, is_best=True)]
    earned, max_possible = _compute_credits_for_session(rows)
    assert earned == 5.0 and max_possible == 5.0


def test_session_credit_via_second_followup():
    rows = [
        _row("q0", score=0.3, is_best=True),
        _row("fu1", parent="q0", attempt_type="followup", score=0.4),
        _row("fu2", parent="fu1", attempt_type="followup", score=0.95),
    ]
    earned, max_possible = _compute_credits_for_session(rows)
    assert earned == 1.5 and max_possible == 5.0


def test_session_retries_are_not_double_counted_or_treated_as_followup_stages():
    """3 retry rows for the SAME primary question must collapse to exactly one
    finalized attempt (the is_best winner) -- never summed, never mistaken for
    a 3-stage follow-up chain."""
    rows = [
        _row("q0", score=0.2, is_best=False),
        _row("q0", score=0.3, is_best=False),
        _row("q0", score=0.92, is_best=True),
    ]
    earned, max_possible = _compute_credits_for_session(rows)
    assert earned == 5.0  # the is_best retry counts as the (only) first-attempt outcome
    assert max_possible == 5.0  # exactly one eligible question, not three


def test_session_max_possible_scales_with_main_questions_only():
    rows = [
        _row("q0", score=0.9, is_best=True),
        _row("q1", score=0.2, is_best=True),
        _row("fu1_of_q1", parent="q1", attempt_type="followup", score=0.3),
    ]
    earned, max_possible = _compute_credits_for_session(rows)
    assert max_possible == 10.0  # 2 main questions, follow-up doesn't inflate it
    assert earned == 5.0  # q0 correct first try; q1's chain never resolves correct


# ─── C. Cross-session aggregation -- the key risk this feature carries ────

def test_same_question_id_in_two_sessions_is_never_merged_into_one_chain():
    """The question bank is shared across sessions, so the same question_id can
    legitimately appear as a root in two different sessions. Chain-building
    must be scoped per session, never globally, or an unrelated follow-up from
    session 2 could get attributed to session 1's root."""
    rows = [
        _row("q0", session_id="sess_A", score=0.9, is_best=True),
        _row("q0", session_id="sess_B", score=0.2, is_best=True),
    ]
    earned, max_possible = _compute_credits_totals(rows)
    assert max_possible == 10.0  # 2 independent root questions (one per session)
    assert earned == 5.0  # sess_A's q0 correct, sess_B's q0 not


def test_compute_credits_totals_sums_across_many_sessions():
    rows = (
        [_row("q0", session_id="s1", score=0.9, is_best=True)]
        + [_row("q0", session_id="s2", score=0.95, is_best=True),
           _row("q1", session_id="s2", score=0.2, is_best=True)]
    )
    earned, max_possible = _compute_credits_totals(rows)
    assert earned == 10.0  # 5 (s1) + 5 (s2/q0) + 0 (s2/q1)
    assert max_possible == 15.0  # 1 + 2 main questions


# ─── D. Full DB-backed integration through build_dashboard ────────────────

def test_build_dashboard_reports_real_persisted_credits(tmp_path):
    db_file = tmp_path / "test_credits.db"
    init_db(db_file)
    cand = get_or_create_candidate("credits_test@example.com", "Credits Tester", db_path=db_file)
    cid = cand["id"]
    save_session({"id": "sessA", "candidate_id": cid, "status": "completed", "overall_score": 0.9,
                  "created_at": "2026-11-20T10:00:00Z", "completed_at": "2026-11-20T10:30:00Z"}, db_path=db_file)

    save_attempt({
        "candidate_id": cid, "session_id": "sessA", "question_id": "q0",
        "attempt_type": "primary", "answer_type": "verbal",
        "raw_score": 0.92, "validated_score": 0.92,
        "missing_concepts": [], "incorrect_claims": [], "weakest_gap": "",
        "created_at": "2026-11-20T10:05:00Z",
    }, db_path=db_file)

    dash = build_dashboard(cid, qlookup={}, db_path=db_file)
    assert dash["totals"]["credits_earned"] == 5.0
    assert dash["totals"]["max_possible_credits"] == 5.0


# ─── D. Session-wise dashboard credits, level and topic-set grouping ──────

from services.storage.analytics import credit_level  # noqa: E402


def test_credit_level_thresholds_scale_with_session_max():
    small = credit_level(4.0, 10.0)   # 2 questions selected
    big = credit_level(4.0, 25.0)     # 5 questions selected
    assert [t["min_credits"] for t in small["thresholds"]] == [0.0, 4.0, 7.5]
    assert [t["min_credits"] for t in big["thresholds"]] == [0.0, 10.0, 18.75]
    assert small["level"] == "Medium" and big["level"] == "Beginner"
    assert credit_level(18.75, 25.0)["level"] == "Pro"
    assert credit_level(0.0, 0.0)["level"] is None  # no session -> no level


def _answered(cid, sid, qid, ts, db_file, score=0.92):
    save_attempt({
        "candidate_id": cid, "session_id": sid, "question_id": qid, "attempt_type": "primary",
        "answer_type": "verbal", "raw_score": score, "validated_score": score,
        "missing_concepts": [], "incorrect_claims": [], "weakest_gap": "", "created_at": ts,
    }, db_path=db_file)


def test_dashboard_shows_previous_session_credits_and_topic_groups(tmp_path):
    db_file = tmp_path / "session_credits.db"
    init_db(db_file)
    cid = get_or_create_candidate("sess_credits@example.com", "Tester", db_path=db_file)["id"]

    new = build_dashboard(cid, qlookup={}, db_path=db_file)
    assert new["last_session_credits"]["credits_earned"] == 0.0
    assert new["last_session_credits"]["level"] is None

    for sid, topics, ts in (("s1", ["hashing", "arrays_algo"], "2026-11-20T10:00:00Z"),
                            ("s2", ["trees"], "2026-11-21T10:00:00Z"),
                            ("s3", ["arrays_algo", "hashing"], "2026-11-22T10:00:00Z")):
        save_session({"id": sid, "candidate_id": cid, "status": "completed", "dsa_topics": topics, "c_topics": [],
                      "num_questions": 5, "created_at": ts}, db_path=db_file)
    _answered(cid, "s1", "q0", "2026-11-20T10:05:00Z", db_file)
    _answered(cid, "s2", "q1", "2026-11-21T10:05:00Z", db_file, score=0.2)
    for i, q in enumerate(("q2", "q3", "q4", "q5")):
        _answered(cid, "s3", q, f"2026-11-22T10:0{i + 1}:00Z", db_file)

    dash = build_dashboard(cid, qlookup={}, db_path=db_file)
    last = dash["last_session_credits"]
    assert last["session_id"] == "s3"
    assert last["credits_earned"] == 20.0 and last["max_credits"] == 25.0  # 5 selected x 5
    assert last["level"] == "Pro"                                          # 20 >= 0.75 x 25
    keys = [p["topic_key"] for p in dash["credit_trend"]]
    assert keys == ["arrays_algo|hashing", "trees", "arrays_algo|hashing"]  # same set, any order
    assert dash["totals"]["credits_earned"] == 25.0  # lifetime total (XP) unchanged
