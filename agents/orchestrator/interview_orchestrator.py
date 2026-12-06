"""
InterviewOrchestrator — runtime controller for a single interview session.

One instance per session, stored in SESSIONS[sid].
Coordinates all sub-agents: evaluator, timer, validator, feedback, strategy (RL), logger.

Usage in frontend/main.py:
    orch = InterviewOrchestrator(session_id, candidate, config,
                                 evaluator_fn=_run_integrated_evaluator,
                                 select_questions_fn=select_questions)
    SESSIONS[sid] = orch
    result = await orch.start()
    result = await orch.handle_voice_answer(transcript, qid, attempts)
    report = await orch.end()
"""

from __future__ import annotations

import asyncio
import os
import uuid
import re
from collections import Counter
from datetime import UTC, datetime
from typing import Any, Dict, List, Optional, Tuple

QWEN_URL = os.getenv("QWEN_URL", "http://localhost:8001")
# Comprehensive feedback runs as a non-blocking background task (never awaited
# by the interview turn itself), so there is no UX cost to a long timeout here
# -- and a long one is necessary: measured CPU (llama.cpp, 8 threads) latency
# for a real ~1024-token generation on this project's 1.5B GGUF model is
# ~60s, well above a typical short HTTP timeout. A too-short timeout here
# silently discards the real LLM answer and falls back to the deterministic
# template before generation ever finishes.
COMPREHENSIVE_FEEDBACK_TIMEOUT_SEC = float(os.getenv("QWEN_COMPREHENSIVE_FEEDBACK_TIMEOUT_SEC", "150.0"))

# ── Guarded sub-agent imports ────────────────────────────────────────────

_STRATEGY_READY = False
HybridOrchestrator = None
try:
    from agents.strategy.hybrid_orchestrator import HybridOrchestrator as _HO
    HybridOrchestrator = _HO
    _STRATEGY_READY = True
except ImportError:
    pass

_TIMER_READY = False
QuestionTimer = None
try:
    from agents.timing.timer import QuestionTimer as _QT
    QuestionTimer = _QT
    _TIMER_READY = True
except ImportError:
    pass

_VALIDATOR_READY = False
ScoreValidator = None
try:
    from agents.validation.score_validator import ScoreValidator as _SV
    ScoreValidator = _SV
    _VALIDATOR_READY = True
except ImportError:
    pass

_LOGGER_READY = False
SessionLogger = None
try:
    from agents.orchestrator.logger import SessionLogger as _SL
    SessionLogger = _SL
    _LOGGER_READY = True
except ImportError:
    pass

_FEEDBACK_READY = False
_UNSET = object()  # sentinel: state key was absent
FEEDBACK_AGENT = None
try:
    from agents.orchestrator.feedback_agent import FEEDBACK_AGENT as _FA
    FEEDBACK_AGENT = _FA
    _FEEDBACK_READY = True
except ImportError:
    pass

_QTYPE_POLICY_READY = False
question_type_policy = None
try:
    from agents.question_selector import question_type_policy as _QTP
    question_type_policy = _QTP
    _QTYPE_POLICY_READY = True
except ImportError:
    pass

# Phase 1/2 (evidence tracking + topic-aware routing). Guarded the same way as
# question_type_policy above: if unavailable for any reason, every call site
# below checks the readiness flag and falls back to the pre-existing
# behavior (no evidence recorded, no routing bonus applied) rather than
# raising -- this is additive instrumentation, never a hard dependency of
# the core interview flow.
_EVIDENCE_READY = False
concept_evidence = None
topic_router = None
try:
    from agents.evidence import concept_evidence as _CE
    from agents.question_selector import topic_router as _TR
    concept_evidence = _CE
    topic_router = _TR
    _EVIDENCE_READY = True
except ImportError:
    pass

# ── Action maps ──────────────────────────────────────────────────────────
_ACTION_IDX_TO_NAME: Dict[int, str] = {
    0: "Easier", 1: "Same", 2: "Harder"
}
_ACTION_NAME_TO_IDX: Dict[str, int] = {v: k for k, v in _ACTION_IDX_TO_NAME.items()}



# Phase 5 — derived milestone labels. These thresholds are the project's already-
# stated promotion rules (Easy->Medium qualifying difficulty>=2, Medium->Hard
# qualifying difficulty>=3, "strong answer" >=0.75, rolling average over the last 5
# scores -- the same window convention used elsewhere for avg_perf), applied here
# retrospectively as a read-only label over a finished session, never prospectively
# as a decision. This must never become a second adaptive mechanism: the PPO+
# guardrail controller in _adapt_difficulty/_apply_guardrails remains the sole
# authority over actual difficulty decisions during a live session.
_STRONG_ANSWER_THRESHOLD = 0.75
_EASY_TO_MEDIUM_ROLLING_THRESHOLD = 0.70
_MEDIUM_TO_HARD_ROLLING_THRESHOLD = 0.75
_MEDIUM_ELIGIBLE_DIFFICULTY = 2   # Easy->Medium qualifying answers (i.e. Easy-tier answers being aced) must be served at this level or above
_MEDIUM_TIER_DIFFICULTY = 3       # an answer actually served at the Medium tier itself (mirrors _HARD_TIER_DIFFICULTY's
                                  # own distinction from _HARD_ELIGIBLE_DIFFICULTY below) -- NOT the same threshold as
                                  # _MEDIUM_ELIGIBLE_DIFFICULTY, which is deliberately lower (Easy tier's own ceiling,
                                  # used only for the completed_easy promotion-eligibility check, not for "reached_medium")
_HARD_ELIGIBLE_DIFFICULTY = 3     # Medium->Hard qualifying answers must be served at this level or above
_HARD_TIER_DIFFICULTY = 4         # an answer actually served at the Hard tier itself


def _promotion_condition_met(q_results: list, min_served_difficulty: int, rolling_threshold: float) -> bool:
    """True if, anywhere in this session's answer order, two *consecutive* answers
    both scored >= _STRONG_ANSWER_THRESHOLD while both served at/above
    `min_served_difficulty`, AND the rolling mean of the last 5 scores up to and
    including the second of those two answers was >= `rolling_threshold`.

    Both conditions (the two-consecutive-strong-answers streak and the rolling
    average) are required, matching the project's stated promotion rule -- neither
    alone is sufficient."""
    scores = [float(r.get("score", 0.0)) for r in q_results]
    diffs = [r.get("difficulty") for r in q_results]
    for i in range(1, len(scores)):
        d_prev, d_cur = diffs[i - 1], diffs[i]
        if d_prev is None or d_cur is None:
            continue
        if d_prev < min_served_difficulty or d_cur < min_served_difficulty:
            continue
        if scores[i - 1] >= _STRONG_ANSWER_THRESHOLD and scores[i] >= _STRONG_ANSWER_THRESHOLD:
            window = scores[: i + 1][-5:]
            rolling_avg = sum(window) / len(window)
            if rolling_avg >= rolling_threshold:
                return True
    return False


def _compute_milestones(q_results: list) -> dict:
    """Derived, read-only progression labels for the finished-session report.

    Callers must pass only answers served AFTER the baseline warm-up phase
    (i.e. with `current_difficulty` actually under adaptive/RL-or-guardrail
    control, not the fixed baseline calibration schedule) -- see
    `_update_session_state`'s `baseline_phase` tag and its filtered use in
    `_check_and_persist_new_milestones`/`_generate_report`. Baseline questions
    are served at a fixed difficulty (e.g. 2 then 3) for calibration, not
    because anything was "reached" or "promoted"; including them here would
    (and, before this fix, did) fire a misleading "Medium difficulty reached"
    celebration on the very first baseline follow-up.

    `reached_medium`/`reached_hard` report whether the session ever actually served
    a (post-baseline) question at the Medium tier (>=3) or Hard tier (>=4)
    difficulty -- purely descriptive of what happened, not a claim about why.

    `completed_easy`/`completed_medium` report whether the Easy->Medium or
    Medium->Hard promotion condition (see `_promotion_condition_met`) was ever
    satisfied within the (post-baseline) answer history.

    `completed_hard` is intentionally left `None`: the project has no additional
    Hard-completion gate defined anywhere (CLAUDE.md flags this as an unresolved
    product decision), so this function reports the absence of a rule rather than
    inventing one.
    """
    diffs = [r.get("difficulty") for r in q_results if r.get("difficulty") is not None]
    return {
        "reached_medium": any(d >= _MEDIUM_TIER_DIFFICULTY for d in diffs),
        "reached_hard": any(d >= _HARD_TIER_DIFFICULTY for d in diffs),
        "completed_easy": _promotion_condition_met(q_results, _MEDIUM_ELIGIBLE_DIFFICULTY, _EASY_TO_MEDIUM_ROLLING_THRESHOLD),
        "completed_medium": _promotion_condition_met(q_results, _HARD_ELIGIBLE_DIFFICULTY, _MEDIUM_TO_HARD_ROLLING_THRESHOLD),
        "completed_hard": None,
    }


# Phase 7 — derived star rating. Inclusive lower bounds; a coding answer additionally
# needs a full test-suite pass to reach 3 stars, regardless of how the validated
# score reached 0.95+ (e.g. a cached/injected score must not bypass this).
_STAR_THRESHOLDS = ((0.95, 3), (0.85, 2), (0.70, 1))


def _compute_stars(validated_score: float, is_coding: bool,
                    tests_passed: Optional[int] = None, tests_total: Optional[int] = None) -> int:
    """Star rating for one finalized answer, derived purely from the authoritative
    (backend-validated) score -- never a raw LLM score or untrusted frontend value.

    Boundaries: <0.70 -> 0, [0.70,0.85) -> 1, [0.85,0.95) -> 2, >=0.95 -> 3.

    Coding-specific gate: a coding answer can reach 3 stars only if, in addition to
    validated_score>=0.95, a nonempty test suite exists and every test passed
    (tests_passed == tests_total > 0); otherwise it's capped at 2."""
    stars = 0
    for threshold, pts in _STAR_THRESHOLDS:
        if validated_score >= threshold:
            stars = pts
            break

    if is_coding and stars == 3:
        full_pass = tests_total is not None and tests_total > 0 and tests_passed == tests_total
        if not full_pass:
            stars = 2
    return stars


# ── Finalized credit allocation (fixed values -- not configurable, not a
# suggestion; see the user-specified requirement this implements) ───────────
# 5 credits: fully correct on the original first attempt.
# 3 credits: correct using the first follow-up.
# 1.5 credits: correct using the second follow-up.
# 0 credits: still not correct after the available follow-ups.
_CREDIT_BY_ATTEMPT_INDEX = (5.0, 3.0, 1.5)
_MAX_FIRST_ATTEMPT_CREDIT = 5.0


def _is_authoritatively_correct(ans: dict, q: dict) -> bool:
    """Per-attempt correctness used only for credit allocation.

    Coding: the sandbox's own accepted/passed verdict (`feedback["status"] ==
    "accepted"`) -- the same authoritative signal `coding_executor.is_accepted`
    already requires a full, nonempty test-suite pass for.

    Verbal: reuses the evaluator's existing strong-answer criterion from
    `_decide_and_inject_followup` (score>=0.85, no missing concepts, no
    misconceptions, no weakest gap) -- i.e. exactly the condition the system
    already treats as "good enough that no follow-up is warranted", rather
    than inventing a new, separate correctness threshold.
    """
    fb = ans.get("feedback") or {}
    if q.get("type") == "code":
        return fb.get("status") == "accepted" or bool(fb.get("passed"))

    score = float(ans.get("score", 0.0))
    missing = fb.get("missing_concepts") or fb.get("what_was_incomplete") or []
    incorrect = fb.get("incorrect_claims") or fb.get("what_was_incorrect") or []
    weakest_gap = fb.get("weakest_gap")
    has_gap = bool(weakest_gap and "None" not in str(weakest_gap) and str(weakest_gap).strip() != "")
    return score >= 0.85 and not missing and not incorrect and not has_gap


def _compute_credits(answers: list, questions_map: dict) -> dict:
    """Finalized credit allocation over a session's finalized answers.

    Groups each follow-up answer back to the root (non-follow-up) question it
    probes via `parent_question_id` chains, then walks the chain -- original
    answer, then follow-up 1, then follow-up 2 (if present) -- and awards
    credit from the FIRST correct attempt found (see `_is_authoritatively_correct`),
    or 0 if none was. Each root question is scored exactly once, from its
    finalized answers only (retries are already collapsed to one finalized
    answer per question by `_rollback_tentative_attempt` before this runs),
    so credit is never awarded more than once or summed across attempts.
    Coding and verbal questions use the identical 5/3/1.5/0 point scale.
    """
    root_of: Dict[str, str] = {}
    chains: Dict[str, list] = {}
    main_question_ids: list = []
    seen_roots: set = set()

    for ans in answers:
        qid = ans.get("question_id", "")
        q = questions_map.get(qid, {})
        parent = q.get("parent_question_id")
        root = root_of.get(parent, parent) if parent else qid
        root_of[qid] = root
        chains.setdefault(root, []).append(ans)
        if root == qid and qid not in seen_roots:
            seen_roots.add(qid)
            main_question_ids.append(qid)

    per_question: Dict[str, dict] = {}
    for root in main_question_ids:
        chain = chains.get(root, [])
        credit = 0.0
        earned_at_attempt = None
        for idx, ans in enumerate(chain[:len(_CREDIT_BY_ATTEMPT_INDEX)]):
            attempt_q = questions_map.get(ans.get("question_id", ""), {})
            if _is_authoritatively_correct(ans, attempt_q):
                credit = _CREDIT_BY_ATTEMPT_INDEX[idx]
                earned_at_attempt = idx
                break
        per_question[root] = {"credit": credit, "earned_at_attempt": earned_at_attempt}

    total_earned = sum(v["credit"] for v in per_question.values())
    max_possible = _MAX_FIRST_ATTEMPT_CREDIT * len(main_question_ids)
    return {
        "per_question": per_question,
        "total_earned_credits": round(total_earned, 2),
        # Rule: max possible = 5 * number of eligible (asked) interview questions.
        "max_possible_first_attempt_credits": round(max_possible, 2),
    }


def _make_recommendations(missing: dict) -> list:
    """Map missing concepts to learning recommendations."""
    recs = {
        "struct padding": "Study struct alignment: compile with -Wpadded and use offsetof() to understand layout.",
        "double pointers": "Practice: write functions that modify a pointer via double pointer.",
        "graph cycle detection": "Implement both DFS-based cycle detection and Floyd's algorithm.",
        "recursion": "Master the call stack: trace through a recursive function by hand for small inputs.",
        "dp memoization": "Implement dynamic programming problems using both top-down memoization and bottom-up tabulation.",
        "edge cases": "Always test: empty input, single element, all-same elements, negative numbers, overflow cases.",
        "complexity analysis": "For every function you write, determine its Big-O time and space complexity.",
        "hash map": "Practice single-pass hash map patterns for constant-time complement and frequency lookups.",
        "two-pointer": "Use two pointers on sorted arrays to achieve optimal O(1) auxiliary space.",
        "linked list": "Trace pointer mutation steps (prev, curr, next) carefully on paper before coding.",
    }
    result = []
    for concept in list(missing.keys())[:6]:
        c_str = str(concept).strip()
        if not c_str or c_str.lower().startswith("concept "):
            continue
        matched = False
        for key, rec in recs.items():
            if key in c_str.lower():
                if rec not in result:
                    result.append(rec)
                matched = True
                break
        if not matched:
            result.append(f"Review and practice: {c_str}")
    if not result:
        result.append("Review core data structure invariants and state step-by-step algorithmic trade-offs.")
    return result[:5]



# ── Main class ────────────────────────────────────────────────────────────

class InterviewOrchestrator:
    """
    Runtime controller for a single interview session.
    One instance per session. Stored in SESSIONS[sid].
    All public mutating methods are serialised with self._lock.
    """

    def __init__(
        self,
        session_id: str,
        candidate: dict,
        config: dict,
        evaluator_fn=None,
        select_questions_fn=None,
    ):
        """Initialize session state, sub-agent instances, and the question queue for one interview."""
        self._lock = asyncio.Lock()

        # Injected dependencies
        self._evaluator_fn = evaluator_fn
        if select_questions_fn is None:
            try:
                from apps.backend.main import select_questions
                self._select_questions_fn = select_questions
            except Exception:
                self._select_questions_fn = None
        else:
            self._select_questions_fn = select_questions_fn


        # Sub-agent instances (guarded)
        self._strategy = HybridOrchestrator() if _STRATEGY_READY and HybridOrchestrator else None
        self._timer = QuestionTimer() if _TIMER_READY and QuestionTimer else None
        self._validator = ScoreValidator() if _VALIDATOR_READY and ScoreValidator else None
        self._logger = SessionLogger() if _LOGGER_READY and SessionLogger else None

        # Question queue state
        self._question_queue: List[dict] = []
        self._current_q_index: int = 0
        self._timer_snapshot = None
        self._attempt_counts: Dict[str, int] = {}
        self._active_question_attempts: Dict[str, List[dict]] = {}
        self._pre_attempt_state: Optional[dict] = None
        self._cached_report: Optional[dict] = None
        self._defer_rl: bool = bool(config.get("defer_rl", False))
        self._in_retry_turn: Dict[str, bool] = {}
        self._rl_adapted_turns: set = set()

        # Build session state from config
        sid = session_id
        interview_mode = (config.get("interview_mode") or "standard").strip().lower()
        if interview_mode in {"baseline_rl", "demo"}:
            interview_mode = "demo_rl"
        num_q = int(config.get("num_questions") or 10)
        if num_q >= 15:
            interview_mode = "demo_rl"
        if interview_mode not in {"standard", "demo_rl"}:
            interview_mode = "standard"

        baseline_min = 0
        baseline_max = 0
        effective_num = num_q
        if interview_mode == "demo_rl":
            effective_num = 15
            baseline_min = 2
            baseline_max = 3
        elif effective_num >= 5:
            baseline_min = 2
            baseline_max = 3

        exp = (candidate or {}).get("experience", "intermediate")
        start_diff = {"beginner": 2, "intermediate": 3, "advanced": 4}.get(exp, 3)
        if interview_mode == "demo_rl" or baseline_min > 0:
            start_diff = 2

        c_topics = config.get("c_topics") or []
        dsa_topics = config.get("dsa_topics") or []
        # coding_target: an explicit minimum number of coding questions for the session
        # (None = no quota, preserving the selector's existing verbal/code alternation
        # exactly as before). allow_topic_backfill: whether the selector may cross into
        # topics outside c_topics/dsa_topics when the requested topics run out of
        # questions -- defaults to True (the selector's pre-existing behavior); permission
        # to backfill is never inferred, only ever explicit via this flag.
        coding_target = config.get("coding_target")
        allow_topic_backfill = bool(config.get("allow_topic_backfill", True))

        questions: List[dict] = []
        if self._select_questions_fn:
            try:
                questions = self._select_questions_fn(
                    c_topics, dsa_topics, effective_num, start_diff,
                    coding_target=coding_target, allow_topic_backfill=allow_topic_backfill,
                )
            except TypeError:
                # A selector injected by a test/caller with the older 4-positional-arg
                # signature -- fall back rather than silently returning no questions.
                try:
                    questions = self._select_questions_fn(c_topics, dsa_topics, effective_num, start_diff)
                except Exception:
                    questions = []
            except Exception:
                questions = []

        self._question_queue = list(questions)

        cid = str((candidate or {}).get("id") or (candidate or {}).get("candidate_id") or "")

        self._state: dict = {
            "id": sid,
            "candidate_id": cid,
            "c_topics": c_topics,
            "dsa_topics": dsa_topics,
            "topics": c_topics + dsa_topics,
            "duration_minutes": int(config.get("duration_minutes") or 30),
            "num_questions": effective_num,
            "start_difficulty": start_diff,
            "current_difficulty": start_diff,
            "interview_mode": interview_mode,
            "baseline_min_questions": baseline_min,
            "baseline_max_questions": baseline_max,
            "baseline_questions": baseline_max,
            "baseline_complete": baseline_min == 0,
            "rl_enabled": baseline_min == 0,
            "next_question_type": "verbal",
            "last_question_type": "",
            "code_streak": 0,
            "verbal_streak": 0,
            # Observability: the PPO/heuristic difficulty proposal before guardrails,
            # and the action actually applied after them -- QuestionTypePolicy only
            # ever consults the latter (see _next_type_from_action).
            "proposed_difficulty_action": None,
            "applied_difficulty_action": None,
            "last_validated_score": None,
            "question_type_decision": None,
            "coding_target": coding_target,
            "allow_topic_backfill": allow_topic_backfill,
            "last_topic": "",
            "topic_counts": {},
            "pending_next": False,
            "question_ids": [q["id"] for q in questions],
            "question_index": 0,
            "questions": questions,
            "answers": [],
            "scores": [],
            "strengths": [],
            "weaknesses": [],

            "concepts_mastered": [],
            "concepts_missed": [],
            "misconceptions": [],
            "topic_performance": {},
            "recent_performance": [],
            "difficulty_history": [start_diff],
            "question_history": [q["id"] for q in questions],
            "followup_history": [],
            "technical_performance": 0.0,
            "communication_indicators": {},
            "response_timing": [],
            "coding_performance": {"attempted": 0, "passed": 0, "pass_rate": 0.0},
            "rl_perf_history": [],
            "rl_last_action": "Same",
            "last_confidence_score": 0.5,
            "last_audio_analysis": None,
            "last_time_norm": 0.0,
            "last_time_overrun": False,
            "progress": 0.0,
            "main_questions_count": 0,
            "followups_count": 0,
            "consecutive_followups": 0,
            "status": "created",
            "created_at": datetime.now(UTC).isoformat(),
        }


    # ── Public API ────────────────────────────────────────────────────────

    def to_session_dict(self) -> dict:
        """Return a copy of session state for REST endpoints."""
        return dict(self._state)

    def ingest_audio_analysis(self, audio_result: dict, confidence_score: Optional[float]) -> None:
        """Called by /api/transcribe to push audio signals without direct _state writes."""
        self._state["last_audio_analysis"] = audio_result
        if confidence_score is not None:
            self._state["last_confidence_score"] = float(confidence_score)

    def mark_abandoned(self) -> None:
        """Status transition for WS disconnect. No lock — fires outside message loop."""
        self._state["status"] = "abandoned"

    def mark_error(self) -> None:
        """Status transition for unhandled WS error. No lock — fires on error boundary."""
        self._state["status"] = "error"

    async def start(self) -> dict:
        """
        Set status=in_progress, return first question payload.
        Edge case: empty question bank → returns typed session_end envelope.
        Dispatcher should check result.get("type") == "session_end".
        """
        async with self._lock:
            self._state["status"] = "in_progress"
            self._init_topic_evidence()
            q = self._select_and_send_question()
            if q is None:
                report = await self._finalize_session()
                return {"type": "session_end", "payload": {
                    "report_id": report["id"],
                    "overall_score": report.get("overall_score", 0.0),
                }}
            return q

    async def handle_voice_answer(
        self,
        transcript: str,
        question_id: str,
        attempts: int = 1,
    ) -> dict:
        """
        Evaluate a verbal answer end-to-end.
        Returns: {feedback, difficulty_update|None, hint|None, next_action}
        """
        async with self._lock:
            current_q = self._get_current_question(question_id)
            prior_timing = {k: self._state.get(k, _UNSET) for k in ("last_time_norm", "last_time_overrun")}

            # Stop timer
            timing_data = {
                "time_taken_sec": 0.0,
                "allowed_time_sec": 60.0,
                "time_ratio": 1.0,
                "time_norm": 0.0,
                "is_overrun": False,
            }
            if self._timer and self._timer_snapshot:
                timing = self._timer.stop(self._timer_snapshot)
                timing_data.update(timing)
                self._state["last_time_norm"] = timing.get("time_norm", 0.0)
                self._state["last_time_overrun"] = timing.get("is_overrun", False)
                self._timer_snapshot = None

            qid = (current_q or {}).get("id", question_id)
            self._attempt_counts[qid] = self._attempt_counts.get(qid, 0) + attempts

            # Evaluate
            if not transcript or transcript.strip() == "" or transcript.startswith("[STT error"):
                eval_result = {
                    "final_score": 0.0,
                    "grade": "Ungraded",
                    "correct_claims": [],
                    "incorrect_claims": [],
                    "missing_concepts": list((current_q or {}).get("expected_concepts", [])),
                    "justification": "No authoritative server transcript available for evaluation.",
                    "stt_status": "stt_unavailable",
                    "decision_source": "stt_failure_handler",
                }
            else:
                eval_result = await self._evaluate_verbal(transcript, current_q or {})
                if eval_result.get("decision_source") == "evaluator_unavailable" or eval_result.get("status") == "evaluator_unavailable":
                    return self._fail_closed_evaluator_unavailable(transcript, qid, attempts, eval_result, prior_timing)
            eval_result["transcript"] = transcript

            # Update confidence from audio if available
            audio = self._state.get("last_audio_analysis")
            if isinstance(audio, dict) and not audio.get("error"):
                conf = audio.get("confidence_score")
                if conf is not None:
                    self._state["last_confidence_score"] = float(conf)

            # Persistence & comparison lookup
            cid = str(self._state.get("candidate_id", ""))
            sid = str(self._state.get("id", ""))
            is_followup = bool(
                str(qid).startswith("fu_")
                or (current_q or {}).get("parent_question_id")
                or (current_q or {}).get("source") in {"qwen_followup", "non_llm_structured_recovery", "qwen_1.5b_llm"}
                or (current_q or {}).get("is_followup")
            )
            parent_qid = (current_q or {}).get("parent_question_id") if is_followup else None

            lifetime_attempt_num = 1
            comparison = None
            if cid:
                try:
                    from services.storage.database import compare_with_previous_best, get_question_attempts
                    past_attempts = get_question_attempts(cid, qid)
                    lifetime_attempt_num = len(past_attempts) + 1
                    comparison = compare_with_previous_best(
                        candidate_id=cid,
                        question_id=qid,
                        current_eval=eval_result,
                    )
                except Exception:
                    pass
            else:
                lifetime_attempt_num = len(self._active_question_attempts.get(qid, [])) + 1

            # Generate feedback
            turn_num = len(self._state["scores"]) + 1
            feedback = await self._generate_feedback(
                transcript, current_q or {}, eval_result, audio,
                is_code=False, turn_num=turn_num,
                attempt_number=lifetime_attempt_num,
                comparison=comparison,
            )

            raw_score = float(eval_result.get("final_score", feedback.get("final_score", 0.5)))
            if eval_result.get("stt_status") == "stt_unavailable":
                timing_mod = {
                    "raw_score": 0.0,
                    "time_ratio": timing_data.get("time_ratio", 1.0),
                    "timing_score": 0.0,
                    "timing_modifier": 0.0,
                    "final_score": 0.0,
                    "is_fast": False,
                    "is_overrun": False,
                    "speed_bonus_eligible": False,
                }
            elif self._timer:
                timing_mod = self._timer.compute_timing_modifier(
                    raw_score=raw_score,
                    time_ratio=timing_data.get("time_ratio", 1.0),
                )
            else:
                timing_mod = {
                    "raw_score": raw_score,
                    "time_ratio": timing_data.get("time_ratio", 1.0),
                    "timing_score": 1.0,
                    "timing_modifier": 0.0,
                    "final_score": raw_score,
                    "is_fast": False,
                    "is_overrun": False,
                    "speed_bonus_eligible": False,
                }

            score = float(timing_mod["final_score"])
            feedback["raw_evaluator_score"] = raw_score
            feedback["timing_modifier"] = timing_mod["timing_modifier"]
            feedback["timing_score"] = timing_mod["timing_score"]
            feedback["time_ratio"] = timing_mod["time_ratio"]
            feedback["time_taken_sec"] = timing_data.get("time_taken_sec", 0.0)
            feedback["allowed_time_sec"] = timing_data.get("allowed_time_sec", 60.0)
            feedback["final_score"] = score
            feedback["attempt_number"] = lifetime_attempt_num
            if comparison:
                feedback["comparison"] = comparison

            # Save attempt to SQLite; best-answer status is decided by the backend rule only
            # (eligible = authoritatively correct/partially correct), never defaulted to True.
            save_res = None
            attempt_payload = {
                "candidate_id": cid,
                "session_id": sid,
                "question_id": qid,
                "parent_question_id": parent_qid,
                "attempt_type": "followup" if is_followup else "primary",
                "answer_type": "verbal",
                "transcript": transcript,
                "raw_score": raw_score,
                "validated_score": raw_score,
                "covered_concepts": eval_result.get("correct_claims", []) or eval_result.get("covered_concepts", []),
                "missing_concepts": eval_result.get("missing_concepts", []),
                "incorrect_claims": eval_result.get("incorrect_claims", []),
                "feedback_json": feedback,
                "attempt_number": lifetime_attempt_num,
            }
            if cid:
                try:
                    from services.storage.database import save_attempt
                    save_res = save_attempt(attempt_payload)
                except Exception:
                    save_res = None
            is_best_flag, best_answer = self._resolve_best_answer(qid, save_res, attempt_payload, is_followup)
            feedback["is_best"] = bool(is_best_flag)
            feedback["authoritative_best_answer"] = best_answer is not None
            feedback["best_answer"] = best_answer

            # Phase 1/2: concept evidence + recovery targeting (verbal only, matching
            # the existing weakness-map precedent of excluding code attempts from
            # concept-level classification -- see concept_evidence.py docstring).
            self._record_concept_evidence(current_q or {}, eval_result, attempt_payload, save_res, is_followup)

            attempt_rec = {
                "question": current_q or {},
                "transcript": transcript,
                "raw_score": raw_score,
                "validated_score": raw_score,
                "score": score,
                "feedback": feedback,
                "timing_mod": timing_mod,
                "eval_result": eval_result,
                "attempt_number": lifetime_attempt_num,
                "is_best": bool(is_best_flag),
            }
            self._active_question_attempts.setdefault(qid, []).append(attempt_rec)

            self._pre_attempt_state = {
                "scores_len": len(self._state["scores"]),
                "answers_len": len(self._state["answers"]),
                "current_difficulty": self._state.get("current_difficulty"),
                "difficulty_history_len": len(self._state.get("difficulty_history", [])),
                "main_questions_count": int(self._state.get("main_questions_count", 0)),
                "followups_count": int(self._state.get("followups_count", 0)),
                "consecutive_followups": int(self._state.get("consecutive_followups", 0)),
                "followup_history_len": len(self._state.get("followup_history", [])),
                "code_streak": int(self._state.get("code_streak", 0)),
                "verbal_streak": int(self._state.get("verbal_streak", 0)),
                "last_question_type": str(self._state.get("last_question_type", "")),
                "pending_comprehensive_feedback_root": self._state.get("pending_comprehensive_feedback_root"),
            }

            # Update state first (so _adapt_difficulty sees correct answered count)
            self._update_session_state(
                current_q or {}, score, feedback, transcript=transcript,
                raw_score=raw_score, timing_mod=timing_mod,
            )

            # Adapt difficulty (RL difficulty policy)
            should_defer = self._defer_rl or self._in_retry_turn.get(qid, False)
            if not should_defer:
                new_diff, reason, action = await self._adapt_difficulty(score)
                self._rl_adapted_turns.add(qid)
            else:
                new_diff = int(self._state.get("current_difficulty", 3))
                reason = "Turn in progress — RL adaptation deferred to question finalization"
                action = "Pending"

            # Follow-up decision is owned by Follow-Up Agent (decoupled from RL difficulty)
            followup_injected = await self._decide_and_inject_followup(
                current_q or {}, transcript=transcript, eval_result=eval_result
            )

            self._log_turn({
                "question_id": qid,
                "transcript": transcript,
                "raw_score": raw_score,
                "score": score,
                "timing_modifier": timing_mod["timing_modifier"],
                "timing_score": timing_mod["timing_score"],
                "action": action,
                "new_difficulty": new_diff,
                "time_norm": self._state.get("last_time_norm", 0.0),
                "attempts": attempts,
                "attempt_number": lifetime_attempt_num,
            })

            self._state["pending_next"] = True

            all_done = self._no_further_turn()

            return {
                "feedback": feedback,
                "difficulty_update": {
                    "new_difficulty": new_diff,
                    "reason": reason,
                    "action": action,
                },
                "next_action": "session_end" if all_done else "wait_for_next",
            }



    def _fail_closed_evaluator_unavailable(self, transcript: str, qid: str, attempts: int, eval_result: dict, prior_timing: dict) -> dict:
        """The authoritative evaluator produced no result (outage/timeout): this is an infrastructure failure, not a candidate score.

        Nothing is scored: no score/answer is appended, difficulty is not adapted, no attempt is persisted, the attempt is not
        counted and the timer restarts so the candidate can retry. The failure is recorded in `infrastructure_errors` and the log.
        Called with the session lock held.
        """
        remaining = self._attempt_counts.get(qid, 0) - attempts
        if remaining > 0:
            self._attempt_counts[qid] = remaining
        else:
            self._attempt_counts.pop(qid, None)
        for key, val in prior_timing.items():
            if val is _UNSET:
                self._state.pop(key, None)
            else:
                self._state[key] = val
        if self._timer:
            dur_min = float(self._state.get("duration_minutes", 30))
            max_q = int(self._state.get("num_questions", 15))
            self._timer_snapshot = self._timer.start(allowed_time_sec=dur_min * 60.0 / max(max_q, 1))
        reason = eval_result.get("justification") or "Authoritative verbal evaluation service is unavailable."
        self._state.setdefault("infrastructure_errors", []).append({
            "question_id": qid,
            "type": "evaluator_unavailable",
            "error": reason,
        })
        self._log_turn({"question_id": qid, "infrastructure_error": "evaluator_unavailable", "transcript": transcript, "scored": False})
        feedback = {
            "status": "evaluator_unavailable",
            "decision_source": "evaluator_unavailable",
            "infrastructure_failure": True,
            "final_score": None,
            "raw_evaluator_score": None,
            "grade": "Unscored",
            "score_breakdown": {},
            "justification": reason,
            "narrative_feedback": "The evaluation service is unavailable, so this answer was not scored and does not count against you. Please try again.",
            "transcript": transcript or "",
            "covered_concepts": [],
            "missing_concepts": [],
            "llm_status": "llm_skipped",
            "is_best": False,
            "authoritative_best_answer": False,
        }
        return {"feedback": feedback, "difficulty_update": None, "next_action": "retry_answer"}

    async def handle_code_submission(
        self,
        code: str,
        question_id: str,
        passed: bool,
        tests_passed: int,
        tests_total: int,
        stdout: str,
        stderr: str,
        status: str = "",
        client_submission_id: str = "",
        test_results: Optional[list] = None,
    ) -> dict:
        """
        Handle a code submission end-to-end.
        Returns: {feedback, difficulty_update|None, hint|None, next_action}, or
        {type: "error", message} if `question_id` refers to a question the session has
        already moved past (a stale/duplicate-resend from a client that hasn't caught up
        with `next_question` yet) — rejected rather than silently re-scored.
        """
        async with self._lock:
            if question_id and self._is_stale_question(question_id):
                return {
                    "type": "error",
                    "message": "This question has already been completed. Please refresh.",
                }
            current_q = self._get_current_question(question_id)

            # Stop timer
            timing_data = {
                "time_taken_sec": 0.0,
                "allowed_time_sec": 180.0,
                "time_ratio": 1.0,
                "time_norm": 0.0,
                "is_overrun": False,
            }
            if self._timer and self._timer_snapshot:
                timing = self._timer.stop(self._timer_snapshot)
                timing_data.update(timing)
                self._state["last_time_norm"] = timing.get("time_norm", 0.0)
                self._state["last_time_overrun"] = timing.get("is_overrun", False)
                self._timer_snapshot = None

            qid = (current_q or {}).get("id", question_id)

            # Persistence & comparison lookup
            cid = str(self._state.get("candidate_id", ""))
            sid = str(self._state.get("id", ""))
            is_followup = bool(
                str(qid).startswith("fu_")
                or (current_q or {}).get("parent_question_id")
                or (current_q or {}).get("is_followup")
            )
            parent_qid = (current_q or {}).get("parent_question_id") if is_followup else None

            lifetime_attempt_num = 1
            comparison = None
            if cid:
                try:
                    from services.storage.database import compare_with_previous_best, get_question_attempts
                    past_attempts = get_question_attempts(cid, qid)
                    lifetime_attempt_num = len(past_attempts) + 1
                    code_tentative_score = (tests_passed / max(tests_total, 1)) if tests_total > 0 else (0.85 if passed else 0.35)
                    comparison = compare_with_previous_best(
                        candidate_id=cid,
                        question_id=qid,
                        current_eval={"validated_score": code_tentative_score, "missing_concepts": [] if passed else ["Correct test cases"]},
                    )
                except Exception:
                    pass
            else:
                lifetime_attempt_num = len(self._active_question_attempts.get(qid, [])) + 1

            # Evaluate code
            result = self._evaluate_code(
                code, current_q or {},
                passed, tests_passed, tests_total, stdout, stderr,
                attempt_number=lifetime_attempt_num,
                comparison=comparison,
                status=status,
                test_results=test_results,
            )

            raw_score = float(result.get("final_score", 0.5))
            if self._timer:
                timing_mod = self._timer.compute_timing_modifier(
                    raw_score=raw_score,
                    time_ratio=timing_data.get("time_ratio", 1.0),
                )
            else:
                timing_mod = {
                    "raw_score": raw_score,
                    "time_ratio": timing_data.get("time_ratio", 1.0),
                    "timing_score": 1.0,
                    "timing_modifier": 0.0,
                    "final_score": raw_score,
                    "is_fast": False,
                    "is_overrun": False,
                    "speed_bonus_eligible": False,
                }

            score = float(timing_mod["final_score"])
            result["raw_evaluator_score"] = raw_score
            result["timing_modifier"] = timing_mod["timing_modifier"]
            result["timing_score"] = timing_mod["timing_score"]
            result["time_ratio"] = timing_mod["time_ratio"]
            result["time_taken_sec"] = timing_data.get("time_taken_sec", 0.0)
            result["allowed_time_sec"] = timing_data.get("allowed_time_sec", 180.0)
            result["final_score"] = score
            result["attempt_number"] = lifetime_attempt_num
            if comparison:
                result["comparison"] = comparison

            # Save attempt to SQLite; best-answer status is decided by the backend rule only
            # (eligible = authoritatively correct/partially correct), never defaulted to True.
            save_res = None
            attempt_payload = {
                "candidate_id": cid,
                "session_id": sid,
                "question_id": qid,
                "parent_question_id": parent_qid,
                "attempt_type": "followup" if is_followup else "primary",
                "answer_type": "code",
                "code_submitted": code,
                "raw_score": raw_score,
                "validated_score": raw_score,
                "covered_concepts": result.get("strong_points", []),
                "missing_concepts": result.get("missing_concepts", []),
                "feedback_json": result,
                "attempt_number": lifetime_attempt_num,
                "client_submission_id": client_submission_id or None,
            }
            if cid:
                try:
                    from services.storage.database import save_attempt
                    save_res = save_attempt(attempt_payload)
                except Exception:
                    save_res = None
            is_best_flag, best_answer = self._resolve_best_answer(qid, save_res, attempt_payload, is_followup)
            result["is_best"] = bool(is_best_flag)
            result["authoritative_best_answer"] = best_answer is not None
            result["best_answer"] = best_answer
            is_duplicate_submission = bool(save_res and save_res.get("duplicate_submission"))
            result["duplicate_submission"] = is_duplicate_submission
            if is_duplicate_submission:
                # `lifetime_attempt_num` above was computed from a pre-insert DB count,
                # before save_attempt's idempotency check ran -- it does not know this
                # request didn't actually create a new row. Report the real, already-
                # recorded attempt number instead of silently incrementing it.
                lifetime_attempt_num = int(save_res.get("attempt_number", lifetime_attempt_num))
                result["attempt_number"] = lifetime_attempt_num

                # Critical idempotency requirement: a resend must not reprocess session
                # state a second time -- _update_session_state/_adapt_difficulty below
                # would otherwise double-count this answer (main_questions_count,
                # scores, difficulty adaptation, follow-up injection) even though the
                # DB layer above correctly deduped the attempt row. Return the exact
                # response already computed for the original submission instead.
                existing = next(
                    (r for r in self._active_question_attempts.get(qid, [])
                     if r.get("client_submission_id") == client_submission_id and client_submission_id),
                    None,
                )
                if existing is not None:
                    dup_feedback = dict(existing["feedback"])
                    dup_feedback["duplicate_submission"] = True
                    return {
                        "feedback": dup_feedback,
                        "difficulty_update": existing.get("difficulty_update"),
                        "next_action": "session_end" if self._no_further_turn() else "wait_for_next",
                    }
                # No in-memory record (e.g. a restart between the original submission
                # and this resend) -- state was never reprocessed for it in this
                # process either, so it's still correct to skip reprocessing now;
                # just report the freshly-recomputed (but not re-applied) feedback.
                return {
                    "feedback": result,
                    "difficulty_update": None,
                    "next_action": "session_end" if self._no_further_turn() else "wait_for_next",
                }

            attempt_rec = {
                "question": current_q or {},
                "code": code,
                "raw_score": raw_score,
                "validated_score": raw_score,
                "score": score,
                "feedback": result,
                "timing_mod": timing_mod,
                "eval_result": result,
                "attempt_number": lifetime_attempt_num,
                "is_best": bool(is_best_flag),
                "client_submission_id": client_submission_id or None,
            }
            self._active_question_attempts.setdefault(qid, []).append(attempt_rec)

            self._pre_attempt_state = {
                "scores_len": len(self._state["scores"]),
                "answers_len": len(self._state["answers"]),
                "current_difficulty": self._state.get("current_difficulty"),
                "difficulty_history_len": len(self._state.get("difficulty_history", [])),
                "main_questions_count": int(self._state.get("main_questions_count", 0)),
                "followups_count": int(self._state.get("followups_count", 0)),
                "consecutive_followups": int(self._state.get("consecutive_followups", 0)),
                "followup_history_len": len(self._state.get("followup_history", [])),
                "code_streak": int(self._state.get("code_streak", 0)),
                "verbal_streak": int(self._state.get("verbal_streak", 0)),
                "last_question_type": str(self._state.get("last_question_type", "")),
                "pending_comprehensive_feedback_root": self._state.get("pending_comprehensive_feedback_root"),
            }

            # Update state
            self._update_session_state(
                current_q or {}, score, result, code=code,
                raw_score=raw_score, timing_mod=timing_mod,
            )

            # Adapt difficulty
            should_defer = self._defer_rl or self._in_retry_turn.get(qid, False)
            if not should_defer:
                new_diff, reason, action = await self._adapt_difficulty(score)
                self._rl_adapted_turns.add(qid)
            else:
                new_diff = int(self._state.get("current_difficulty", 3))
                reason = "Turn in progress — RL adaptation deferred to question finalization"
                action = "Pending"

            if action == "Follow-up":
                await self._inject_followup_question(current_q or {}, context_text=code[:400], eval_result=result)

            self._log_turn({
                "question_id": qid,
                "code": code[:200],
                "raw_score": raw_score,
                "score": score,
                "timing_modifier": timing_mod["timing_modifier"],
                "timing_score": timing_mod["timing_score"],
                "action": action,
                "new_difficulty": new_diff,
                "passed": passed,
                "attempt_number": lifetime_attempt_num,
            })

            self._state["pending_next"] = True

            all_done = self._no_further_turn()

            # Attach the resolved difficulty_update to the stored attempt record (same
            # dict object held in _active_question_attempts) so a later duplicate
            # resend's short-circuit above can return exactly what was already decided,
            # without calling _adapt_difficulty a second time.
            attempt_rec["difficulty_update"] = {
                "new_difficulty": new_diff,
                "reason": reason,
                "action": action,
            }

            return {
                "feedback": result,
                "difficulty_update": {
                    "new_difficulty": new_diff,
                    "reason": reason,
                    "action": action,
                },
                "next_action": "session_end" if all_done else "wait_for_next",
            }


    def _rollback_tentative_attempt(self) -> None:
        """Rollback tentative additions to session state made by the most recent attempt."""
        if not self._pre_attempt_state:
            return
        target_s_len = self._pre_attempt_state["scores_len"]
        target_a_len = self._pre_attempt_state["answers_len"]
        target_d_len = self._pre_attempt_state["difficulty_history_len"]

        while len(self._state["scores"]) > target_s_len:
            self._state["scores"].pop()
        while len(self._state.get("raw_scores", [])) > target_s_len:
            self._state["raw_scores"].pop()
        while len(self._state.get("timing_scores", [])) > target_s_len:
            self._state["timing_scores"].pop()
        while len(self._state.get("timing_modifiers", [])) > target_s_len:
            self._state["timing_modifiers"].pop()
        while len(self._state["answers"]) > target_a_len:
            self._state["answers"].pop()
        while len(self._state.get("difficulty_history", [])) > target_d_len:
            self._state["difficulty_history"].pop()
        if self._pre_attempt_state.get("current_difficulty") is not None:
            self._state["current_difficulty"] = self._pre_attempt_state["current_difficulty"]
        # A retried attempt must not consume a primary-question slot (or leave follow-up counters inflated).
        for key in ("main_questions_count", "followups_count", "consecutive_followups"):
            if key in self._pre_attempt_state:
                self._state[key] = self._pre_attempt_state[key]
        # A retried attempt must not corrupt code/verbal streak bookkeeping either --
        # _update_session_state bumps these on every tentative attempt, including
        # ones later discarded by a retry, so they must roll back exactly like scores/answers.
        for key in ("code_streak", "verbal_streak", "last_question_type"):
            if key in self._pre_attempt_state:
                self._state[key] = self._pre_attempt_state[key]
        if "followup_history_len" in self._pre_attempt_state:
            del self._state.setdefault("followup_history", [])[self._pre_attempt_state["followup_history_len"]:]
        # A retried follow-up-2 attempt must not leave a stale comprehensive-feedback
        # trigger armed from the discarded attempt (_update_session_state sets this
        # tentatively, same as the streak fields above).
        if "pending_comprehensive_feedback_root" in self._pre_attempt_state:
            prior = self._pre_attempt_state["pending_comprehensive_feedback_root"]
            if prior is None:
                self._state.pop("pending_comprehensive_feedback_root", None)
            else:
                self._state["pending_comprehensive_feedback_root"] = prior


    # ── Primary-question budget (num_questions counts PRIMARY questions only) ──────────────────────────
    # Follow-ups are continuations of a primary question: they are queued in addition to the primary questions,
    # never displace one, and do not consume the budget. `main_questions_count` (incremented in
    # _update_session_state for non-follow-up turns, restored on retry rollback) is the authoritative counter.

    @staticmethod
    def _is_followup_q(q: Optional[dict]) -> bool:
        """True if `q` is a follow-up (by id prefix, parent linkage, source agent, or explicit flag)."""
        q = q or {}
        return bool(
            str(q.get("id", "")).startswith("fu_")
            or q.get("parent_question_id")
            or q.get("source") in {"qwen_followup", "non_llm_structured_recovery", "qwen_1.5b_llm"}
            or q.get("is_followup")
        )

    def _primary_budget(self) -> int:
        """Configured number of primary questions for this session (`num_questions`, default 15)."""
        return int(self._state.get("num_questions", 15))

    def _primary_budget_exhausted(self) -> bool:
        """True once `main_questions_count` has reached the primary budget."""
        return int(self._state.get("main_questions_count", 0)) >= self._primary_budget()

    def _no_further_turn(self) -> bool:
        """True when nothing will be delivered after the current turn.

        Policy: once the primary budget is spent, only a follow-up already queued for the just-answered question
        is still delivered (this includes a follow-up to the final primary question, subject to the same
        consecutive-follow-up cap as everywhere else); the session ends after it is answered. Otherwise the
        session ends only when the queue is exhausted."""
        nxt = self._current_q_index + 1
        if nxt >= len(self._question_queue):
            return True
        if self._primary_budget_exhausted():
            return not self._is_followup_q(self._question_queue[nxt])
        return False

    def _decorate_question_payload(self, q: dict, idx: int) -> dict:
        """Add turn/primary/follow-up numbering to a question payload copy, and redact
        hidden test cases before this dict goes out over the wire.

        `turn_index` is kept (position in the delivered sequence, follow-ups included) for API compatibility;
        `primary_question_index` counts primary questions only; a follow-up carries the index of the primary
        question it continues in `parent_question_index`.

        The caller always passes a shallow `dict(raw_q)` copy, so rebinding `q["test_cases"]`
        to a new list here (rather than mutating entries in place) leaves the original
        question-bank test cases — the server-side re-execution source of truth — untouched."""
        is_fu = self._is_followup_q(q)
        primaries = sum(1 for x in self._question_queue[:idx + 1] if not self._is_followup_q(x))
        q["turn_index"] = idx + 1
        q["total_questions"] = self._primary_budget()
        q["is_followup"] = is_fu
        q["primary_question_index"] = max(primaries, 1)
        q["parent_question_index"] = max(primaries, 1) if is_fu else None

        test_cases = q.get("test_cases")
        if isinstance(test_cases, list):
            redacted = []
            for tc in test_cases:
                if not isinstance(tc, dict):
                    redacted.append(tc)
                elif tc.get("is_hidden"):
                    redacted.append({
                        "id": tc.get("id"),
                        "is_hidden": True,
                        "is_mandatory": tc.get("is_mandatory", False),
                    })
                else:
                    redacted.append(dict(tc))
            q["test_cases"] = redacted
        return q

    def _count_skipped_turn(self, q: Optional[dict]) -> None:
        """A skipped question is a consumed turn: it counts toward the primary budget (or the follow-up count)."""
        if self._is_followup_q(q):
            self._state["followups_count"] = int(self._state.get("followups_count", 0)) + 1
            self._state["consecutive_followups"] = int(self._state.get("consecutive_followups", 0)) + 1
        else:
            self._state["main_questions_count"] = int(self._state.get("main_questions_count", 0)) + 1
            self._state["consecutive_followups"] = 0

    def _resolve_best_answer(self, qid, save_res, this_attempt, is_followup):
        """Backend-authoritative best-answer fields for the feedback payload.

        Only attempts classified correct/partially correct by the authoritative evaluation can be best
        (services/storage/best_answer.py). `save_res` is the SQLite result when persistence worked; otherwise the
        same rule is applied to this session's in-memory attempts. Returns (is_best, best_answer|None)."""
        from services.storage.best_answer import select_best
        if save_res is not None:
            best = save_res.get("current_best")
            is_best = bool(save_res.get("is_best")) and best is not None
        elif is_followup:
            best, is_best = None, False
        else:
            pool = [this_attempt]
            for rec in self._active_question_attempts.get(qid, []):
                pool.append({
                    "attempt_type": "primary",
                    "answer_type": "code" if "code" in rec else "verbal",
                    "validated_score": rec.get("validated_score", rec.get("raw_score", 0.0)),
                    "feedback_json": rec.get("feedback") or {},
                    "missing_concepts": (rec.get("eval_result") or {}).get("missing_concepts", []),
                    "attempt_number": rec.get("attempt_number", 0),
                    "transcript": rec.get("transcript", ""),
                    "code_submitted": rec.get("code", ""),
                })
            best = select_best(pool)
            is_best = best is not None and best is this_attempt
        if best is None:
            return False, None
        return is_best, {
            "attempt_number": best.get("attempt_number"),
            "answer": best.get("transcript") or best.get("code_submitted") or "",
            "validated_score": best.get("validated_score"),
        }

    @staticmethod
    def _select_best_attempt(attempts: List[dict]) -> dict:
        """
        Deterministic best attempt selection:
        1. Highest validated technical score (raw_score)
        2. Fewest missing concepts
        3. Most recent attempt
        """
        if not attempts:
            return {}
        if len(attempts) == 1:
            return attempts[0]

        def key_fn(item):
            """Sort key: (score, -missing_concept_count, attempt_number), highest score wins ties by fewer gaps then recency."""
            s = round(float(item.get("raw_score", item.get("validated_score", item.get("score", 0.0)))), 4)
            ev = item.get("eval_result") or item.get("feedback") or {}
            missing_count = len(ev.get("missing_concepts", []))
            att_num = int(item.get("attempt_number", 0))
            return (s, -missing_count, att_num)

        return max(attempts, key=key_fn)


    async def handle_retry(self, question_id: str = "") -> dict:
        """
        Prepare current question for another attempt by the candidate.
        Invariants:
        - _current_q_index remains unchanged.
        - Question turn does NOT advance.
        - pending_next is reset to False.
        - Tentative additions to scores/answers are rolled back so RL adapts only once on final best.
        - Timer restarts.
        """
        async with self._lock:
            current_q = self._get_current_question(question_id)
            if not current_q:
                return {"type": "error", "message": "No active question to retry"}

            self._rollback_tentative_attempt()
            self._state["pending_next"] = False
            qid = current_q.get("id")
            if qid:
                self._in_retry_turn[qid] = True
                self._rl_adapted_turns.discard(qid)
                # Clean up any unserved follow-up injected for this question
                if self._current_q_index + 1 < len(self._question_queue):
                    nxt = self._question_queue[self._current_q_index + 1]
                    if nxt.get("parent_question_id") == qid or (
                        str(nxt.get("id", "")).startswith("fu_") and not nxt.get("answered")
                    ):
                        self._question_queue.pop(self._current_q_index + 1)

            # Restart timer
            if self._timer:
                dur_min = float(self._state.get("duration_minutes", 30))
                max_q = int(self._state.get("num_questions", 15))
                allowed = dur_min * 60.0 / max(max_q, 1)
                self._timer_snapshot = self._timer.start(allowed_time_sec=allowed)

            q_payload = self._decorate_question_payload(dict(current_q), self._current_q_index)
            attempts_list = self._active_question_attempts.get(qid, [])
            q_payload["current_attempt_count"] = len(attempts_list)

            return {
                "type": "retry_ready",
                "payload": q_payload,
            }


    async def handle_next_question(self) -> dict:
        """
        Advance to the next question. Idempotent on duplicate events.
        Returns: {type: "question", payload: q} | {type: "session_end", payload: {...}}
        """
        async with self._lock:
            if self._cached_report is not None:
                # Session already finalized: duplicate event
                return {"type": "session_end", "payload": {
                    "report_id": self._cached_report["id"],
                    "overall_score": self._cached_report.get("overall_score", 0.0),
                }}

            if not self._state.get("pending_next", False):
                # Duplicate event — return current question unchanged
                if self._current_q_index < len(self._question_queue):
                    raw_q = self._question_queue[self._current_q_index]
                    return {"type": "question",
                            "payload": self._decorate_question_payload(dict(raw_q), self._current_q_index)}
                report = await self._finalize_session()
                return {"type": "session_end", "payload": {
                    "report_id": report["id"],
                    "overall_score": report.get("overall_score", 0.0),
                }}

            # Finalize turn using the best attempt if multiple attempts were made, or adapt RL if deferred
            if self._current_q_index < len(self._question_queue):
                curr_q = self._question_queue[self._current_q_index]
                qid = curr_q.get("id")
                attempts = self._active_question_attempts.get(qid, [])
                best = self._select_best_attempt(attempts) if attempts else None
                if len(attempts) > 1 and best:
                    self._rollback_tentative_attempt()
                    self._update_session_state(
                        curr_q, best["score"], best["feedback"],
                        transcript=best.get("transcript"), code=best.get("code"),
                        raw_score=best.get("raw_score"), timing_mod=best.get("timing_mod"),
                    )

                if qid and qid not in self._rl_adapted_turns:
                    best_score = best["score"] if best else (self._state["scores"][-1] if self._state["scores"] else 0.5)
                    await self._adapt_difficulty(best_score)
                    self._rl_adapted_turns.add(qid)
                if qid:
                    self._in_retry_turn[qid] = False

            # The answer for this turn is now finalized (no further retry is possible
            # once we advance past it) -- this is the authoritative point to check for
            # newly-achieved milestones, per the Phase 1 finalization definition.
            new_milestone_events = self._check_and_persist_new_milestones()

            # Comprehensive feedback (second-follow-up completion): scheduled as a
            # background task, never awaited here, so it never delays serving the
            # next question. _update_session_state only arms this flag once the
            # answer is genuinely finalized and not a tentative/rolled-back retry.
            pending_root = self._state.pop("pending_comprehensive_feedback_root", None)
            if pending_root:
                # Tell the client generation has started immediately (Part 7.2's
                # lifecycle), so it can show a "generating" state instead of silence;
                # the background task below later overwrites this with a terminal
                # completed/failed outcome once it finishes.
                self._mark_comprehensive_feedback_result(pending_root, "generating", None)
                asyncio.create_task(self._generate_comprehensive_feedback_background(pending_root))

            self._pre_attempt_state = None
            self._state["pending_next"] = False
            self._current_q_index += 1
            # None when the queue is exhausted, or the primary budget is spent and no follow-up is pending
            q = self._select_and_send_question()
            if q is None:
                report = await self._finalize_session()
                return {"type": "session_end", "milestone_events": new_milestone_events, "payload": {
                    "report_id": report["id"],
                    "overall_score": report.get("overall_score", 0.0),
                }}
            return {"type": "question", "milestone_events": new_milestone_events, "payload": q}


    async def request_hint(self, question_id: str) -> dict:
        """
        Return a hint for the given question from Qwen microservice.
        Returns explicit llm_unavailable state if Qwen service is unreachable.
        """
        q = next((x for x in self._question_queue if x.get("id") == question_id), None)
        if q is None:
            return {"status": "error", "text": "Question not found.", "error": "Invalid question_id"}
        # Recorded regardless of _get_hint's outcome (even an "unavailable" fallback
        # still shows the candidate hint text) -- read back by _update_session_state
        # below so the eventual answer's hint_given reflects a real request, and by
        # _generate_report's hints_used count and the 💡-marked question rows.
        self._state.setdefault("hinted_question_ids", set()).add(question_id)
        return await self._get_hint(q, mode="hint")


    async def skip_question(self, question_id: str) -> dict:
        """
        Skip current question (score 0). Does NOT add to answers array.
        Returns: {type: "question"} | {type: "session_end"}
        """
        async with self._lock:
            skipped = (self._question_queue[self._current_q_index]
                       if self._current_q_index < len(self._question_queue) else None)
            self._state["scores"].append(0.0)
            self._state.setdefault("raw_scores", []).append(0.0)
            self._state.setdefault("timing_scores", []).append(0.0)
            self._state.setdefault("timing_modifiers", []).append(0.0)
            self._count_skipped_turn(skipped)
            self._current_q_index += 1

            q = self._select_and_send_question()

            if q is None:
                report = await self._finalize_session()
                return {"type": "session_end", "payload": {
                    "report_id": report["id"],
                    "overall_score": report.get("overall_score", 0.0),
                }}
            return {"type": "question", "payload": q}


    async def end(self) -> dict:
        """Finalize session and return full report dict. Idempotent."""
        async with self._lock:
            return await self._finalize_session()

    # ── Private helpers ───────────────────────────────────────────────────

    def _get_current_question(self, question_id: str) -> Optional[dict]:
        """Find question by id or fall back to current index."""
        if question_id:
            q = next((x for x in self._question_queue if x.get("id") == question_id), None)
            if q:
                return q
        if self._current_q_index < len(self._question_queue):
            return self._question_queue[self._current_q_index]
        return None

    def _is_stale_question(self, question_id: str) -> bool:
        """True if `question_id` identifies a question at an earlier position than
        `_current_q_index` — i.e. the session has already moved past it via
        `next_question`/`skip_question`. A submission against such a question is a
        stale resend (duplicate WS message, client that missed the turn advance, or a
        reconnect racing an in-flight `next_question`) and must be rejected rather than
        silently re-scored against an already-finalized question."""
        for idx, q in enumerate(self._question_queue):
            if q.get("id") == question_id:
                return idx < self._current_q_index
        return False

    def _select_and_send_question(self) -> Optional[dict]:
        """
        Pick the best question at current_q_index for the current difficulty/type.
        Ensures the initial question (index 0) is Easy/Easy-Medium (difficulty <= 2).
        Starts the question timer. Returns the question dict or None (session done).
        """
        max_q = self._primary_budget()
        if self._current_q_index >= len(self._question_queue):
            return None
        if self._primary_budget_exhausted() and not self._is_followup_q(self._question_queue[self._current_q_index]):
            return None     # primary budget spent; only a pending follow-up may still be delivered

        # The initial question must be Easy / Easy-Medium (difficulty <= 2)
        target_diff = 2 if self._current_q_index == 0 else int(self._state.get("current_difficulty", 3))

        self._prepare_next_question(
            target_diff,
            str(self._state.get("next_question_type", "")),
        )
        raw_q = self._question_queue[self._current_q_index]
        q = self._decorate_question_payload(dict(raw_q), self._current_q_index)
        self._state["question_index"] = self._current_q_index

        cid = self._state.get("candidate_id")
        if cid:
            try:
                from services.storage.database import get_best_attempt
                best_att = get_best_attempt(cid, q["id"])
                if best_att:
                    q["historical_best"] = {
                        "attempt_number": best_att.get("attempt_number"),
                        "answer": best_att.get("transcript") or best_att.get("code_submitted") or "",
                        "final_score": best_att.get("validated_score"),
                        "grade": (best_att.get("feedback_json") or {}).get("grade") if isinstance(best_att.get("feedback_json"), dict) else "Average",
                        "covered_concepts": best_att.get("covered_concepts", []),
                        "missing_concepts": best_att.get("missing_concepts", []),
                        "created_at": best_att.get("created_at"),
                    }
            except Exception:
                pass

        if self._timer:
            dur_min = float(self._state.get("duration_minutes", 30))
            n_q = max(max_q, 1)
            allowed = dur_min * 60.0 / n_q
            self._timer_snapshot = self._timer.start(allowed_time_sec=allowed)

        return q



    def _prepare_next_question(self, target_diff: int, preferred_type: str = "") -> None:
        """Re-order question_queue so the best match is at current_q_index."""
        start = self._current_q_index
        if start >= len(self._question_queue):
            return

        # If current question is an injected follow-up, do NOT re-order or swap it
        curr = self._question_queue[start]
        if (
            str(curr.get("id", "")).startswith("fu_")
            or curr.get("parent_question_id")
            or curr.get("is_followup")
            or curr.get("source") == "qwen_followup"
        ):
            return

        candidates = self._question_queue[start:]
        if not candidates:
            return

        best_offset = 0
        best_score = None
        last_topic = str(self._state.get("last_topic", ""))
        topic_counts = self._state.get("topic_counts", {})

        for offset, q in enumerate(candidates):
            q_type = "code" if q.get("type") == "code" else "verbal"
            type_penalty = 0 if (not preferred_type or q_type == preferred_type) else 1
            diff_penalty = abs(int(q.get("difficulty", 3)) - int(target_diff))
            repeat_penalty = 1 if q.get("topic", "") == last_topic else 0
            diversity_penalty = float(topic_counts.get(q.get("topic", ""), 0)) * 0.2
            score = (type_penalty, diff_penalty + repeat_penalty + diversity_penalty, offset)
            if best_score is None or score < best_score:
                best_score = score
                best_offset = offset

        pick = start + best_offset
        if pick != start:
            self._question_queue[start], self._question_queue[pick] = (
                self._question_queue[pick], self._question_queue[start]
            )

    def _next_type_from_action(self, action_name: str, score: float, prev_type: str) -> str:
        """Determine the preferred type (code/verbal) for the next question.

        Thin delegator: all actual priority logic lives in
        `agents.question_selector.question_type_policy.decide_question_type`
        (the single centralized QuestionTypePolicy) — never duplicated here.
        `action_name` must already be the post-guardrail applied difficulty
        action; this method never reads or writes `current_difficulty`.
        """
        code_streak = int(self._state.get("code_streak", 0))
        verbal_streak = int(self._state.get("verbal_streak", 0))

        if not _QTYPE_POLICY_READY or question_type_policy is None:
            # Should not happen (pure-stdlib module, no optional deps) --
            # degrade to the session's own deterministic initial default
            # rather than crash the turn.
            return "verbal"

        upcoming = self._question_queue[self._current_q_index + 1:]
        coding_available = any(q.get("type") == "code" for q in upcoming)
        verbal_available = any(q.get("type") != "code" for q in upcoming)

        coding_target = self._state.get("coding_target")
        coding_quota_remaining = None
        turns_remaining = None
        if coding_target is not None:
            coding_done = sum(
                1 for a in self._state.get("answers", [])
                if a.get("type") == "code"
            )
            coding_quota_remaining = max(0, int(coding_target) - coding_done)
            turns_remaining = max(0, self._primary_budget() - int(self._state.get("main_questions_count", 0)))

        decision = question_type_policy.decide_question_type(
            code_streak=code_streak,
            verbal_streak=verbal_streak,
            score=score,
            applied_action=action_name,
            previous_type=prev_type,
            coding_available=coding_available,
            verbal_available=verbal_available,
            coding_quota_remaining=coding_quota_remaining,
            turns_remaining=turns_remaining,
            proposed_action=self._state.get("proposed_difficulty_action"),
        )
        self._state["question_type_decision"] = {
            "selected_type": decision.selected_type,
            "preferred_type": decision.preferred_type,
            "reason": decision.reason,
            "fallback": decision.fallback,
            "eligible": decision.eligible,
            "details": decision.details,
        }
        # selected_type is only None when neither type has an eligible question
        # left in the queue (Case E) -- the session-end path (queue exhaustion)
        # already handles that separately, so fall back to the raw preference
        # here purely so `next_question_type` always holds a valid string.
        return decision.selected_type or decision.preferred_type

    # ── Phase 1/2: evidence tracking + topic-aware routing ──────────────────
    # Purely additive instrumentation around the existing PPO/guardrail/
    # QuestionTypePolicy pipeline above -- see agents/evidence/concept_evidence.py
    # and agents/question_selector/topic_router.py module docstrings for the
    # exact design contract. Every method here is wrapped so a failure (e.g.
    # DB unavailable, missing candidate_id in demo mode) degrades to "no
    # evidence available" rather than ever raising into the turn loop.

    def _init_topic_evidence(self) -> None:
        """Session start (Phase 2.2): load this candidate's topic-scoped historical
        evidence for the selected topics only -- a strong showing in one topic
        must never read as evidence for another."""
        self._state.setdefault("recovery_attempts_by_concept", {})
        self._state.setdefault("asked_concepts_this_session", [])
        self._state["recovery_target_concept"] = None
        self._state["recovery_target_difficulty"] = None
        session_topics = sorted({str(q.get("topic", "")) for q in self._question_queue if q.get("topic")})
        self._state["session_topic_keys"] = session_topics
        self._state["concept_evidence_events"] = []
        self._state["topic_concept_evidence"] = {}
        if not _EVIDENCE_READY or concept_evidence is None:
            return
        cid = str(self._state.get("candidate_id", ""))
        if not cid or not session_topics:
            return
        try:
            from services.storage.database import get_concept_evidence_events
            events = get_concept_evidence_events(cid, topics=session_topics)
            self._state["concept_evidence_events"] = events
            self._state["topic_concept_evidence"] = concept_evidence.summarize_topic_evidence(events, topics=session_topics)
        except Exception:
            pass

    def _record_concept_evidence(
        self,
        current_q: dict,
        eval_result: dict,
        attempt_payload: dict,
        save_res: Optional[dict],
        is_followup: bool,
    ) -> None:
        """After a verbal attempt is saved (Phase 1.2): expand its covered/missing
        concepts into per-concept evidence events, persist them, refresh this
        session's topic-scoped classification, and -- when this was a weak
        PRIMARY answer -- decide a recovery target concept for the NEXT
        question-selection pass (Phase 2.4). Never raises; a failure here
        only means evidence isn't recorded for this turn, nothing else.
        """
        if not _EVIDENCE_READY or concept_evidence is None or topic_router is None:
            return
        cid = str(self._state.get("candidate_id", ""))
        attempt_id = (save_res or {}).get("attempt_id")
        if not cid or not attempt_id or not current_q:
            return
        try:
            events = concept_evidence.extract_concept_events(
                candidate_id=cid,
                session_id=str(self._state.get("id", "")),
                attempt_id=str(attempt_id),
                question_id=str(attempt_payload.get("question_id", "")),
                parent_question_id=attempt_payload.get("parent_question_id"),
                topic=str(current_q.get("topic", "")),
                difficulty=current_q.get("difficulty"),
                attempt_type=attempt_payload.get("attempt_type", "primary"),
                covered_concepts=attempt_payload.get("covered_concepts", []),
                missing_concepts=attempt_payload.get("missing_concepts", []),
                question=current_q,
            )
            if events:
                try:
                    from services.storage.database import save_concept_evidence_events
                    save_concept_evidence_events(events)
                except Exception:
                    pass
                self._state["concept_evidence_events"].extend(events)
                asked = set(self._state.get("asked_concepts_this_session", []))
                asked.update(e["concept_key"] for e in events)
                self._state["asked_concepts_this_session"] = sorted(asked)

            session_topics = self._state.get("session_topic_keys", [])
            self._state["topic_concept_evidence"] = concept_evidence.summarize_topic_evidence(
                self._state["concept_evidence_events"], topics=session_topics
            )

            # Recovery targeting (Phase 2.4): only a PRIMARY struggle starts a new
            # recovery target -- a follow-up's own outcome already feeds the
            # independent-evidence rules at the classification level above, and
            # letting it ALSO re-target recovery risks a tight primary/follow-up
            # feedback loop the stop-probing rule isn't designed to bound.
            if is_followup:
                return
            missing = list(eval_result.get("missing_concepts", []))
            incorrect = list(eval_result.get("incorrect_claims", []))
            score = float(eval_result.get("final_score", attempt_payload.get("validated_score", 0.5)))
            weakest_gap = eval_result.get("weakest_gap")
            has_gap = bool(weakest_gap and "None" not in str(weakest_gap) and str(weakest_gap).strip() != "")
            is_weak = bool(missing or incorrect or score < 0.80 or has_gap)

            if not is_weak:
                self._state["recovery_target_concept"] = None
                self._state["recovery_target_difficulty"] = None
                return

            concept_text = (str(weakest_gap or "").strip()) or (missing[0] if missing else "")
            if not concept_text:
                self._state["recovery_target_concept"] = None
                self._state["recovery_target_difficulty"] = None
                return

            concept_key = concept_evidence.normalize_concept_text(concept_text)
            topic_key = str(current_q.get("topic", ""))
            topic_ev = self._state.get("topic_concept_evidence", {}).get(topic_key, {})
            concept_state = topic_ev.get(concept_key, {}).get("state")
            attempts_by_concept = self._state.setdefault("recovery_attempts_by_concept", {})
            attempts_so_far = int(attempts_by_concept.get(concept_key, 0))

            remaining_slots = max(0, self._primary_budget() - int(self._state.get("main_questions_count", 0)))
            all_topic_evidence = self._state.get("topic_concept_evidence", {})
            remaining_topics_needing_coverage = sum(
                1 for t in session_topics
                if t != topic_key and any(
                    v.get("state") in (concept_evidence.INSUFFICIENT, concept_evidence.TENTATIVE_GAP)
                    for v in all_topic_evidence.get(t, {}).values()
                )
            )

            if topic_router.should_attempt_recovery(
                concept_state=concept_state,
                recovery_attempts_so_far=attempts_so_far,
                remaining_primary_slots=remaining_slots,
                remaining_topics_needing_coverage=remaining_topics_needing_coverage,
            ):
                current_diff = int(self._state.get("current_difficulty", 3))
                self._state["recovery_target_concept"] = concept_key
                self._state["recovery_target_difficulty"] = max(1, current_diff - 1) if current_diff > 1 else current_diff
                attempts_by_concept[concept_key] = attempts_so_far + 1
            else:
                self._state["recovery_target_concept"] = None
                self._state["recovery_target_difficulty"] = None
        except Exception:
            pass

    def _log_routing_decision(self, new_diff: int, fu_q: Optional[dict], new_q: List[dict]) -> None:
        """Phase 3: log one structured routing-decision record for the next
        primary question about to be served, via the existing SessionLogger
        (`self._logger.log_turn`) -- never written into any candidate-facing
        payload. Best-effort only: never raises into `_rebuild_remaining_questions`.
        """
        if not (_EVIDENCE_READY and topic_router is not None and self._logger):
            return
        served = fu_q if fu_q else (new_q[0] if new_q else None)
        if not served:
            return
        try:
            topic = str(served.get("topic", ""))
            target_concept = self._state.get("recovery_target_concept")
            topic_ev = self._state.get("topic_concept_evidence", {}).get(topic, {})
            concept_state = topic_ev.get(target_concept, {}).get("state") if target_concept else None
            independent_count = topic_ev.get(target_concept, {}).get("observations", 0) if target_concept else 0
            session_topics = self._state.get("session_topic_keys", [])
            uncovered_topics = sum(
                1 for t in session_topics if any(
                    v.get("state") in (concept_evidence.INSUFFICIENT, concept_evidence.TENTATIVE_GAP)
                    for v in self._state.get("topic_concept_evidence", {}).get(t, {}).values()
                )
            )
            record = topic_router.log_routing_decision(
                candidate_id=str(self._state.get("candidate_id", "")),
                session_id=str(self._state.get("id", "")),
                primary_question_number=int(self._state.get("main_questions_count", 0)) + 1,
                topic=topic,
                target_concept=target_concept,
                concept_state=concept_state,
                independent_evidence_count=independent_count,
                ppo_recommendation=self._state.get("proposed_difficulty_action"),
                applied_difficulty_action=self._state.get("applied_difficulty_action"),
                served_question_id=str(served.get("id", "")),
                served_difficulty=served.get("difficulty"),
                is_followup=bool(fu_q is not None and served is fu_q),
                parent_question_id=served.get("parent_question_id"),
                prerequisite_assessed=bool(target_concept and served.get("difficulty") is not None and new_diff is not None and served.get("difficulty") < new_diff),
                routing_overridden_ppo=False,
                override_reason=None,
                coverage_result="served" if target_concept is None or served.get("difficulty") is not None else "no_suitable_question",
                remaining_primary_slots=max(0, self._primary_budget() - int(self._state.get("main_questions_count", 0))),
                topic_coverage_status=f"{len(session_topics) - uncovered_topics}/{len(session_topics)} topics fully covered" if session_topics else None,
            )
            self._logger.log_turn(record)
        except Exception:
            pass

    def _rebuild_remaining_questions(self, new_diff: int) -> None:
        """Replace unanswered questions with personalized ones at new_diff, avoiding seen questions."""
        remaining = len(self._question_queue) - self._current_q_index - 1
        if remaining <= 0 or not self._select_questions_fn:
            return

        # Check if an active injected follow-up is queued immediately next
        fu_q = None
        if self._current_q_index + 1 < len(self._question_queue):
            cand = self._question_queue[self._current_q_index + 1]
            if (
                str(cand.get("id", "")).startswith("fu_")
                or cand.get("parent_question_id")
                or cand.get("is_followup")
                or cand.get("source") == "qwen_followup"
            ):
                fu_q = cand

        try:
            exclude_ids = set(self._state.get("question_history", [])) | {q.get("id") for q in self._state.get("answers", [])}
            needed = (remaining - 1) if fu_q else remaining
            if needed > 0:
                # The coding quota is for the whole session; only the still-unanswered
                # tail is being rebuilt here, so pass what's still owed, not the
                # original total -- questions already placed at/before current_q_index
                # (answered or not) already count toward it and must not be re-demanded.
                coding_target = self._state.get("coding_target")
                remaining_coding_target = None
                if coding_target is not None:
                    coding_so_far = sum(
                        1 for q in self._question_queue[: self._current_q_index + 1]
                        if q.get("type") == "code"
                    )
                    remaining_coding_target = max(0, int(coding_target) - coding_so_far)
                new_q = self._select_questions_fn(
                    self._state.get("c_topics", []),
                    self._state.get("dsa_topics", []),
                    needed,
                    new_diff,
                    exclude_ids=exclude_ids,
                    candidate_state=self._state,
                    coding_target=remaining_coding_target,
                    allow_topic_backfill=bool(self._state.get("allow_topic_backfill", True)),
                )
            else:
                new_q = []

            if new_q:
                if fu_q:
                    self._question_queue[self._current_q_index + 1:] = [fu_q] + new_q
                else:
                    self._question_queue[self._current_q_index + 1:] = new_q
            elif fu_q:
                if self._current_q_index + 1 >= len(self._question_queue) or self._question_queue[self._current_q_index + 1].get("id") != fu_q.get("id"):
                    self._question_queue.insert(self._current_q_index + 1, fu_q)

            # Phase 3: structured, explainable routing-decision log (never
            # exposed to the candidate-facing response -- log only).
            self._log_routing_decision(new_diff, fu_q, new_q)
        except TypeError:
            try:
                needed = (remaining - 1) if fu_q else remaining
                if needed > 0:
                    new_q = self._select_questions_fn(
                        self._state.get("c_topics", []),
                        self._state.get("dsa_topics", []),
                        needed,
                        new_diff,
                    )
                else:
                    new_q = []
                if new_q:
                    if fu_q:
                        self._question_queue[self._current_q_index + 1:] = [fu_q] + new_q
                    else:
                        self._question_queue[self._current_q_index + 1:] = new_q
                elif fu_q:
                    if self._current_q_index + 1 >= len(self._question_queue) or self._question_queue[self._current_q_index + 1].get("id") != fu_q.get("id"):
                        self._question_queue.insert(self._current_q_index + 1, fu_q)
            except Exception:
                pass
        except Exception as e:
            if self._logger:
                try:
                    self._logger.log_turn({"error": f"Question selection failed: {str(e)}"})
                except Exception:
                    pass


    def _baseline_target_difficulty(self, avg_score: float, current: int) -> int:
        """Map baseline average to an RL starting difficulty."""
        if avg_score >= 0.8:
            return min(5, current + 1)
        if avg_score >= 0.65:
            return current
        if avg_score >= 0.5:
            return max(1, current - 1)
        return max(1, current - 2)

    def _baseline_established(self, scores: List[float]) -> bool:
        """True when baseline signal is strong enough to activate RL."""
        if len(scores) < 2:
            return False
        if len(scores) >= 3:
            return True
        avg_score = sum(scores) / 2.0
        spread = abs(scores[0] - scores[1])
        strong_signal = avg_score <= 0.45 or avg_score >= 0.65
        consistent_signal = spread <= 0.18
        return strong_signal or consistent_signal

    def _baseline_phase_difficulty(self, answered_count: int) -> int:
        """Deterministic baseline: Q1=easy(2), Q2+=mid(3)."""
        return 2 if answered_count <= 0 else 3

    async def _evaluate_verbal(self, transcript: str, question: dict) -> dict:
        """Run the authoritative evaluator; returns explicit failure state if unavailable."""
        if self._evaluator_fn:
            try:
                loop = asyncio.get_event_loop()
                fut = loop.run_in_executor(None, self._evaluator_fn, transcript, question)
                raw = await asyncio.wait_for(fut, timeout=180.0)
                if raw:
                    if self._validator:
                        try:
                            rs = float(raw.get("final_score", 0.0))
                            ev = {"mandatory_pass": bool(raw.get("mandatory_pass", True)),
                                  "mistake_penalty": float(raw.get("mistake_penalty", 0.0))}
                            v = self._validator.validate(rs, ev, is_coding=False)
                            raw["final_score"] = float(v.get("validated_score", rs))
                            raw["validation_trace"] = v.get("validation_trace", [])
                        except Exception:
                            pass
                    return raw
            except asyncio.TimeoutError:
                if self._logger:
                    try:
                        self._logger.log_turn({"error": "Verbal evaluation timed out (>180.0s)"})
                    except Exception:
                        pass
            except Exception as eval_err:
                if self._logger:
                    try:
                        self._logger.log_turn({"error": f"Verbal evaluation failed: {str(eval_err)}"})
                    except Exception:
                        pass

        await asyncio.sleep(0.0)  # yield to event loop
        return {
            "status": "evaluator_unavailable",
            "final_score": 0.0,
            "raw_evaluator_score": 0.0,
            "justification": "Authoritative verbal evaluation service is unavailable. No score fabricated.",
            "covered_concepts": [],
            "missing_concepts": [],
            "what_was_incorrect": [],
            "decision_source": "evaluator_unavailable",
            "transcript": transcript or "",
            "score_breakdown": {},
        }


    def _evaluate_code(
        self,
        code: str,
        question: dict,
        passed: bool,
        tests_passed: int,
        tests_total: int,
        stdout: str,
        stderr: str,
        attempt_number: int = 1,
        comparison: Optional[dict] = None,
        status: str = "",
        test_results: Optional[list] = None,
    ) -> dict:
        """Generate code feedback via FeedbackAgent (sync) or fallback."""
        status = str(status or "").lower()
        pass_rate = (tests_passed / tests_total) if tests_total > 0 else (1.0 if passed else 0.0)
        result: Optional[dict] = None
        if _FEEDBACK_READY and FEEDBACK_AGENT is not None:
            try:
                result = FEEDBACK_AGENT.generate_code_feedback(
                    code=code,
                    passed=passed,
                    tests_passed=tests_passed,
                    tests_total=tests_total,
                    stdout=stdout,
                    stderr=stderr,
                    question=question,
                    session_history=list(self._state.get("scores", [])),
                    turn_number=len(self._state.get("scores", [])) + 1,
                    attempt_number=attempt_number,
                    comparison=comparison,
                    execution_status=status,
                    test_results=test_results,
                )
            except Exception as feedback_err:
                if self._logger:
                    try:
                        self._logger.log_turn({"error": f"Code feedback generation failed: {str(feedback_err)}"})
                    except Exception:
                        pass

        if result is None:
            score = (tests_passed / max(tests_total, 1)) if tests_total > 0 else (0.85 if passed else 0.35)
            attempt_prefix = f"[Attempt #{attempt_number}] " if attempt_number > 1 else ""
            justification = (
                f"{attempt_prefix}All test cases passed." if passed
                else f"{attempt_prefix}Passed {tests_passed}/{tests_total} tests. Check edge cases and boundary conditions."
            )
            if stderr and not passed:
                justification += f" Compiler output: {stderr[:80]}"

            fallback_failed_cases: list = []
            for tc in (test_results or []):
                if tc.get("passed"):
                    continue
                is_hidden = bool(tc.get("is_hidden"))
                entry = {"id": tc.get("test_id") or tc.get("id") or "", "is_hidden": is_hidden,
                         "status": tc.get("status", "wrong_answer")}
                if not is_hidden:
                    entry["input"] = tc.get("input", "")
                    entry["expected"] = tc.get("expected", "")
                    entry["actual"] = tc.get("stdout", "")
                fallback_failed_cases.append(entry)

            result = {
                "final_score": round(score, 3),
                "justification": justification,
                "strong_points": ["Correct logic — all tests passed"] if passed else [],
                "vague_points": [] if passed else ["Review edge cases", "Check boundary conditions"],
                "missing_concepts": [] if passed else ["Boundary conditions", "Error handling"],
                "failed_test_cases": fallback_failed_cases,
                "decision_source": "sandbox_evaluator",
                "attempt_number": attempt_number,
                "comparison": comparison,
            }

        if self._validator:
            try:
                rs = float(result.get("final_score", 0.5))
                ev = {
                    "mandatory_pass": bool(passed),
                    "mistake_penalty": 0.0,
                    "execution_status": status,
                    "pass_rate": pass_rate,
                }
                v = self._validator.validate(rs, ev, is_coding=True)
                result["final_score"] = float(v.get("validated_score", rs))
                result["validation_trace"] = v.get("validation_trace", [])
                result["is_infrastructure_failure"] = v.get("is_infrastructure_failure", False)
            except Exception:
                pass

        result["tests_passed"] = tests_passed
        result["tests_total"] = tests_total
        result["passed"] = passed
        # Prefer the real sandbox-reported status over FeedbackAgent's own derivation
        # (which falls back to stderr substring-sniffing and cannot itself produce
        # "timeout"/"memory_limit" — see agents/validation/score_validator.py's
        # memory-limit branch, which depends on this being the real classification).
        result["status"] = status or result.get("status", "accepted" if passed else "failed")
        result["pass_rate"] = tests_passed / max(tests_total, 1)

        return result

    async def _generate_feedback(
        self,
        transcript: str,
        question: dict,
        eval_result: dict,
        audio: Optional[dict],
        is_code: bool,
        turn_num: int,
        attempt_number: int = 1,
        comparison: Optional[dict] = None,
    ) -> dict:
        """Enrich eval_result with FeedbackAgent (async) or return as-is."""
        if eval_result.get("stt_status") == "stt_unavailable":
            return {
                "final_score": 0.0,
                "grade": "Ungraded",
                "score_breakdown": {"s1": 0.0, "s2": 0.0, "r": 0.0},
                "what_candidate_said": transcript or "",
                "what_was_correct": [],
                "what_was_incorrect": [],
                "what_was_incomplete": list(question.get("expected_concepts", [])),
                "missing_concepts": list(question.get("expected_concepts", [])),
                "actionable_improvements": ["Ensure microphone is connected and audio is clear before re-attempting."],
                "strong_points": [],
                "communication_tips": ["No audio was received or audio transcription failed."],
                "covered_concepts": [],
                "justification": "No authoritative server transcript available for evaluation.",
                "narrative_feedback": "No authoritative server transcript available for evaluation.",
                "transcript": transcript or "",
                "decision_source": "stt_failure_handler",
                "stt_status": "stt_unavailable",
                "llm_status": "llm_skipped",
                "vague_points": [],
                "attempt_number": attempt_number,
                "comparison": comparison,
            }

        if _FEEDBACK_READY and FEEDBACK_AGENT is not None and not is_code:
            try:
                scores_so_far = list(self._state.get("scores", []))
                rich = await FEEDBACK_AGENT.generate(
                    transcript=transcript,
                    question=question,
                    eval_result=eval_result,
                    audio_result=audio,
                    session_history=scores_so_far,
                    turn_number=turn_num,
                    attempt_number=attempt_number,
                    comparison=comparison,
                )
                return rich
            except Exception:
                pass

        eval_result["attempt_number"] = attempt_number
        if comparison:
            eval_result["comparison"] = comparison
        return eval_result


    async def _get_hint(self, question: dict, mode: str = "hint", context: str = "") -> dict:
        """Generate hint via Qwen microservice or return explicit unavailable state."""
        if not question:
            return {"status": "error", "text": "No active question for hint", "error": "No active question"}

        topic = question.get("topic", "")
        q_text = question.get("text", "")[:200]

        try:
            import httpx
            payload = {
                "question_text": q_text,
                "topic": topic,
                "transcript": context[:400] if context else "",
                "difficulty": int(self._state.get("current_difficulty", 3)),
                "strong_points": [],
                "missing_concepts": [],
            }
            async with httpx.AsyncClient(timeout=6.0) as client:
                for ep in ("/api/qwen/hint", "/hint"):
                    resp = await client.post(f"{QWEN_URL}{ep}", json=payload)
                    if resp.status_code == 200:
                        data = resp.json()
                        text = data.get("hint") or data.get("text") or ""
                        if len(text) > 15:
                            return {"status": "ok", "text": text, "source": "qwen_hint"}
        except Exception as exc:
            if self._logger:
                try:
                    self._logger.log_turn({"error": f"Hint generation failed: {str(exc)}"})
                except Exception:
                    pass

        return {
            "status": "llm_unavailable",
            "text": "Personalized hint is currently unavailable (LLM service unreachable).",
            "error": "Qwen service unreachable",
            "source": "llm_unavailable",
        }


    def _apply_guardrails(
        self,
        action_idx: int,
        perf: float,
        avg_perf: float,
        conf: float,
        hes: float,
        diff_norm: float,
    ) -> int:
        """
        Apply post-PPO guardrails G4→G1→G2→G3→G5→G6.
        Returns (possibly overridden) action index and updates self._last_guardrail_name.
        Priority order: G4 is highest.
        """
        consec = int(self._state.get("consecutive_followups", 0))

        # G4 — critically struggling candidate
        if perf < 0.30 and hes > 0.60:
            self._last_guardrail_name = "guardrail_G4"
            return _ACTION_NAME_TO_IDX["Easier"]

        # G1 — low performance at mid difficulty
        if perf < 0.30 and 0.4 <= diff_norm <= 0.7:
            self._last_guardrail_name = "guardrail_G1"
            return _ACTION_NAME_TO_IDX["Easier"]

        # G2 — low confidence + high hesitation
        if conf < 0.30 and hes > 0.70 and perf < 0.80:
            self._last_guardrail_name = "guardrail_G2"
            return _ACTION_NAME_TO_IDX["Easier"] if hes > 0.85 else _ACTION_NAME_TO_IDX["Same"]

        # G3/G5 collapsed into conservative same/easier behavior in the frozen design.
        if 0.40 < perf < 0.65 and avg_perf < 0.60 and consec < 2:
            self._last_guardrail_name = "guardrail_G3"
            return _ACTION_NAME_TO_IDX["Same"]

        # G6 — strong candidate, push harder
        gap = perf - avg_perf
        nervous_expert = conf < 0.40 and hes > 0.60
        if perf >= 0.90 and gap > 0.25 and not nervous_expert:
            self._last_guardrail_name = "guardrail_G6"
            return _ACTION_NAME_TO_IDX["Harder"]

        self._last_guardrail_name = None
        return action_idx


    async def _adapt_difficulty(self, score: float) -> Tuple[int, str, str]:
        """
        Full baseline + RL + guardrails pipeline.
        score MUST already be appended to self._state["scores"] by caller.
        """
        mode = self._state["interview_mode"]
        baseline_min = self._state["baseline_min_questions"]
        baseline_max = self._state["baseline_max_questions"]
        answered_main = int(self._state.get("main_questions_count", 0)) or len(self._state["scores"])
        current_diff = int(self._state["current_difficulty"])
        # QuestionTypePolicy input: the authoritative, already-validated score for
        # this turn (never a tentative/intermediate one -- `score` is only ever
        # passed in here post-ScoreValidator by the caller).
        self._state["last_validated_score"] = float(score)

        # ── BASELINE PHASE ────────────────────────────────────────────────
        if (mode == "demo_rl" or baseline_min > 0) and not self._state["baseline_complete"]:
            self._state["last_decision_source"] = "baseline_warmup"
            self._state["rl_status"] = "baseline_warmup"
            self._state["raw_rl_action"] = None
            self._state["proposed_difficulty_action"] = "Baseline"
            self._state["applied_difficulty_action"] = "Baseline"
            self._state["guardrail_applied"] = None
            target = self._baseline_phase_difficulty(answered_main - 1)  # answered_main includes current main Q
            if target != current_diff:
                self._state["current_difficulty"] = target
                self._state["difficulty_history"].append(target)
                self._rebuild_remaining_questions(target)
                current_diff = target

            main_scores = [
                a["score"] for a in self._state["answers"]
                if not (a.get("feedback", {}).get("is_followup") or a.get("question_id", "").startswith("fu_"))
            ]
            baseline_scores = main_scores[:min(len(main_scores), baseline_max)] if main_scores else self._state["scores"][:baseline_max]

            self._state["next_question_type"] = self._next_type_from_action(
                "Baseline", score, str(self._state.get("last_question_type", "verbal"))
            )

            if answered_main < baseline_min:
                return (
                    current_diff,
                    f"Baseline phase ({answered_main}/{baseline_min} main questions) easy→mid — RL disabled",
                    "Baseline",
                )
            elif answered_main < baseline_max and not self._baseline_established(baseline_scores):
                return (
                    current_diff,
                    f"Baseline not yet stable after {answered_main} main answers (mid) — asking 1 more baseline question",
                    "Baseline",
                )
            else:
                baseline_avg = sum(baseline_scores) / max(len(baseline_scores), 1)
                new_diff = self._baseline_target_difficulty(baseline_avg, current_diff)
                self._state["baseline_complete"] = True
                self._state["rl_enabled"] = True
                if new_diff != current_diff:
                    self._state["current_difficulty"] = new_diff
                    self._state["difficulty_history"].append(new_diff)
                    self._rebuild_remaining_questions(new_diff)
                # QuestionTypePolicy must see availability from the FINAL eligible
                # queue, so this runs only after any difficulty-triggered rebuild above.
                self._state["next_question_type"] = self._next_type_from_action(
                    "Baseline", baseline_avg, str(self._state.get("last_question_type", "verbal"))
                )
                return (
                    self._state["current_difficulty"],
                    f"Baseline established in {len(baseline_scores)} main question(s) "
                    f"(avg={baseline_avg:.2f}) — RL enabled",
                    "Baseline->RL",
                )


        # ── RL / ADAPTATION PHASE ─────────────────────────────────────────
        total_q = max(len(getattr(self, "_questions", [])), 1)
        self._state["progress"] = float(min(max(answered_main / float(total_q), 0.0), 1.0))

        if self._strategy is not None:
            if not getattr(self._strategy, "ready", False):
                try:
                    self._strategy._try_load()
                except Exception:
                    pass

        if self._strategy is not None and getattr(self._strategy, "ready", False) and getattr(self._strategy, "is_compatible", True):
            new_diff, reason, action_name = self._strategy.suggest(
                score, current_diff, self._state
            )
            raw_source = "ppo"
            self._state["rl_status"] = "available"
            self._state["raw_rl_action"] = action_name
        else:
            # Explicit Non-RL Recovery Path (operational continuity only, not RL intelligence)
            if score > 0.8 and current_diff < 5:
                action_name, reason = "Harder", "Non-RL Recovery: Strong answer — increasing difficulty"
            elif score < 0.4 and current_diff > 1:
                action_name, reason = "Easier", "Non-RL Recovery: Needs support — decreasing difficulty"
            else:
                action_name, reason = "Same", "Non-RL Recovery: Maintaining difficulty"
            new_diff = (
                max(1, current_diff - 1) if action_name == "Easier" else
                min(5, current_diff + 1) if action_name == "Harder" else
                current_diff
            )
            raw_source = "non_rl_heuristic_recovery"
            self._state["rl_status"] = "rl_unavailable"
            self._state["raw_rl_action"] = None

        # Apply guardrails
        conf = float(self._state.get("last_confidence_score", 0.5))
        hes = max(0.0, 1.0 - conf)
        rl_hist = self._state.get("rl_perf_history", [])
        avg_perf = sum(rl_hist) / max(len(rl_hist), 1)
        diff_norm = current_diff / 5.0
        action_idx = _ACTION_NAME_TO_IDX.get(action_name, 1)
        self._last_guardrail_name = None
        action_idx = self._apply_guardrails(action_idx, score, avg_perf, conf, hes, diff_norm)
        final_action_name = _ACTION_IDX_TO_NAME.get(action_idx, "Same")
        # QuestionTypePolicy observability: the raw proposal (PPO or heuristic
        # recovery) vs. the action actually applied after guardrails. Only
        # `applied_difficulty_action` is ever consulted for question-type decisions.
        self._state["proposed_difficulty_action"] = action_name
        self._state["applied_difficulty_action"] = final_action_name

        if self._last_guardrail_name:
            decision_source = self._last_guardrail_name.lower()
            self._state["guardrail_applied"] = self._last_guardrail_name
        else:
            decision_source = raw_source
            self._state["guardrail_applied"] = None

        self._state["last_decision_source"] = decision_source

        # Recompute difficulty from (possibly overridden) action
        new_diff = (
            max(1, current_diff - 1) if final_action_name == "Easier" else
            min(5, current_diff + 1) if final_action_name == "Harder" else
            current_diff
        )

        # Apply difficulty change
        if new_diff != current_diff:
            self._state["current_difficulty"] = new_diff
            self._state["difficulty_history"].append(new_diff)
            self._rebuild_remaining_questions(new_diff)

        # Update next question type -- after any rebuild above, so QuestionTypePolicy
        # sees availability from the FINAL eligible queue, not the pre-rebuild one.
        self._state["next_question_type"] = self._next_type_from_action(
            final_action_name, score, str(self._state.get("last_question_type", "verbal"))
        )

        self._state["rl_last_action"] = final_action_name if raw_source == "ppo" else None
        return new_diff, reason, final_action_name



    async def _decide_and_inject_followup(
        self,
        question: dict,
        transcript: str,
        eval_result: dict,
    ) -> bool:
        """
        Follow-Up Agent Policy:
        Decides whether to trigger a targeted follow-up question based on Evaluator evidence.
        - Hard cap: If consecutive_followups >= 2, stop follow-ups and proceed to next main question.
        - Strong answer: Score >= 0.85 with no missing concepts and no misconceptions -> Skip follow-up.
        - Partial answer, misconception, or gap -> Trigger targeted Qwen follow-up probe.
        """
        consec = int(self._state.get("consecutive_followups", 0))
        if consec >= 2:
            return False

        score = float(eval_result.get("final_score", 0.5))
        missing = list(eval_result.get("missing_concepts", []))
        incorrect = list(eval_result.get("incorrect_claims", []))
        weakest_gap = eval_result.get("weakest_gap")

        # Strong answer check: no gaps, no misconceptions
        if score >= 0.85 and not missing and not incorrect and (not weakest_gap or "None" in str(weakest_gap)):
            return False

        # Incomplete / misconception / low performance / gap check
        has_gap = bool(weakest_gap and "None" not in str(weakest_gap) and str(weakest_gap).strip() != "")
        if missing or incorrect or score < 0.80 or has_gap:
            return await self._inject_followup_question(question, context_text=transcript, eval_result=eval_result)

        return False

    async def _inject_followup_question(
        self,
        question: dict,
        context_text: str = "",
        eval_result: Optional[dict] = None,
    ) -> bool:
        """Generate a structured Qwen follow-up and insert it after the current question."""
        eval_result = eval_result or {}
        q_text = str(question.get("text", "") or question.get("question_text", ""))
        topic = str(question.get("topic", "general"))

        prev_questions = [str(q.get("text", "")) for q in self._question_queue[:self._current_q_index + 1]]
        prev_followups = [str(q.get("text", "")) for q in self._question_queue if q.get("source") == "qwen_followup"]

        payload = {
            "original_question": q_text,
            "topic": topic,
            "candidate_answer": context_text[:600],
            "structured_evaluation": eval_result,
            "correct_concepts": list(eval_result.get("correct_claims", [])),
            "incorrect_concepts": list(eval_result.get("incorrect_claims", [])),
            "missing_concepts": list(eval_result.get("missing_concepts", [])),
            "misconceptions": list(eval_result.get("incorrect_claims", [])),
            "weakest_gap": str(eval_result.get("weakest_gap", "")),
            "current_difficulty": int(self._state.get("current_difficulty", 3)),
            "candidate_state": {
                "scores": self._state.get("scores", []),
                "turns_completed": len(self._state.get("scores", [])),
            },
            "previous_questions": prev_questions,
            "previous_followups": prev_followups,
        }

        fu_data = None
        try:
            import httpx
            for attempt in range(2):
                try:
                    async with httpx.AsyncClient(timeout=6.0) as client:
                        for ep in ("/api/qwen/followup", "/followup"):
                            resp = await client.post(f"{QWEN_URL}{ep}", json=payload)
                            if resp.status_code == 200:
                                data = resp.json()
                                if isinstance(data, dict) and "followup" in data and len(data["followup"].strip()) > 15:
                                    fu_data = data
                                    break
                    if fu_data:
                        break
                except Exception:
                    await asyncio.sleep(0.1)
        except Exception:
            pass

        # Fallback to local structured synthesizer if microservice is offline
        if not fu_data:
            try:
                from services.qwen.app import _synthesize_structured_followup, FollowupRequest
                req = FollowupRequest(**payload)
                res = _synthesize_structured_followup(req)
                fu_data = res.model_dump() if hasattr(res, "model_dump") else res.dict()
            except Exception:
                return False

        fu_text = fu_data.get("followup", "").strip()
        if not fu_text:
            return False

        dec_source = fu_data.get("decision_source", "qwen_followup")
        llm_stat = fu_data.get("llm_status", "available" if ("qwen" in str(dec_source).lower() and "non_llm" not in str(dec_source).lower()) else "llm_unavailable")

        fu_q = {
            "id": f"fu_{uuid.uuid4().hex[:8]}",
            "text": fu_text,
            "topic": topic,
            "difficulty": int(self._state.get("current_difficulty", 3)),
            "type": "verbal",
            "source": "qwen_followup",
            "decision_source": dec_source,
            "llm_status": llm_stat,
            "reason": fu_data.get("reason", "Targeted probe on candidate performance gap"),
            "target_concepts": fu_data.get("target_concepts", []),
            "parent_question_id": question.get("id", ""),
            # Display/feedback context only (never read by scoring): lets the
            # follow-up's feedback explain what it probed and why.
            "parent_question_text": q_text,
            "parent_answer": context_text[:600],
            "rubric": question.get("rubric"),
            "expected_concepts": fu_data.get("target_concepts") or question.get("expected_concepts", []),
            "mandatory_concepts": question.get("mandatory_concepts", []),
            "common_mistakes": question.get("common_mistakes", []),
            "reference_answer": question.get("reference_answer", ""),
        }
        # The queue holds primary questions + follow-ups; no primary question is ever evicted to make room.
        self._question_queue.insert(self._current_q_index + 1, fu_q)
        return True



    def _log_turn(self, turn_data: dict) -> None:
        """Log turn to SessionLogger if available."""
        if self._logger:
            try:
                self._logger.log_turn(turn_data)
            except Exception:
                pass

    def _update_session_state(
        self,
        question: dict,
        score: float,
        feedback: dict,
        transcript: Optional[str] = None,
        code: Optional[str] = None,
        hint_given: bool = False,
        raw_score: Optional[float] = None,
        timing_mod: Optional[dict] = None,
    ) -> None:
        """Update mutable candidate and session state after an answer."""
        self._state["scores"].append(score)
        r_score = float(raw_score if raw_score is not None else score)
        self._state.setdefault("raw_scores", []).append(r_score)

        t_score = float((timing_mod or {}).get("timing_score", 1.0))
        t_mod = float((timing_mod or {}).get("timing_modifier", 0.0))
        self._state.setdefault("timing_scores", []).append(t_score)
        self._state.setdefault("timing_modifiers", []).append(t_mod)

        qid = question.get("id", "")
        hint_given = hint_given or (qid in self._state.get("hinted_question_ids", set()))
        topic = question.get("topic", "general")
        qtype = "code" if question.get("type") == "code" else "verbal"
        # An infrastructure failure (sandbox daemon outage, etc.) is never a candidate-
        # caused outcome -- QuestionTypePolicy's streak/previous-type bookkeeping must
        # not be touched by it, matching infrastructure_errors' own isolation below.
        is_infra_failure = bool(feedback.get("is_infrastructure_failure")) or feedback.get("status") == "sandbox_error"
        if not is_infra_failure:
            # Read by QuestionTypePolicy's alternating fallback (previous_type) -- this
            # was previously never written, so that fallback always saw "" (a dead-state bug).
            self._state["last_question_type"] = qtype
        is_followup = bool(
            str(qid).startswith("fu_")
            or question.get("parent_question_id")
            or question.get("source") in {"qwen_followup", "non_llm_structured_recovery", "qwen_1.5b_llm"}
            or question.get("is_followup")
        )

        # 1. History tracking
        self._state.setdefault("question_history", []).append(qid)
        self._state["answers"].append({
            "question_id": qid,
            "topic": topic,
            "type": qtype,
            "transcript": transcript or "",
            "code_submitted": code or "",
            "raw_score": r_score,
            "validated_score": r_score,
            "attempt_number": feedback.get("attempt_number", 1),
            "score": score,
            "timing_score": t_score,
            "timing_modifier": t_mod,
            "feedback": feedback,
            "hint_given": hint_given,
            # Was this answer served under the fixed baseline calibration schedule
            # (_baseline_phase_difficulty), rather than genuine adaptive/RL-or-
            # guardrail control? Read BEFORE this turn's own _adapt_difficulty call
            # (which may flip baseline_complete to True as a RESULT of this answer),
            # so it correctly reflects what served THIS question, not the next one.
            # Used to keep milestone progression claims scoped to post-baseline
            # answers only -- see _compute_milestones.
            "baseline_phase": not bool(self._state.get("baseline_complete", False)),
        })

        if is_followup:
            self._state["followups_count"] = int(self._state.get("followups_count", 0)) + 1
            new_consecutive = int(self._state.get("consecutive_followups", 0)) + 1
            self._state["consecutive_followups"] = new_consecutive
            self._state.setdefault("followup_history", []).append({
                "question_id": qid,
                "text": question.get("text", ""),
                "raw_score": r_score,
                "score": score,
                "target_concepts": question.get("target_concepts", []),
            })
            # Comprehensive-feedback trigger: armed ONLY when this finalized answer is
            # genuinely the second follow-up in its chain (not a skip -- _count_skipped_turn
            # never reaches this branch -- and not an infra failure, already excluded above).
            # Consumed and cleared by handle_next_question once this turn is truly committed
            # (not rolled back by a later retry); see _rollback_tentative_attempt.
            if new_consecutive >= 2 and not is_infra_failure:
                root_id = self._find_root_question_id(qid)
                if root_id:
                    self._state["pending_comprehensive_feedback_root"] = root_id
        else:
            self._state["main_questions_count"] = int(self._state.get("main_questions_count", 0)) + 1
            self._state["consecutive_followups"] = 0

        # 2. Topic performance tracking
        tc = self._state.setdefault("topic_counts", {})
        tc[topic] = int(tc.get(topic, 0)) + 1
        self._state["last_topic"] = topic

        tp = self._state.setdefault("topic_performance", {})
        if topic not in tp:
            tp[topic] = {"scores": [], "avg_score": 0.0, "attempts": 0}
        tp[topic]["scores"].append(score)
        tp[topic]["attempts"] += 1
        tp[topic]["avg_score"] = round(sum(tp[topic]["scores"]) / len(tp[topic]["scores"]), 3)

        # 3. Strengths & Weaknesses
        strengths = self._state.setdefault("strengths", [])
        weaknesses = self._state.setdefault("weaknesses", [])
        if score >= 0.75 and topic not in strengths:
            strengths.append(topic)
        elif score < 0.50 and topic not in weaknesses:
            weaknesses.append(topic)

        # 4. Concepts mastered, missed & misconceptions
        covered = feedback.get("covered_concepts", []) or feedback.get("what_was_correct", [])
        missing = feedback.get("missing_concepts", []) or feedback.get("what_was_incomplete", [])
        incorrect = feedback.get("what_was_incorrect", []) or feedback.get("incorrect_claims", [])

        mastered_set = self._state.setdefault("concepts_mastered", [])
        for c in covered:
            if c and c not in mastered_set:
                mastered_set.append(c)

        missed_set = self._state.setdefault("concepts_missed", [])
        for m in missing:
            if m and m not in missed_set:
                missed_set.append(m)

        miscon_set = self._state.setdefault("misconceptions", [])
        for inc in incorrect:
            if inc and inc not in miscon_set:
                miscon_set.append(inc)

        # 5. Recent performance & Technical performance
        self._state["recent_performance"] = list(self._state["scores"][-3:])
        raw_list = self._state.get("raw_scores", self._state["scores"])
        self._state["technical_performance"] = round(sum(raw_list) / max(len(raw_list), 1), 3)


        # 6. Response timing
        self._state.setdefault("response_timing", []).append({
            "question_id": qid,
            "time_taken_sec": feedback.get("time_taken_sec", 0.0),
            "allowed_time_sec": feedback.get("allowed_time_sec", 60.0),
            "time_ratio": feedback.get("time_ratio", 1.0),
            "time_norm": self._state.get("last_time_norm", 0.0),
            "is_overrun": self._state.get("last_time_overrun", False),
            "timing_score": t_score,
            "timing_modifier": t_mod,
            "raw_evaluator_score": r_score,
            "final_score": score,
        })

        # 7. Coding performance
        if qtype == "code" or code:
            if feedback.get("status") == "sandbox_error":
                self._state.setdefault("infrastructure_errors", []).append({
                    "question_id": qid,
                    "type": "sandbox_error",
                    "error": feedback.get("error", "Sandbox execution failed"),
                })
            else:
                self._state["coding_attempted"] = int(self._state.get("coding_attempted", 0)) + 1
                self._state.setdefault("coding_accepted", 0)
                is_acc = feedback.get("status") == "accepted" or feedback.get("passed") is True or score >= 0.70
                if is_acc:
                    self._state["coding_accepted"] = int(self._state["coding_accepted"]) + 1
                else:
                    self._state.setdefault("coding_failures", []).append({
                        "question_id": qid,
                        "status": feedback.get("status", "failed"),
                        "failed_test_ids": feedback.get("failed_test_ids", []),
                    })

                self._state.setdefault("coding_history", []).append({
                    "question_id": qid,
                    "topic": topic,
                    "status": feedback.get("status", "accepted" if is_acc else "failed"),
                    "tests_passed": feedback.get("tests_passed", 0),
                    "tests_total": feedback.get("tests_total", 0),
                    "pass_rate": feedback.get("pass_rate", 1.0 if is_acc else 0.0),
                    "execution_time_ms": feedback.get("execution_time_ms", 0.0),
                })

            tot_att = self._state.get("coding_attempted", 0)
            tot_acc = self._state.get("coding_accepted", 0)
            self._state["coding_pass_rate"] = round(tot_acc / max(tot_att, 1), 3) if tot_att > 0 else 0.0

            topics_list = self._state.setdefault("coding_topics", [])
            if topic and topic not in topics_list:
                topics_list.append(topic)

            cp = self._state.setdefault("coding_performance", {"attempted": 0, "passed": 0, "pass_rate": 0.0})
            cp["attempted"] = tot_att
            cp["passed"] = tot_acc
            cp["pass_rate"] = self._state["coding_pass_rate"]
            if not is_infra_failure:
                self._state["code_streak"] = int(self._state.get("code_streak", 0)) + 1
                self._state["verbal_streak"] = 0
        elif not is_infra_failure:
            self._state["verbal_streak"] = int(self._state.get("verbal_streak", 0)) + 1
            self._state["code_streak"] = 0


        # 8. Communication indicators
        audio = self._state.get("last_audio_analysis")
        if isinstance(audio, dict) and not audio.get("error"):
            trans_meta = audio.get("transcription", {})
            self._state["communication_indicators"] = {
                "confidence_score": float(audio.get("confidence_score", 0.5)),
                "speaking_rate": float(trans_meta.get("true_speaking_rate", 0.0)),
                "pause_count": int(trans_meta.get("pause_count", 0)),
                "total_pause_time": float(trans_meta.get("total_pause_time", 0.0)),
            }

        self._state["question_index"] = self._current_q_index

    def _find_root_question_id(self, qid: str) -> Optional[str]:
        """Walk `parent_question_id` pointers up from `qid` to the root
        (non-follow-up) question's id. A follow-up's parent is the question it
        directly continues (follow-up 2's parent is follow-up 1, not the
        original -- see `_inject_followup_question`), so this walks the full
        chain rather than reading one hop."""
        questions_map: Dict[str, dict] = {q["id"]: q for q in self._question_queue}
        for q in self._state.get("questions", []):
            questions_map.setdefault(q["id"], q)
        current = qid
        seen: set = set()
        while current and current not in seen:
            seen.add(current)
            q = questions_map.get(current)
            if not q:
                return current if current != qid else None
            parent = q.get("parent_question_id")
            if not parent:
                return current
            current = parent
        return None

    def _get_answer_chain(self, root_id: str) -> Tuple[List[dict], Dict[str, dict]]:
        """The ordered [original, follow-up-1, follow-up-2, ...] finalized
        answers for one root question, plus the qid->question lookup used to
        resolve each answer's question text/type. Same chain-grouping logic as
        `_compute_credits` (module-level function in this file), applied to a
        single root instead of every root at once."""
        questions_map: Dict[str, dict] = {q["id"]: q for q in self._state.get("questions", [])}
        for q in self._question_queue:
            questions_map.setdefault(q["id"], q)
        root_of: Dict[str, str] = {}
        chain: List[dict] = []
        for ans in self._state.get("answers", []):
            qid = ans.get("question_id", "")
            q = questions_map.get(qid, {})
            parent = q.get("parent_question_id")
            root = root_of.get(parent, parent) if parent else qid
            root_of[qid] = root
            if root == root_id:
                chain.append(ans)
        return chain, questions_map

    def _answer_to_stage_dict(self, ans: Optional[dict], questions_map: Dict[str, dict]) -> dict:
        """One QAStage payload (see services/qwen/app.py) from a finalized
        answer dict, or `{"available": False}` if the stage never happened."""
        if ans is None:
            return {"available": False}
        q = questions_map.get(ans.get("question_id", ""), {})
        fb = ans.get("feedback") or {}
        stage: Dict[str, Any] = {
            "available": True,
            "question_text": q.get("text", ""),
            "answer_text": ans.get("transcript") or ans.get("code_submitted") or "",
            "final_score": ans.get("score"),
            "grade": fb.get("grade"),
            "covered_concepts": fb.get("covered_concepts") or fb.get("what_was_correct") or [],
            "missing_concepts": fb.get("missing_concepts") or fb.get("what_was_incomplete") or [],
            "incorrect_claims": fb.get("incorrect_claims") or fb.get("what_was_incorrect") or [],
        }
        if q.get("type") == "code":
            stage["tests_passed"] = fb.get("tests_passed")
            stage["tests_total"] = fb.get("tests_total")
            stage["execution_status"] = fb.get("status")
        return stage

    def _build_comprehensive_feedback_request(self, root_id: str) -> Optional[dict]:
        """Assemble the `ComprehensiveFeedbackRequest` payload for the
        3-stage (original, follow-up 1, follow-up 2) chain rooted at
        `root_id`. Returns None if the chain isn't actually complete (defensive
        -- the caller only invokes this once `consecutive_followups` has
        reached 2, so this should always succeed in practice)."""
        chain, questions_map = self._get_answer_chain(root_id)
        if len(chain) < 3:
            return None
        root_q = questions_map.get(root_id, {})
        credits = _compute_credits(self._state.get("answers", []), questions_map)
        credit_entry = credits["per_question"].get(root_id, {})
        return {
            "question_type": "code" if root_q.get("type") == "code" else "verbal",
            "topic": root_q.get("topic", "general"),
            "difficulty": int(root_q.get("difficulty", 3) or 3),
            "original": self._answer_to_stage_dict(chain[0], questions_map),
            "followup_1": self._answer_to_stage_dict(chain[1], questions_map),
            "followup_2": self._answer_to_stage_dict(chain[2], questions_map),
            "credits_earned": float(credit_entry.get("credit", 0.0)),
            # Only a real, already-present reference field is ever sent -- never
            # fabricated here. No verified reference_code field exists in the
            # current question bank, so it is left empty/untested by design.
            "reference_answer": root_q.get("reference_answer", "") or "",
            "reference_code": root_q.get("reference_code", "") or "",
            "reference_code_is_tested": False,
        }

    async def _generate_comprehensive_feedback_background(self, root_id: str) -> None:
        """Fire-and-forget: generate and persist the comprehensive feedback
        report for `root_id`, once follow-up 2 has been finalized.

        Non-blocking by design (scheduled via `asyncio.create_task` from
        `handle_next_question`) so it never delays serving the candidate's
        next question. Idempotent via `claim_comprehensive_feedback_slot`'s
        DB-level unique constraint: a duplicate trigger (reconnect, replay)
        simply finds the slot already claimed and returns without calling the
        LLM again or overwriting an existing report.
        """
        from services.storage.database import claim_comprehensive_feedback_slot, save_comprehensive_feedback

        session_id = self._state.get("id", "")
        candidate_id = self._state.get("candidate_id", "")
        try:
            claimed = claim_comprehensive_feedback_slot(candidate_id, session_id, root_id)
        except Exception:
            claimed = None
        if not claimed:
            return  # Already generated or in progress for this (session, root) pair.

        payload = self._build_comprehensive_feedback_request(root_id)
        if payload is None:
            try:
                save_comprehensive_feedback(session_id, root_id, "failed", error_message="incomplete_answer_chain")
            except Exception:
                pass
            self._mark_comprehensive_feedback_result(root_id, "failed", None)
            return

        result = None
        try:
            import httpx
            async with httpx.AsyncClient(timeout=COMPREHENSIVE_FEEDBACK_TIMEOUT_SEC) as client:
                for ep in ("/api/qwen/comprehensive-feedback", "/comprehensive-feedback"):
                    try:
                        resp = await client.post(f"{QWEN_URL}{ep}", json=payload)
                        if resp.status_code == 200:
                            result = resp.json()
                            break
                    except Exception:
                        continue
        except Exception:
            result = None

        if not result:
            # Microservice unreachable -- use the same deterministic, evidence-only
            # fallback the microservice itself would use, never a blank/error report.
            try:
                from services.qwen.app import (
                    ComprehensiveFeedbackRequest, _synthesize_structured_comprehensive_feedback,
                )
                req_model = ComprehensiveFeedbackRequest(**payload)
                result = _synthesize_structured_comprehensive_feedback(req_model).model_dump()
            except Exception as exc:
                try:
                    save_comprehensive_feedback(session_id, root_id, "failed", error_message=str(exc)[:300])
                except Exception:
                    pass
                self._mark_comprehensive_feedback_result(root_id, "failed", None)
                return

        try:
            save_comprehensive_feedback(session_id, root_id, "completed", report=result)
        except Exception:
            pass
        self._mark_comprehensive_feedback_result(root_id, "completed", result)

    def _mark_comprehensive_feedback_result(self, root_id: str, status: str, report: Optional[dict]) -> None:
        """Record a terminal (completed/failed) outcome in memory for
        `_check_and_deliver_comprehensive_feedback` to pick up and push once."""
        self._state.setdefault("comprehensive_feedback", {})[root_id] = {"status": status, "report": report}
        self._state.setdefault("comprehensive_feedback_undelivered", set()).add(root_id)

    def _check_and_deliver_comprehensive_feedback(self) -> Optional[dict]:
        """Called by the API layer after each turn to see whether a
        background-generated comprehensive-feedback report just reached a
        terminal state (completed or failed).

        Returns `{"question_id": ..., "status": "completed"|"failed",
        "report": {...}|None}` once per root question, then marks it
        delivered so the same outcome is never pushed twice over the live
        WebSocket (a reconnect still retrieves it via the persisted DB row
        through the REST endpoint, not through this method)."""
        undelivered = self._state.get("comprehensive_feedback_undelivered")
        if not undelivered:
            return None
        root_id = undelivered.pop()
        entry = self._state.get("comprehensive_feedback", {}).get(root_id)
        if entry is None:
            return None
        return {"question_id": root_id, "status": entry["status"], "report": entry["report"]}

    def _check_and_persist_new_milestones(self) -> List[dict]:
        """Recompute derived milestones (`_compute_milestones`) over this session's
        finalized answers-so-far and persist any that are newly true.

        The DB write (via `create_milestone_event`) happens here, synchronously,
        before this method returns -- so by the time the caller sends anything to
        the client, the event is already durable. `milestones_achieved` is this
        process's in-memory cache to avoid recomputing/re-querying every single
        turn; the DB's UNIQUE(session_id, milestone_key) constraint is the actual
        idempotency guarantee (it holds even if this in-memory set is ever wrong or
        lost, e.g. across a backend restart -- a later duplicate create is still a
        no-op, it just wouldn't be re-reported to a client in that process).

        Returns:
            List[dict]: Newly-created event rows this call actually persisted
                (empty if nothing newly qualified, or if there's no candidate_id to
                persist against).
        """
        cid = str(self._state.get("candidate_id", ""))
        sid = str(self._state.get("id", ""))
        if not cid:
            return []

        questions_map = {q["id"]: q for q in self._state.get("questions", [])}
        for q in self._question_queue:
            questions_map.setdefault(q["id"], q)

        q_like = [
            {"score": float(ans.get("score", 0.0)), "difficulty": questions_map.get(ans.get("question_id", ""), {}).get("difficulty")}
            for ans in self._state.get("answers", [])
            if not ans.get("baseline_phase", False)
        ]
        milestones = _compute_milestones(q_like)
        achieved: set = self._state.setdefault("milestones_achieved", set())

        new_events = []
        for key, value in milestones.items():
            if value is not True or key in achieved:
                continue
            try:
                from services.storage.database import create_milestone_event
                event = create_milestone_event(cid, sid, key)
            except Exception:
                continue
            achieved.add(key)
            if event.get("is_new"):
                new_events.append(event)
        return new_events

    async def _finalize_session(self) -> dict:
        """Finalize session and return the full report. Idempotent via _cached_report."""
        if self._cached_report is not None:
            return self._cached_report

        # If current question had multiple attempts, ensure best attempt is committed
        if self._current_q_index < len(self._question_queue):
            curr_q = self._question_queue[self._current_q_index]
            qid = curr_q.get("id")
            attempts = self._active_question_attempts.get(qid, [])
            best = self._select_best_attempt(attempts) if attempts else None
            if len(attempts) > 1 and best:
                self._rollback_tentative_attempt()
                self._update_session_state(
                    curr_q, best["score"], best["feedback"],
                    transcript=best.get("transcript"), code=best.get("code"),
                    raw_score=best.get("raw_score"), timing_mod=best.get("timing_mod"),
                )
            if qid and qid not in self._rl_adapted_turns:
                best_score = best["score"] if best else (self._state["scores"][-1] if self._state["scores"] else 0.5)
                await self._adapt_difficulty(best_score)
                self._rl_adapted_turns.add(qid)
            if qid:
                self._in_retry_turn[qid] = False

        # The last question's best attempt (if any) is now committed above -- check
        # once more for any milestone that only became true on this final answer,
        # same finalization point used by handle_next_question mid-session.
        new_milestone_events = self._check_and_persist_new_milestones()

        self._state["status"] = "completed"
        self._state["ended_at"] = datetime.now(UTC).isoformat()
        scores = self._state.get("scores", [])
        raw_scores = self._state.get("raw_scores", scores)
        self._state["overall_score"] = round(sum(scores) / max(len(scores), 1), 3)
        self._state["raw_technical_score"] = round(sum(raw_scores) / max(len(raw_scores), 1), 3)

        report = self._generate_report()
        report["new_milestone_events"] = new_milestone_events
        self._state["report_id"] = report["id"]
        self._cached_report = report

        cid = self._state.get("candidate_id")
        sid = self._state.get("id")
        if cid and sid:
            try:
                from services.storage.database import save_session
                save_session(self._state)
            except Exception:
                pass

        if self._logger:
            try:
                self._logger.finalize({
                    "session_id": self._state["id"],
                    "overall_score": self._state["overall_score"],
                    "raw_technical_score": self._state["raw_technical_score"],
                })
            except Exception:
                pass

        return report

    def _generate_report(self) -> dict:
        """Generate full post-session report from session state."""
        scores = self._state.get("scores", [])
        raw_scores = self._state.get("raw_scores", scores)
        answers = self._state.get("answers", [])
        overall = sum(scores) / max(len(scores), 1)
        raw_technical = sum(raw_scores) / max(len(raw_scores), 1)

        c_topics = set(self._state.get("c_topics", []))
        dsa_topics = set(self._state.get("dsa_topics", []))
        c_scores, dsa_scores = [], []

        all_missing: list = []
        all_strong: list = []
        all_covered: list = []
        q_results: list = []

        conf_scores: list = []
        hes_scores: list = []
        word_counts: list = []
        code_scores: list = []
        concept_scores: list = []
        reasoning_scores: list = []
        timing_scores: list = list(self._state.get("timing_scores", []))
        timing_modifiers: list = list(self._state.get("timing_modifiers", []))
        hints_used = 0
        trend_history: list = []

        questions_map = {q["id"]: q for q in self._state.get("questions", [])}
        # Include follow-up questions injected into queue (not in initial questions list)
        for q in self._question_queue:
            questions_map.setdefault(q["id"], q)

        credits = _compute_credits(answers, questions_map)
        credit_by_qid = credits["per_question"]

        for ans in answers:
            fb = ans.get("feedback") or {}
            qid = ans.get("question_id", "")
            q = questions_map.get(qid, {})
            topic = q.get("topic", "")
            score = float(ans.get("score", 0))
            raw_s = float(ans.get("raw_score", score))
            qtype = q.get("type", "verbal")

            if topic in c_topics:
                c_scores.append(score)
            elif topic in dsa_topics:
                dsa_scores.append(score)

            if qtype == "code":
                code_scores.append(score)

            all_missing.extend(fb.get("missing_concepts") or [])
            all_strong.extend(fb.get("strong_points") or [])
            all_covered.extend(fb.get("covered_concepts") or [])

            sb = fb.get("score_breakdown") or {}
            if "s2" in sb:
                try:
                    concept_scores.append(float(sb["s2"]))
                except (TypeError, ValueError):
                    pass
            elif fb.get("covered_concepts"):
                tot = len(fb.get("covered_concepts", [])) + len(fb.get("missing_concepts", []))
                if tot > 0:
                    concept_scores.append(len(fb.get("covered_concepts", [])) / tot)

            if "r" in sb:
                try:
                    reasoning_scores.append(float(sb["r"]))
                except (TypeError, ValueError):
                    pass

            if "confidence_signal" in sb:
                conf_scores.append(float(sb["confidence_signal"]))

            t = fb.get("trend")
            if t:
                trend_history.append(t)

            for tip in (fb.get("communication_tips") or []):
                if "words" in tip.lower():
                    m = re.search(r"(\d+)\s*words", tip.lower())
                    if m:
                        word_counts.append(int(m.group(1)))
                if "filler" in tip.lower():
                    m2 = re.search(r"(\d+)\s*filler", tip.lower())
                    if m2 and int(m2.group(1)) > 3:
                        hes_scores.append(0.6)

            if ans.get("hint_given"):
                hints_used += 1

            q_results.append({
                "question_id": qid,
                "question_text": q.get("text", ""),
                "topic": topic,
                "type": qtype,
                "difficulty": q.get("difficulty"),
                "raw_score": raw_s,
                "validated_score": raw_s,
                "best_score": raw_s,
                "attempt_number": ans.get("attempt_number", fb.get("attempt_number", 1)),
                "score": score,
                "timing_score": ans.get("timing_score", 1.0),
                "timing_modifier": ans.get("timing_modifier", 0.0),
                "transcript": ans.get("transcript") or "",
                "code_submitted": ans.get("code_submitted") or "",
                "feedback_full": fb,
                "feedback": fb.get("justification") or "",
                "grade": fb.get("grade") or "",
                "score_breakdown": fb.get("score_breakdown") or {},
                "strong_points": fb.get("strong_points") or [],
                "incorrect_or_incomplete": fb.get("incorrect_or_incomplete") or [],
                "missing_concepts": fb.get("missing_concepts") or [],
                "covered_concepts": fb.get("covered_concepts") or [],
                "how_to_improve": fb.get("how_to_improve") or [],
                "communication_tips": fb.get("communication_tips") or [],
                "trend": fb.get("trend") or "stable",
                "trend_note": fb.get("trend_note") or "",
                "stars": _compute_stars(score, qtype == "code", fb.get("tests_passed"), fb.get("tests_total")),
                # Credit is attributed to the root question only (None on a
                # follow-up row) -- see _compute_credits for the chain logic.
                "credits": credit_by_qid.get(qid, {}).get("credit") if qid in credit_by_qid else None,
                "baseline_phase": ans.get("baseline_phase", False),
                "hint_used": bool(ans.get("hint_given")),
                # Rubric's reference answer (already used by the evaluator itself for
                # scoring), for the report's side-by-side candidate-vs-reference view.
                "reference_answer": q.get("reference_answer") or "",
            })

        missing_counts = Counter(all_missing)
        strong_counts = Counter(all_strong)
        covered_counts = Counter(all_covered)

        all_concepts: dict = {}
        for c, cnt in covered_counts.items():
            all_concepts[c] = min(0.95, 0.70 + 0.05 * cnt)
        for m, cnt in missing_counts.items():
            if m not in all_concepts:
                all_concepts[m] = max(0.10, 0.35 - 0.05 * (cnt - 1))

        topic_scores: dict = {}
        for topic in c_topics | dsa_topics:
            ta = [a for a in answers
                  if questions_map.get(a.get("question_id", ""), {}).get("topic") == topic]
            if ta:
                topic_scores[topic] = round(sum(a.get("score", 0) for a in ta) / len(ta), 3)

        avg_conf = round(sum(conf_scores) / max(len(conf_scores), 1), 3) if conf_scores else 0.70
        hes_rate = round(sum(hes_scores) / max(len(hes_scores), 1), 3) if hes_scores else 0.15
        avg_words = sum(word_counts) / max(len(word_counts), 1) if word_counts else 80
        clarity = round(min(1.0, avg_words / 120.0), 3)
        completeness = round(min(1.0, len(answers) / max(self._state.get("num_questions", 5), 1)), 3)
        avg_code_q = round(sum(code_scores) / max(len(code_scores), 1), 3) if code_scores else None

        avg_concept = round(sum(concept_scores) / max(len(concept_scores), 1), 3) if concept_scores else round(raw_technical, 3)
        avg_reasoning = round(sum(reasoning_scores) / max(len(reasoning_scores), 1), 3) if reasoning_scores else round(raw_technical, 3)
        avg_timing = round(sum(timing_scores) / max(len(timing_scores), 1), 3) if timing_scores else 1.0
        net_timing_mod = round(sum(timing_modifiers), 4) if timing_modifiers else 0.0

        trend_summary = "stable"
        if trend_history.count("improving") > trend_history.count("declining"):
            trend_summary = "improving"
        elif trend_history.count("declining") > trend_history.count("improving"):
            trend_summary = "declining"

        # Real score change vs. this candidate's most recent OTHER scored
        # session (for the report hero's "vs last session" chip) -- None
        # (never a fabricated 0) when this is their first scored session.
        previous_session_score = None
        score_delta_vs_previous = None
        try:
            from services.storage.database import list_sessions as _list_sessions
            cid = self._state.get("candidate_id")
            sid = self._state.get("id")
            prior = [
                s for s in _list_sessions(limit=500)
                if s.get("candidate_id") == cid and s.get("id") != sid and s.get("overall_score") is not None
            ]
            if prior:  # list_sessions is already ordered most-recent created_at first
                previous_session_score = float(prior[0]["overall_score"])
                score_delta_vs_previous = round(round(overall, 3) - previous_session_score, 3)
        except Exception:
            pass

        report_id = str(uuid.uuid4())
        return {
            "id": report_id,
            "session_id": self._state["id"],
            "candidate_id": self._state.get("candidate_id"),
            "session_date": self._state.get("created_at"),
            "duration_minutes": self._state.get("duration_minutes"),
            "total_questions": len(scores),
            "overall_score": round(overall, 3),
            "raw_technical_score": round(raw_technical, 3),
            "c_score": round(sum(c_scores) / max(len(c_scores), 1), 3),
            "dsa_score": round(sum(dsa_scores) / max(len(dsa_scores), 1), 3),
            "strengths": [k for k, _ in strong_counts.most_common(6)],
            "missing_concepts": [k for k, _ in missing_counts.most_common(8)],
            # Same ranking as missing_concepts, but with the real counts attached
            # (how many of this session's answered questions mentioned it as
            # missing) so the report can explicitly say what to focus on, not
            # just list the concept names.
            "missing_concepts_detail": [
                {"concept": k, "missed_count": cnt, "questions_total": len(q_results)}
                for k, cnt in missing_counts.most_common(8)
            ],
            "covered_concepts": [k for k, _ in covered_counts.most_common(8)],
            "topic_scores": topic_scores,
            "difficulty_history": self._state.get("difficulty_history", []),
            "score_history": scores,
            "raw_score_history": raw_scores,
            "question_results": q_results,
            "all_concepts": all_concepts,
            "recommendations": _make_recommendations(missing_counts),
            "trend_summary": trend_summary,
            "previous_session_score": previous_session_score,
            "score_delta_vs_previous": score_delta_vs_previous,
            "milestones": _compute_milestones([r for r in q_results if not r.get("baseline_phase")]),
            # Finalized credit allocation (fixed 5/3/1.5/0 scale) -- actual earned
            # and max-possible-at-first-attempt are reported as two SEPARATE
            # numbers and must never be combined into a third "difference" value.
            "credits_earned": credits["total_earned_credits"],
            "max_possible_first_attempt_credits": credits["max_possible_first_attempt_credits"],
            "credits_detail": credit_by_qid,
            "component_breakdown": {
                "technical_score": round(raw_technical, 3),
                "concept_score": avg_concept,
                "reasoning_score": avg_reasoning,
                "communication_score": clarity,
                "timing_score": avg_timing,
                "coding_score": avg_code_q,
                "final_overall": round(overall, 3),
            },
            "timing_analysis": {
                "avg_timing_score": avg_timing,
                "net_timing_modifier": net_timing_mod,
                "response_timing": self._state.get("response_timing", []),
            },
            "behaviour": {
                "avg_confidence": avg_conf,
                "hesitation_rate": hes_rate,
                "clarity_score": clarity,
                "completeness": completeness,
                "code_quality": avg_code_q or 0.0,
                "hints_used": hints_used,
            },
        }
