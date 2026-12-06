"""
PrepAIred — FastAPI Backend
All REST API routes + WebSocket interview handler

Run with:
    uvicorn main:app --reload --port 8000

Requires: fastapi, uvicorn, python-multipart
    pip install fastapi uvicorn python-multipart python-dotenv
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import pickle
import re
import secrets
import sys
import logging
import tempfile
import threading
import time
import uuid
_PROCESS_START = time.perf_counter()
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import UTC, datetime, date
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


from fastapi import Depends, FastAPI, Header, WebSocket, WebSocketDisconnect, HTTPException, UploadFile, File, Form
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, EmailStr

np = None
PPO = None
RL_RUNTIME_AVAILABLE = False

# ── Optional heavy imports (fail gracefully in dev mode) ────────────────
try:
    from logging_agent.logging_agent import LoggingAgent
    LOGGING_READY = True
except ImportError:
    LOGGING_READY = False

try:
    from agents.strategy.hybrid_orchestrator import HybridOrchestrator
    ORCHESTRATOR_READY = True
except ImportError:
    ORCHESTRATOR_READY = False

try:
    from agents.orchestrator.interview_orchestrator import InterviewOrchestrator
    _INTERVIEW_ORCHESTRATOR_READY = True
except ImportError:
    InterviewOrchestrator = None
    _INTERVIEW_ORCHESTRATOR_READY = False

try:
    from agents.question_selector import topic_router as _topic_router
    _TOPIC_ROUTER_READY = True
except ImportError:
    _topic_router = None
    _TOPIC_ROUTER_READY = False

try:
    from agents.orchestrator.feedback_agent import FEEDBACK_AGENT
    FEEDBACK_AGENT_READY = True
except ImportError:
    FEEDBACK_AGENT = None
    FEEDBACK_AGENT_READY = False

try:
    from agents.timing.timer import QuestionTimer
    TIMER_READY = True
except ImportError:
    QuestionTimer = None
    TIMER_READY = False

try:
    from agents.validation.score_validator import ScoreValidator, aggregate_scores
    _SCORE_VALIDATOR = ScoreValidator()
    VALIDATOR_READY = True
except ImportError:
    _SCORE_VALIDATOR = None
    VALIDATOR_READY = False

EVALUATOR_READY = False
EVALUATOR_SOURCE = "mock"
_evaluator_eval = None
_evaluator_get_rubric = None

try:
    from services.evaluator.app import evaluate as _prod_evaluate
    from services.evaluator.app import get_rubric as _prod_get_rubric
    _evaluator_eval = _prod_evaluate
    _evaluator_get_rubric = _prod_get_rubric
    EVALUATOR_READY = True
    EVALUATOR_SOURCE = "services_evaluator"
    print("[INFO] Authoritative production evaluator loaded from services.evaluator.app")
except Exception as exc:
    print(f"[ERROR] Could not load production evaluator from services.evaluator.app: {exc}")
    EVALUATOR_READY = False
    EVALUATOR_SOURCE = "mock"

PIPELINE_READY = LOGGING_READY or ORCHESTRATOR_READY or EVALUATOR_READY
if not PIPELINE_READY:
    print("[WARN] ML pipeline not loaded — running in mock/dev mode")
elif EVALUATOR_READY:
    print(f"[INFO] Evaluator source: {EVALUATOR_SOURCE}")


def _is_followup_question(question: dict) -> bool:
    """Same follow-up test the orchestrator uses (id prefix / parent link / source / flag)."""
    q = question or {}
    return bool(
        str(q.get("id", "")).startswith("fu_")
        or q.get("parent_question_id")
        or q.get("source") in {"qwen_followup", "non_llm_structured_recovery", "qwen_1.5b_llm"}
        or q.get("is_followup")
    )


def _followup_target_rubric(question: dict) -> Optional[dict]:
    """Rubric for scoring a follow-up against its OWN targets, or None.

    A follow-up probes a few specific concepts (`target_concepts`, recorded when
    it was generated), so concept coverage (S2) and semantic similarity (S1) are
    measured against those targets instead of the parent question's full rubric.
    The evaluator formula is unchanged. Kept from the parent: its reference
    answer (the only authored ground truth, used by the CrossEncoder R term) and
    its common-mistake texts (misconception detection). Dropped: the parent's
    FAISS vectors (no `qid`), its bonus concepts and its mandatory-concept cap,
    which belong to the full original question, not to a narrow probe.
    Returns None (old behaviour: parent rubric) when the question is not a
    follow-up or has no usable targets.
    """
    if not _is_followup_question(question):
        return None
    targets: list = []
    for t in question.get("target_concepts") or []:
        t = str(t).strip()
        if t and t.lower() not in {x.lower() for x in targets}:
            targets.append(t)
    targets = targets[:4]
    if not targets:
        return None

    parent = question.get("rubric") if isinstance(question.get("rubric"), dict) else None
    if not parent and _evaluator_get_rubric is not None:
        parent_id = str(question.get("parent_question_id", "") or question.get("parent_id", "")).strip()
        if parent_id:
            try:
                parent = _evaluator_get_rubric(parent_id)
            except Exception:
                parent = None
    parent = parent or {}
    reference = (
        parent.get("answer") or parent.get("reference_answer") or question.get("reference_answer") or ""
    )
    mistakes = (
        parent.get("common_mistakes_addressed") or parent.get("common_mistakes")
        or question.get("common_mistakes") or []
    )
    return {
        "expected_concepts": targets,
        "reference_answer": str(reference),
        "common_mistakes": list(mistakes),
        "mandatory_concepts": [],
        "topic": question.get("topic", "general"),
        "rubric_scope": "followup_targets",
    }


def _run_integrated_evaluator(transcript: str, question: dict) -> Optional[dict]:
    """Score a transcript against `question`'s rubric (embedded, looked up by id/parent id, or synthesized), or None if the evaluator isn't loaded."""
    if not EVALUATOR_READY or _evaluator_eval is None:
        return None

    # 0. Follow-up with recorded targets: score against what the follow-up asked.
    rubric = _followup_target_rubric(question)
    rubric_scope = "followup_targets" if rubric else "question_rubric"

    # 1. Otherwise check if rubric is already embedded in question
    if not rubric:
        rubric = question.get("rubric")

    # 2. If not, lookup by question ID or parent question ID
    if not rubric and _evaluator_get_rubric is not None:
        qid = str(question.get("id", "") or question.get("qid", "")).strip()
        rubric = _evaluator_get_rubric(qid)
        if not rubric:
            parent_id = str(question.get("parent_id", "") or question.get("parent_question_id", "")).strip()
            if parent_id:
                rubric = _evaluator_get_rubric(parent_id)
            elif qid.startswith("fu_") or qid.startswith("f_"):
                parts = qid.split("_")
                if len(parts) >= 2 and parts[1]:
                    rubric = _evaluator_get_rubric(parts[1])

    # 3. If still no rubric, synthesize a domain-grounded rubric from question metadata
    if not rubric:
        topic = question.get("topic", "general")
        expected = question.get("expected_concepts") or [f"{topic} core principle"]
        rubric = {
            "reference_answer": question.get("reference_answer") or question.get("text", ""),
            "expected_concepts": expected,
            "mandatory_concepts": question.get("mandatory_concepts", []),
            "common_mistakes": question.get("common_mistakes", []),
            "topic": topic,
        }

    q_text = str(question.get("text", "") or question.get("question_text", ""))
    raw = _evaluator_eval(q_text, transcript, rubric)
    if not raw:
        return None
    raw["rubric_scope"] = rubric_scope

    score = float(raw.get("final_score", 0.0))
    grade = str(raw.get("grade", "Poor"))
    s1 = float(raw.get("S1_semantic", score))
    s2 = float(raw.get("S2_structural", score))
    r = float(raw.get("reasoning_score", score))

    covered_concepts = list(raw.get("correct_claims", []))
    missing_concepts = list(raw.get("missing_concepts", []))
    incorrect_claims = list(raw.get("incorrect_claims", []))
    strong_points = list(raw.get("strong_points", []))


    # Apply score validation rules if validator ready
    if VALIDATOR_READY and _SCORE_VALIDATOR is not None:
        evidence = {
            "mandatory_pass": bool(raw.get("mandatory_pass", True)),
            "mistake_penalty": float(raw.get("penalty", 0.0)),
        }
        validation = _SCORE_VALIDATOR.validate(score, evidence, is_coding=False)
        score = float(validation.get("validated_score", score))
        raw["validation_trace"] = validation.get("validation_trace", [])

    return {
        "final_score": round(score, 4),
        "question_score": round(score, 4),
        "technical_correctness": round(score, 4),
        "grade": grade,
        "S1_semantic": s1,
        "S2_structural": s2,
        "reasoning_score": r,
        "reasoning_quality": r,
        "concept_coverage": s2,
        "relevance": s1,
        "depth": raw.get("depth", 0.5),
        "communication": raw.get("communication", 0.8),
        "evaluation_confidence": raw.get("evaluation_confidence", 0.9),
        "mandatory_pass": raw.get("mandatory_pass", True),
        "covered_concepts": covered_concepts,
        "missing_concepts": missing_concepts,
        "incorrect_claims": incorrect_claims,
        "weakest_gap": raw.get("weakest_gap", "None"),
        "strong_points": strong_points,
        "concept_details": raw.get("concept_details", []),
        "decision_source": raw.get("decision_source", EVALUATOR_SOURCE),
        "rubric_scope": rubric_scope,
        "raw": raw,
    }

# ── Optional audio analysis agent imports (lazy) ───────────────────────
extract_prosodic_features = None
audio_confidence_score = None
audio_score_breakdown = None
analyze_linguistic_confidence = None
transcribe_and_align = None
score_hesitation = None
build_state_vector = None
reset_audio_session = None
AUDIO_ANALYSIS_READY = False

# Audio initialisation is an explicit state machine: pending -> loading -> ready | failed.
# The lock guards state transitions only (never the import itself), and waiters block on an
# Event with a bounded timeout, so a slow or failed import cannot hang requests indefinitely.
_audio_log = logging.getLogger("prepaired.audio")
_AUDIO_STATE = "pending"
_AUDIO_ERROR: Optional[str] = None
_AUDIO_STATE_LOCK = threading.Lock()
_AUDIO_DONE = threading.Event()
AUDIO_WAIT_TIMEOUT_S = float(os.getenv("PREPAIRED_AUDIO_WAIT_TIMEOUT_S", "180"))
WARMUP_TIMINGS: Dict[str, Any] = {}
_WARMUP_ACTIVE = False


def audio_status() -> Dict[str, Any]:
    """Current state of the lazily-loaded audio analysis stack, for diagnostics/polling."""
    return {"state": _AUDIO_STATE, "error": _AUDIO_ERROR, "ready": AUDIO_ANALYSIS_READY,
            "warmup_seconds": dict(WARMUP_TIMINGS)}


def _ensure_audio_analysis_imports(timeout: Optional[float] = None) -> bool:
    """Return True once the audio stack is usable.

    The first caller performs the import in its own thread; concurrent callers wait (bounded) for it.
    Never call this directly on the event loop for a request that may trigger the import.
    """
    global _AUDIO_STATE
    if AUDIO_ANALYSIS_READY:
        return True
    with _AUDIO_STATE_LOCK:
        owner = _AUDIO_STATE == "pending"
        if owner:
            _AUDIO_STATE = "loading"
    if owner:
        _import_audio_analysis()
    elif not _AUDIO_DONE.wait(AUDIO_WAIT_TIMEOUT_S if timeout is None else timeout):
        _audio_log.warning("Timed out waiting for audio stack initialisation (state=%s)", _AUDIO_STATE)
        return False
    return AUDIO_ANALYSIS_READY


def _import_audio_analysis() -> bool:
    """Import and publish the audio analysis module functions, setting `AUDIO_ANALYSIS_READY` once all succeed."""
    global extract_prosodic_features
    global audio_confidence_score
    global audio_score_breakdown
    global analyze_linguistic_confidence
    global transcribe_and_align
    global score_hesitation
    global build_state_vector
    global reset_audio_session
    global AUDIO_ANALYSIS_READY
    global _AUDIO_STATE, _AUDIO_ERROR

    started = time.perf_counter()
    try:
        from agents.audio.audio_features import extract_prosodic_features as _extract
        from agents.audio.confidence_scorer import score as _score
        from agents.audio.confidence_scorer import score_breakdown as _breakdown
        from agents.audio.hesitation_scorer import score_hesitation as _hesitation
        from agents.audio.nlp_analyzer import analyze_linguistic_confidence as _analyze
        from agents.audio.rl_state_vector import build_state_vector as _build_state
        from agents.audio.rl_state_vector import reset_session as _reset_audio_session
        from agents.audio.transcriber import transcribe_and_align as _transcribe

        # Publish every component first, flag ready last: no request sees a partial stack.
        extract_prosodic_features = _extract
        audio_confidence_score = _score
        audio_score_breakdown = _breakdown
        score_hesitation = _hesitation
        analyze_linguistic_confidence = _analyze
        build_state_vector = _build_state
        reset_audio_session = _reset_audio_session
        transcribe_and_align = _transcribe
        AUDIO_ANALYSIS_READY = True
        _AUDIO_STATE = "ready"
        _audio_log.info("Audio stack ready in %.1fs", time.perf_counter() - started)
        return True
    except BaseException as exc:  # noqa: BLE001 - record any failure so waiters are released
        AUDIO_ANALYSIS_READY = False
        _AUDIO_STATE = "failed"
        _AUDIO_ERROR = f"{type(exc).__name__}: {exc}"
        _audio_log.exception("Audio stack failed to initialise; speech analysis is unavailable")
        print(f"[WARN] Audio_Analysis_agent not loaded — audio confidence analysis disabled: {exc}")
        return False
    finally:
        WARMUP_TIMINGS["audio_imports"] = round(time.perf_counter() - started, 2)
        _AUDIO_DONE.set()


def _warm_up_backend() -> None:
    """Background warm-up: heavy imports/models that would otherwise block the first interview."""
    t0 = time.perf_counter()
    WARMUP_TIMINGS["started_after_boot_s"] = round(t0 - _PROCESS_START, 2)
    # 1. RL stack (needed by session creation) - import only; per-session PPO load stays lazy.
    try:
        from agents.strategy.hybrid_orchestrator import _try_load_rl
        t = time.perf_counter()
        _try_load_rl()
        WARMUP_TIMINGS["rl_import"] = round(time.perf_counter() - t, 2)
    except Exception:
        _audio_log.exception("RL warm-up failed (session creation will retry lazily)")
    # 2. Audio/STT modules.
    _ensure_audio_analysis_imports()
    # 3. STT model weights (otherwise loaded on the first transcription).
    if AUDIO_ANALYSIS_READY and os.getenv("PREPAIRED_WARMUP_STT_MODELS", "1") != "0":
        try:
            from agents.audio import transcriber as _tr
            if getattr(_tr, "_WHISPERX_AVAILABLE", False):
                t = time.perf_counter()
                _tr._get_models()
                WARMUP_TIMINGS["stt_models"] = round(time.perf_counter() - t, 2)
        except Exception:
            _audio_log.exception("STT model warm-up failed (first transcription will retry)")
    WARMUP_TIMINGS["total"] = round(time.perf_counter() - t0, 2)
    _audio_log.info("Backend warm-up finished: %s", WARMUP_TIMINGS)


@asynccontextmanager
async def _lifespan(_app):
    """FastAPI lifespan hook: kick off background warm-up on startup, nothing to do on shutdown."""
    global _WARMUP_ACTIVE
    if os.getenv("PREPAIRED_DISABLE_WARMUP", "0") != "1":
        _WARMUP_ACTIVE = True
        threading.Thread(target=_warm_up_backend, name="backend-warmup", daemon=True).start()
    yield
    # Warm-up is a daemon thread: model loads cannot be interrupted, and nothing needs flushing.


# ── App ─────────────────────────────────────────────────────────────────
app = FastAPI(title="PrepAIred API", version="1.0.0", lifespan=_lifespan)

_DEFAULT_CORS_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:3001",
    "http://127.0.0.1:3001",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]
_cors_env = os.getenv("CORS_ORIGINS", "")
CORS_ORIGINS = [o.strip() for o in _cors_env.split(",") if o.strip()] or _DEFAULT_CORS_ORIGINS

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Admin auth ──────────────────────────────────────────────────────────
# Minimal real gate: admin elevation requires ADMIN_PASSWORD (set via deployment
# secret, never committed); a verified login gets a short-lived bearer token that
# admin routes require. No ADMIN_PASSWORD configured => admin login always rejected
# (previously the client's unauthenticated `admin: true` flag was trusted outright).
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
ADMIN_TOKEN_TTL_S = 12 * 3600
_ADMIN_TOKENS: Dict[str, float] = {}  # token -> expiry (epoch seconds)


def _issue_admin_token() -> str:
    """Mint a new admin session token (random, TTL `ADMIN_TOKEN_TTL_S`) and register its expiry."""
    token = secrets.token_urlsafe(32)
    _ADMIN_TOKENS[token] = time.time() + ADMIN_TOKEN_TTL_S
    return token


def _check_admin_password(candidate_pass: str) -> bool:
    """Constant-time check of `candidate_pass` against `ADMIN_PASSWORD` (always False if no password is configured)."""
    if not ADMIN_PASSWORD:
        return False
    return hmac.compare_digest(candidate_pass or "", ADMIN_PASSWORD)


async def require_admin_token(x_admin_token: Optional[str] = Header(default=None)):
    """FastAPI dependency: raise 401 unless `X-Admin-Token` names a current, unexpired admin session."""
    expiry = _ADMIN_TOKENS.get(x_admin_token or "")
    if expiry is None or expiry < time.time():
        _ADMIN_TOKENS.pop(x_admin_token or "", None)
        raise HTTPException(status_code=401, detail="Admin session required or expired.")

# ── Storage Layer Initialization ──────────────────────────────────────────
try:
    from services.storage.database import init_db
    init_db()
except Exception as exc:
    print(f"[WARN] Database initialization error: {exc}")

# ── In-memory stores (replace with DB in production) ────────────────────
CANDIDATES: Dict[str, dict] = {}
SESSIONS: Dict[str, dict] = {}
REPORTS: Dict[str, dict] = {}

# ── C execution cache ─────────────────────────────────────────────────────
# Bounded, TTL'd, in-process cache of Docker sandbox results, keyed on
# session+question+exact-source+test-suite-version so a question-bank edit or a
# different submission always misses. Never caches infra failures ("sandbox_error",
# "policy_blocked") -- those must always re-execute on retry. Cache hits still flow
# through the full handle_code_submission path (attempt recording, scoring,
# finalization-eligibility); only the Docker call itself is skipped.
_EXEC_CACHE_MAX_SIZE = 256
_EXEC_CACHE_TTL_SEC = 600.0
_EXEC_CACHE: "OrderedDict[str, tuple[float, dict]]" = OrderedDict()
_EXEC_CACHE_LOCK = threading.Lock()
_EXEC_CACHE_CACHEABLE_STATUSES = {
    "accepted", "wrong_answer", "compilation_error", "timeout", "memory_limit", "runtime_error",
}


def _test_suite_version(test_cases: list) -> str:
    """Hash of a question's test cases, so editing the question bank invalidates
    any cached result for that question without needing an explicit cache-clear."""
    try:
        blob = json.dumps(test_cases, sort_keys=True, default=str)
    except Exception:
        blob = str(test_cases)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _exec_cache_key(session_id: str, question_id: str, code: str, test_cases: list) -> str:
    code_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
    return f"{session_id}:{question_id}:{code_hash}:{_test_suite_version(test_cases)}"


def _exec_cache_get(key: str) -> Optional[dict]:
    with _EXEC_CACHE_LOCK:
        entry = _EXEC_CACHE.get(key)
        if entry is None:
            return None
        ts, result = entry
        if time.time() - ts > _EXEC_CACHE_TTL_SEC:
            del _EXEC_CACHE[key]
            return None
        _EXEC_CACHE.move_to_end(key)  # LRU touch
        return result


def _exec_cache_put(key: str, result: dict) -> None:
    status = str(result.get("status", "")).lower()
    if status not in _EXEC_CACHE_CACHEABLE_STATUSES:
        return
    with _EXEC_CACHE_LOCK:
        _EXEC_CACHE[key] = (time.time(), result)
        _EXEC_CACHE.move_to_end(key)
        while len(_EXEC_CACHE) > _EXEC_CACHE_MAX_SIZE:
            _EXEC_CACHE.popitem(last=False)  # evict oldest


# ── Pydantic models ──────────────────────────────────────────────────────
class LoginRequest(BaseModel):
    name: str
    email: str
    college: str = ""
    year: str = ""
    roll: str = ""
    primary_lang: str = "C"
    experience: str = "intermediate"
    admin: bool = False
    adminPass: str = ""

class CreateSessionRequest(BaseModel):
    candidate_id: Optional[str] = None
    c_topics: List[str] = []
    dsa_topics: List[str] = []
    duration_minutes: int = 30
    num_questions: int = 15
    interview_mode: str = "demo_rl"  # demo_rl | standard
    baseline_questions: int = 2
    focus_question_ids: List[str] = []  # optional: pin these question ids at the front of a practice session
    coding_target: Optional[int] = None  # optional: minimum coding questions for this session (None = no quota)
    allow_topic_backfill: bool = True  # whether running out of questions in c_topics/dsa_topics may cross into other topics


class RunCodeRequest(BaseModel):
    code: str
    session_id: str = ""


class BookmarkRequest(BaseModel):
    question_id: str
    note: str = ""


class StudyGoalRequest(BaseModel):
    target_date: str = ""
    minutes_per_day: int = 30
    plan: dict = {}

# ── Question bank (subset — expand from qns.json in Evaluator/) ─────────
QUESTION_BANK = {
    "pointers": [
        {"id": "ptr_01", "text": "Explain pointer arithmetic in C. What happens when you increment a pointer to an int vs a pointer to a char?", "type": "verbal", "difficulty": 2, "topic": "pointers"},
        {"id": "ptr_02", "text": "Write a C function that swaps two integers using pointers.", "type": "code", "difficulty": 2, "topic": "pointers", "code_template": "#include <stdio.h>\n\nvoid swap(int *a, int *b) {\n    // Your implementation\n}\n\nint main() {\n    int x = 5, y = 10;\n    swap(&x, &y);\n    printf(\"%d %d\\n\", x, y); // Expected: 10 5\n    return 0;\n}"},
        {"id": "ptr_03", "text": "What is a dangling pointer? How does it differ from a null pointer? Give a code example of each.", "type": "verbal", "difficulty": 3, "topic": "pointers"},
        {"id": "ptr_04", "text": "Write a C function to find the length of a string using only pointer arithmetic (no array indexing, no strlen).", "type": "code", "difficulty": 3, "topic": "pointers", "code_template": "#include <stdio.h>\n\nint str_len(const char *s) {\n    // Use only pointer arithmetic\n}\n\nint main() {\n    printf(\"%d\\n\", str_len(\"hello\")); // Expected: 5\n    return 0;\n}"},
        {"id": "ptr_05", "text": "Explain double pointers. Write a function that allocates a 2D array dynamically and returns it via a double pointer.", "type": "code", "difficulty": 4, "topic": "pointers"},
    ],
    "memory_management": [
        {"id": "mem_01", "text": "What is the difference between malloc, calloc, and realloc? When would you use each?", "type": "verbal", "difficulty": 2, "topic": "memory_management"},
        {"id": "mem_02", "text": "Write a C program that creates a dynamic array of n integers, fills them with squares, prints them, then frees the memory correctly.", "type": "code", "difficulty": 2, "topic": "memory_management", "code_template": "#include <stdio.h>\n#include <stdlib.h>\n\nint main() {\n    int n = 5;\n    // Your code here\n    return 0;\n}"},
        {"id": "mem_03", "text": "What is a memory leak? Write a function with a memory leak and then fix it.", "type": "code", "difficulty": 3, "topic": "memory_management"},
    ],
    "arrays_strings": [
        {"id": "arr_01", "text": "Write a C function to reverse a string in-place without using a temporary array.", "type": "code", "difficulty": 2, "topic": "arrays_strings", "code_template": "#include <stdio.h>\n#include <string.h>\n\nvoid reverse_str(char *s) {\n    // Your implementation\n}\n\nint main() {\n    char s[] = \"hello\";\n    reverse_str(s);\n    printf(\"%s\\n\", s); // Expected: olleh\n    return 0;\n}"},
        {"id": "arr_02", "text": "Explain how 2D arrays are laid out in memory in C. What is row-major order?", "type": "verbal", "difficulty": 2, "topic": "arrays_strings"},
    ],
    "linked_list": [
        {"id": "ll_01", "text": "Write a C function to reverse a singly linked list iteratively.", "type": "code", "difficulty": 3, "topic": "linked_list", "code_template": "#include <stdio.h>\n#include <stdlib.h>\n\nstruct Node { int data; struct Node *next; };\n\nstruct Node* reverse(struct Node *head) {\n    // Your implementation\n}\n\n// Helper: create list from array\nstruct Node* make_list(int *arr, int n) {\n    if (!n) return NULL;\n    struct Node *h = malloc(sizeof(struct Node));\n    h->data = arr[0]; h->next = NULL;\n    struct Node *t = h;\n    for (int i=1;i<n;i++) { struct Node *nd=malloc(sizeof(struct Node)); nd->data=arr[i]; nd->next=NULL; t->next=nd; t=nd; }\n    return h;\n}\n\nvoid print_list(struct Node *h) { while(h){printf(\"%d \",h->data);h=h->next;} printf(\"\\n\"); }\n\nint main() {\n    int arr[]={1,2,3,4,5};\n    struct Node *head=make_list(arr,5);\n    head=reverse(head);\n    print_list(head); // Expected: 5 4 3 2 1\n    return 0;\n}"},
        {"id": "ll_02", "text": "Detect a cycle in a linked list using Floyd's algorithm. Explain the tortoise and hare approach.", "type": "verbal", "difficulty": 3, "topic": "linked_list"},
    ],
    "dynamic_programming": [
        {"id": "dp_01", "text": "Implement the 0/1 knapsack problem in C using dynamic programming with a 2D table.", "type": "code", "difficulty": 4, "topic": "dynamic_programming", "code_template": "#include <stdio.h>\n\nint knapsack(int W, int *wt, int *val, int n) {\n    // Fill the DP table\n}\n\nint main() {\n    int val[] = {60, 100, 120};\n    int wt[]  = {10, 20, 30};\n    int W = 50, n = 3;\n    printf(\"%d\\n\", knapsack(W, wt, val, n)); // Expected: 220\n    return 0;\n}"},
        {"id": "dp_02", "text": "What is memoization? How does it differ from tabulation? When would you choose one over the other?", "type": "verbal", "difficulty": 3, "topic": "dynamic_programming"},
    ],
    "graphs": [
        {"id": "gr_01", "text": "Implement BFS traversal of a graph represented as an adjacency list in C.", "type": "code", "difficulty": 3, "topic": "graphs"},
        {"id": "gr_02", "text": "Explain Dijkstra's algorithm. What is its time complexity and when does it fail?", "type": "verbal", "difficulty": 4, "topic": "graphs"},
    ],
    "sorting": [
        {"id": "sort_01", "text": "Implement merge sort in C. Explain the time and space complexity.", "type": "code", "difficulty": 3, "topic": "sorting", "code_template": "#include <stdio.h>\n#include <stdlib.h>\n\nvoid merge(int *arr, int l, int m, int r) {\n    // Your merge step\n}\n\nvoid merge_sort(int *arr, int l, int r) {\n    // Your implementation\n}\n\nint main() {\n    int arr[] = {38,27,43,3,9,82,10};\n    merge_sort(arr, 0, 6);\n    for(int i=0;i<7;i++) printf(\"%d \",arr[i]);\n    return 0;\n}"},
    ],
    "trees": [
        {"id": "tree_01", "text": "Write a C function to find the height of a binary tree recursively.", "type": "code", "difficulty": 2, "topic": "trees"},
        {"id": "tree_02", "text": "Explain the difference between in-order, pre-order, and post-order traversal with an example.", "type": "verbal", "difficulty": 2, "topic": "trees"},
    ],
    "stacks_queues": [
        {"id": "sq_01", "text": "Implement a stack using a linked list in C with push, pop, and peek operations.", "type": "code", "difficulty": 2, "topic": "stacks_queues"},
        {"id": "sq_02", "text": "Using a stack, write a C function to check if parentheses in an expression are balanced.", "type": "code", "difficulty": 3, "topic": "stacks_queues"},
    ],
    "arrays_algo": [
        {"id": "aa_01", "text": "Implement Kadane's algorithm in C to find the maximum subarray sum.", "type": "code", "difficulty": 3, "topic": "arrays_algo", "code_template": "#include <stdio.h>\n\nint max_subarray(int *arr, int n) {\n    // Kadane's algorithm\n}\n\nint main() {\n    int arr[] = {-2,1,-3,4,-1,2,1,-5,4};\n    printf(\"%d\\n\", max_subarray(arr, 9)); // Expected: 6\n    return 0;\n}"},
        {"id": "aa_02", "text": "Explain the two-pointer technique. Give two problems where it reduces complexity from O(n²) to O(n).", "type": "verbal", "difficulty": 3, "topic": "arrays_algo"},
    ],
    "structs_unions": [
        {"id": "su_01", "text": "What is struct padding? Why does C add padding bytes and how can you control it?", "type": "verbal", "difficulty": 3, "topic": "structs_unions"},
    ],
    "bit_manipulation": [
        {"id": "bm_01", "text": "Write C functions to: (1) set bit k, (2) clear bit k, (3) toggle bit k, (4) check if bit k is set.", "type": "code", "difficulty": 3, "topic": "bit_manipulation"},
    ],
}


def _normalize_topic_key(value: str) -> str:
    """Lowercase `value` and strip non-alphanumeric characters, for use as a topic dict key."""
    return "".join(ch for ch in (value or "").lower() if ch.isalnum())


def _difficulty_to_level(value: Any) -> int:
    """Map a difficulty value (0-1 float or already a 1-5 level) to an integer level in [1, 5]."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 3
    if v <= 1.0:
        return max(1, min(5, int(round(v * 5))))
    return max(1, min(5, int(round(v))))


def _lexical_token_overlap(t1: str, t2: str) -> float:
    """Calculate lexical/token Jaccard overlap between two question texts."""
    words1 = set(re.findall(r"\w+", (t1 or "").lower()))
    words2 = set(re.findall(r"\w+", (t2 or "").lower()))
    if not words1 or not words2:
        return 0.0
    return len(words1 & words2) / len(words1 | words2)

# Backward-compatible alias for existing imports/callers
_text_similarity = _lexical_token_overlap



def _load_question_bank_from_qns() -> Optional[Dict[str, List[dict]]]:
    """Load and normalize the question bank from `qns.json` (merging matching rubrics, translating each code question's test-case schema), grouped by topic key."""
    root = Path(__file__).resolve().parent.parent.parent
    candidates = [
        root / "data" / "questions" / "qns.json",
        root / "services" / "evaluator" / "assets" / "qns.json",
        root / "qns.json",
    ]

    rubric_candidates = [
        root / "data" / "rubrics" / "rubrics_final_clean.json",
        root / "services" / "evaluator" / "assets" / "rubrics.json",
    ]

    rubrics_by_qid: Dict[str, dict] = {}
    for rpath in rubric_candidates:
        if rpath.exists():
            try:
                with rpath.open("r", encoding="utf-8") as rf:
                    rlist = json.load(rf)
                    if isinstance(rlist, list):
                        for r in rlist:
                            if isinstance(r, dict) and "qid" in r:
                                rubrics_by_qid[str(r["qid"])] = r
                if rubrics_by_qid:
                    break
            except Exception as rexc:
                print(f"[WARN] Failed loading rubrics from {rpath}: {rexc}")

    for path in candidates:
        if not path.exists():
            continue
        try:
            with path.open("r", encoding="utf-8") as f:
                rows = json.load(f)
            if not isinstance(rows, list):
                continue

            grouped: Dict[str, List[dict]] = {}
            for row in rows:
                if not isinstance(row, dict):
                    continue
                topic_raw = str(row.get("topic", "general"))
                topic_key = _normalize_topic_key(topic_raw) or "general"
                qid = str(row.get("qid", "")) or str(uuid.uuid4())
                q_text = (row.get("question_text") or row.get("text") or "").strip()
                q_type = str(row.get("type", "theory")).lower()

                # Get matching rubric
                rubric = rubrics_by_qid.get(qid, {})
                lm = rubric.get("logic_markers", {}) or rubric.get("logic_markers_covered", {})
                mandatory = list(lm.get("mandatory", [])) if isinstance(lm, dict) else []
                concept_groups = list(lm.get("concept_groups", [])) if isinstance(lm, dict) else []
                semantic_targets = list(rubric.get("semantic_targets", []) or rubric.get("semantic_coverage", []))
                common_mistakes = list(rubric.get("common_mistakes", []) or rubric.get("common_mistakes_addressed", []))
                bonus = list(lm.get("advanced_bonus", [])) if isinstance(lm, dict) else []
                ref_ans = str(rubric.get("logic_context") or rubric.get("answer") or "")

                expected_concepts = list(mandatory)
                for grp in concept_groups:
                    if isinstance(grp, list) and grp:
                        expected_concepts.append(grp[0])
                    elif isinstance(grp, str):
                        expected_concepts.append(grp)
                for st in semantic_targets:
                    if st not in expected_concepts:
                        expected_concepts.append(st)

                category = "c" if "c" in topic_key or topic_key in {
                    "pointers", "memorymanagement", "storageclasses", "functions", "cvariables",
                    "cprogramming", "preprocessor", "linkage", "enum", "structsunions", "bitmanipulation", "advancedc"
                } else "dsa"

                # qns.json's raw test-case schema (input/expected_output/hidden) does not
                # match agents.coding_executor's schema (input/expected/is_hidden/is_mandatory);
                # translate once here so the Docker sandbox receives real test cases instead
                # of silently scoring against an empty list.
                test_cases = []
                for tc_idx, tc in enumerate(row.get("test_cases") or [], 1):
                    if not isinstance(tc, dict):
                        continue
                    test_cases.append({
                        "id": str(tc.get("id", f"tc_{tc_idx}")),
                        "input": str(tc.get("input", tc.get("stdin", ""))),
                        "expected": str(tc.get("expected", tc.get("expected_output", tc.get("stdout", "")))),
                        "is_hidden": bool(tc.get("is_hidden", tc.get("hidden", False))),
                        "is_mandatory": bool(tc.get("is_mandatory", False)),
                    })

                question = {
                    "id": qid,
                    "text": q_text,
                    "type": "code" if "coding" in q_type or "code" in q_type else "verbal",
                    "difficulty": _difficulty_to_level(row.get("difficulty", 3)),
                    "difficulty_float": float(row.get("difficulty", 0.6)),
                    "topic": topic_key,
                    "category": category,
                    "time_limit_sec": int(row.get("time_limit_sec", 75)),
                    "bloom_level": str(row.get("bloom_level") or row.get("blooms_level") or "L3"),
                    "expected_concepts": expected_concepts,
                    "mandatory_concepts": mandatory,
                    "common_mistakes": common_mistakes,
                    "reference_answer": ref_ans,
                    "possible_followups": bonus,
                    "rubric": rubric,
                    "constraints": row.get("constraints", ""),
                    "code_template": row.get("code_template") or row.get("starter_code") or "",
                    "test_cases": test_cases,
                }
                grouped.setdefault(topic_key, []).append(question)

            if grouped:
                total_loaded = sum(len(v) for v in grouped.values())
                print(f"[INFO] Loaded question bank from {path} ({total_loaded} questions, {len(rubrics_by_qid)} rubrics)")
                return grouped
        except Exception as exc:
            print(f"[WARN] Failed loading question bank from {path}: {exc}")

    return None


_loaded_bank = _load_question_bank_from_qns()
if _loaded_bank:
    QUESTION_BANK = _loaded_bank

def select_questions(
    c_topics: list,
    dsa_topics: list,
    num: int,
    difficulty: int = 2,
    exclude_ids: Optional[set] = None,
    candidate_state: Optional[dict] = None,
    coding_target: Optional[int] = None,
    allow_topic_backfill: bool = True,
) -> list:
    """
    Personalized question selection with 3-level duplicate prevention and baseline Easy/Easy-Medium start.

    Difficulty is always chosen first (via `difficulty`/the per-pick diff_penalty below);
    `coding_target`/`allow_topic_backfill` only ever influence *which type bucket* a pick is
    drawn from, never the target difficulty itself.

    Args:
        coding_target (Optional[int]): Minimum number of coding ("code"-type) questions
            this batch should contain, or None for the selector's normal unconstrained
            verbal/code alternation (unchanged default behavior). When the number of
            slots still to fill equals the number of coding picks still owed, the picker
            is forced into the "code" bucket for that slot (generalized "last eligible
            coding opportunity" -- this is also what fires on the literal last slot).
            Never forces a different difficulty, and if no eligible coding question
            exists when forced, the quota is simply left unmet (logged, not raised).
        allow_topic_backfill (bool): Whether exhausting `c_topics`/`dsa_topics` may fall
            back to the broader question bank (default True, the pre-existing behavior).
            When False, running out of eligible questions in the requested topics means
            returning fewer than `num` questions rather than silently crossing topics.
    """
    seen_ids = set(exclude_ids or [])
    seen_texts = set()
    if candidate_state:
        for prev_qid in candidate_state.get("question_history", []):
            seen_ids.add(str(prev_qid))

    pool = []
    all_topics = [t for t in (c_topics + dsa_topics) if t]
    if all_topics:
        for topic in all_topics:
            topic_key = _normalize_topic_key(topic)
            for bank_topic, bank_qs in QUESTION_BANK.items():
                if topic_key == bank_topic or topic_key in bank_topic or bank_topic in topic_key:
                    pool.extend(bank_qs)

    if not pool:
        for qs in QUESTION_BANK.values():
            pool.extend(qs)

    # Level 1: Deduplicate by ID
    unique_pool = []
    for q in pool:
        qid = str(q.get("id", ""))
        if qid in seen_ids:
            continue
        # Level 2: Deduplicate by normalized text
        norm_text = re.sub(r"\s+", " ", q.get("text", "").strip().lower())
        if norm_text in seen_texts:
            continue
        seen_texts.add(norm_text)
        unique_pool.append(q)

    # Personalization scoring weights
    weaknesses = set(candidate_state.get("weaknesses", [])) if candidate_state else set()
    strengths = set(candidate_state.get("strengths", [])) if candidate_state else set()

    # Phase 2 (topic-aware routing / evidence-based recovery): read-only, optional
    # keys the orchestrator may have populated on `candidate_state` (see
    # InterviewOrchestrator._init_topic_evidence / _record_concept_evidence).
    # Absent for every pre-Phase-2 caller/test -> concept_bonus below is always
    # 0.0 and behavior is unchanged; this never adds a required parameter.
    topic_concept_evidence = (candidate_state or {}).get("topic_concept_evidence") or {}
    recovery_target_concept = (candidate_state or {}).get("recovery_target_concept")
    asked_concepts_this_session = set((candidate_state or {}).get("asked_concepts_this_session") or [])

    type_buckets = {"verbal": [], "code": []}
    for q in unique_pool:
        qtype = "code" if q.get("type") == "code" else "verbal"
        type_buckets[qtype].append(q)

    for items in type_buckets.values():
        items.sort(key=lambda q: (abs(q.get("difficulty", 3) - difficulty), q.get("id", "")))

    topic_counts: Dict[str, int] = {}
    result: List[dict] = []
    next_type = "verbal"
    coding_picked = 0

    while len(result) < num and (type_buckets["verbal"] or type_buckets["code"]):
        # First question MUST be Easy / Easy-Medium (difficulty <= 2)
        target_diff = 2 if len(result) == 0 else difficulty

        preferred = next_type if type_buckets[next_type] else ("code" if type_buckets["code"] else "verbal")

        # Coding quota: never changes target_diff above, only which type bucket this
        # slot draws from. Fires once the remaining slots are exactly (or fewer than)
        # the remaining coding requirement -- i.e. skipping "code" again would make the
        # quota impossible to meet, which is also exactly true on the literal last slot.
        if coding_target is not None:
            remaining_slots = num - len(result)
            remaining_coding_needed = max(0, int(coding_target) - coding_picked)
            if remaining_coding_needed > 0 and remaining_slots <= remaining_coding_needed and type_buckets["code"]:
                preferred = "code"

        candidates = type_buckets[preferred]
        if not candidates:
            # Fall back to other bucket
            alt = "code" if preferred == "verbal" else "verbal"
            candidates = type_buckets.get(alt, [])
            if not candidates:
                break
            preferred = alt

        pick_idx = 0
        best_score = None
        for i, q in enumerate(candidates):
            q_text = q.get("text", "")
            # Level 3: Lexical/token overlap deduplication (Jaccard threshold >= 0.75) against session history
            lexical_conflict = False
            for prev_selected in result:
                sim = _lexical_token_overlap(q_text, prev_selected.get("text", ""))
                if sim >= 0.75:
                    lexical_conflict = True
                    break
            if lexical_conflict:
                continue


            q_diff = q.get("difficulty", 3)
            diff_penalty = abs(q_diff - target_diff)
            # Enforce Easy/Easy-Medium constraint for question 1
            if len(result) == 0 and q_diff > 2:
                diff_penalty += 5.0

            topic = q.get("topic", "")
            diversity_penalty = topic_counts.get(topic, 0) * 0.40

            # Personalization adaptation
            adaptation_bonus = 0.0
            if topic in weaknesses and target_diff <= 2:
                adaptation_bonus -= 0.30  # prioritize foundational remediation
            elif topic in strengths and target_diff >= 4:
                adaptation_bonus -= 0.30  # prioritize advanced depth probe

            concept_bonus = 0.0
            if _TOPIC_ROUTER_READY and _topic_router is not None:
                try:
                    concept_bonus = _topic_router.concept_priority_bonus(
                        q,
                        topic_evidence=topic_concept_evidence.get(topic),
                        recovery_target_concept=recovery_target_concept,
                        asked_concepts_this_session=asked_concepts_this_session,
                    )
                except Exception:
                    concept_bonus = 0.0

            score = diff_penalty + diversity_penalty + adaptation_bonus + concept_bonus
            if best_score is None or score < best_score:
                best_score = score
                pick_idx = i

        if best_score is None or not candidates:
            break

        q = candidates.pop(pick_idx)
        seen_ids.add(str(q.get("id", "")))
        result.append(q)
        topic = q.get("topic", "")
        topic_counts[topic] = topic_counts.get(topic, 0) + 1
        if preferred == "code":
            coding_picked += 1
        next_type = "code" if preferred == "verbal" else "verbal"

    if coding_target is not None and coding_picked < int(coding_target):
        print(f"[INFO] select_questions: coding_target={coding_target} not met "
              f"(picked {coding_picked}) -- no eligible unseen coding question left "
              f"at the requested difficulty/topics.")

    # If selected topics had fewer than requested questions, backfill from the broader question bank
    if len(result) < num and allow_topic_backfill:
        backfilled = 0
        for bank_topic, bank_qs in QUESTION_BANK.items():
            for q in bank_qs:
                qid = str(q.get("id", ""))
                if qid in seen_ids:
                    continue
                norm_text = re.sub(r"\s+", " ", q.get("text", "").strip().lower())
                if norm_text in seen_texts:
                    continue
                seen_texts.add(norm_text)
                seen_ids.add(qid)
                result.append(q)
                backfilled += 1
                if q.get("type") == "code":
                    coding_picked += 1
                if len(result) >= num:
                    break
            if len(result) >= num:
                break
        if backfilled:
            print(f"[INFO] select_questions: topic backfill added {backfilled} question(s) "
                  f"outside the requested topics (allow_topic_backfill=True).")
    elif len(result) < num and not allow_topic_backfill:
        print(f"[INFO] select_questions: only {len(result)}/{num} questions available in the "
              f"requested topics and allow_topic_backfill=False -- not crossing into other topics.")

    return result[:num]




def _analyze_audio_confidence(audio_path: str, transcript_text: str = "", session_id: str = "",
                              transcription: Optional[dict] = None) -> Optional[dict]:
    """Run the audio pipeline (prosody, linguistic confidence, hesitation, RL state vector) on `audio_path` and return the combined confidence breakdown, or None if the audio stack isn't ready."""
    if not _ensure_audio_analysis_imports():
        return None

    try:
        prosodic = extract_prosodic_features(audio_path)
        if transcription is None:
            transcription = transcribe_and_align(audio_path) if transcribe_and_align else {}

        # Use authoritative server transcript for linguistic analysis
        effective_transcript = (transcription.get("transcript") or transcript_text or "").strip()

        linguistic = analyze_linguistic_confidence(effective_transcript)
        final_score = audio_confidence_score(prosodic, transcription, linguistic)

        breakdown = audio_score_breakdown(prosodic, transcription, linguistic)
        hesitation = score_hesitation(prosodic, transcription) if score_hesitation else None

        rl_state = None
        if build_state_vector:
            session = SESSIONS.get(session_id, {}) if session_id else {}
            raw_diff = session.get("current_difficulty", 3)
            try:
                diff_norm = float(raw_diff)
            except (TypeError, ValueError):
                diff_norm = 3.0
            if diff_norm > 1.0:
                diff_norm = max(0.0, min(1.0, diff_norm / 5.0))

            rl_state = build_state_vector(
                confidence_score=final_score,
                hesitation=hesitation or {"hesitation_score": 0.5},
                transcription=transcription,
                linguistic=linguistic,
                session_id=session_id or "default",
                current_difficulty=diff_norm,
                question_index=int(session.get("question_index", 0) or 0),
                max_questions=int(session.get("num_questions", 10) or 10),
            )

        return {
            "confidence_score": final_score,
            "label": (
                "high" if final_score >= 0.70 else
                "medium" if final_score >= 0.45 else
                "low"
            ),
            "prosodic": prosodic,
            "transcription": {
                "pause_count": transcription.get("pause_count", 0),
                "total_pause_time": transcription.get("total_pause_time", 0.0),
                "total_speech_time": transcription.get("total_speech_time", 0.0),
                "true_speaking_rate": transcription.get("true_speaking_rate", 0.0),
                "alignment_source": transcription.get("alignment_source", "unknown"),
            },
            "linguistic": linguistic,
            "breakdown": breakdown,
            "hesitation": hesitation,
            "rl_state": rl_state,
        }
    except Exception as exc:
        return {
            "error": str(exc),
            "confidence_score": 0.0,
            "label": "unavailable",
        }


# ── Session dict shim (handles both InterviewOrchestrator and legacy dicts)
def _get_session_dict(session_id: str) -> dict:
    """Return `session_id`'s session as a plain dict, whether it's stored as an `InterviewOrchestrator` or a legacy dict."""
    obj = SESSIONS.get(session_id)
    if obj is None:
        return {}
    return obj.to_session_dict() if hasattr(obj, "to_session_dict") else obj


# ── REST Routes ──────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    """Liveness/readiness check: pipeline and audio-stack status for monitoring and the frontend."""
    audio = audio_status()
    # HTTP 200 always (liveness); `status` says whether required functionality is usable.
    if audio["state"] == "failed":
        status = "degraded"
    elif audio["state"] == "loading" or (audio["state"] == "pending" and _WARMUP_ACTIVE):
        status = "starting"
    else:
        status = "ok"
    return {"status": status, "pipeline_ready": PIPELINE_READY, "audio": audio,
            "timestamp": datetime.now(UTC).isoformat()}


@app.post("/api/login")
async def login(req: LoginRequest):
    """Register/login a candidate with persistent identity across sessions."""
    granted_admin = bool(req.admin) and _check_admin_password(req.adminPass)
    if req.admin and not granted_admin:
        raise HTTPException(status_code=401, detail="Incorrect admin password.")
    admin_token = _issue_admin_token() if granted_admin else None
    try:
        from services.storage.database import get_or_create_candidate
        candidate = get_or_create_candidate(
            email=req.email,
            name=req.name,
            college=req.college,
            year=req.year,
            roll=req.roll,
            primary_lang=req.primary_lang,
            experience=req.experience,
            is_admin=granted_admin,
        )
        cid = candidate["id"]
        candidate["is_admin"] = granted_admin
        if admin_token:
            candidate["admin_token"] = admin_token
        CANDIDATES[cid] = candidate
        return candidate
    except Exception as exc:
        cid = str(uuid.uuid4())
        candidate = {
            "id": cid,
            "name": req.name,
            "email": req.email,
            "college": req.college,
            "year": req.year,
            "roll": req.roll,
            "primary_lang": req.primary_lang,
            "experience": req.experience,
            "is_admin": granted_admin,
            "created_at": datetime.now(UTC).isoformat(),
        }
        if admin_token:
            candidate["admin_token"] = admin_token
        CANDIDATES[cid] = candidate
        return candidate


def _with_focus_questions(base_select, focus_ids: List[str]):
    """Wrap select_questions so the first call (initial session queue) starts with the requested questions.

    Later calls (difficulty adaptation rebuilds) are delegated unchanged, so the RL/guardrail behaviour is untouched.
    """
    state = {"used": False}

    def _select(c_topics, dsa_topics, num, difficulty=2, exclude_ids=None, candidate_state=None, **kwargs):
        """Delegate to `base_select`, then pin `focus_ids` to the front of the result on the first (unexcluded) call only.

        `**kwargs` (coding_target/allow_topic_backfill) are forwarded unchanged so quota
        tracking isn't silently disabled just because focus questions are also in play.
        """
        base = base_select(c_topics, dsa_topics, num, difficulty, exclude_ids=exclude_ids, candidate_state=candidate_state, **kwargs)
        if state["used"] or exclude_ids is not None:
            return base
        state["used"] = True
        by_id = {str(q.get("id")): q for qs in QUESTION_BANK.values() for q in qs}
        pinned = [by_id[i] for i in focus_ids if i in by_id][:max(num, 1)]
        pinned_ids = {str(q["id"]) for q in pinned}
        rest = [q for q in base if str(q.get("id")) not in pinned_ids]
        return (pinned + rest)[:max(num, len(pinned))]

    return _select


def _question_lookup() -> Dict[str, dict]:
    """Flat question-id -> question dict view of the loaded question bank (read-only, for analytics)."""
    return {str(q.get("id")): q for qs in QUESTION_BANK.values() for q in qs if isinstance(q, dict)}


@app.get("/api/candidates/{candidate_id}/dashboard")
async def candidate_dashboard(candidate_id: str, tz_offset_minutes: int = 0):
    """Aggregated progress for one candidate, derived from stored attempts (no fabricated values)."""
    try:
        from services.storage.analytics import build_dashboard
        return build_dashboard(candidate_id, _question_lookup(), tz_offset_minutes=int(tz_offset_minutes))
    except Exception as exc:
        raise HTTPException(500, f"Could not build dashboard: {exc}")


@app.get("/api/candidates/{candidate_id}/analytics")
async def candidate_analytics(candidate_id: str, tz_offset_minutes: int = 0):
    """Detailed analytics (per-topic/trend breakdown) for one candidate, derived from stored attempts."""
    try:
        from services.storage.analytics import build_analytics
        return build_analytics(candidate_id, _question_lookup(), tz_offset_minutes=int(tz_offset_minutes))
    except Exception as exc:
        raise HTTPException(500, f"Could not build analytics: {exc}")


@app.get("/api/candidates/{candidate_id}/weakness-map")
async def candidate_weakness_map(candidate_id: str):
    """Per-topic weakness map for one candidate, derived from stored attempts."""
    try:
        from services.storage.analytics import build_weakness_map
        return build_weakness_map(candidate_id, _question_lookup())
    except Exception as exc:
        raise HTTPException(500, f"Could not build weakness map: {exc}")


@app.get("/api/candidates/{candidate_id}/compare/{question_id}")
async def candidate_compare_attempts(candidate_id: str, question_id: str):
    """Side-by-side comparison of a candidate's attempts on one question."""
    try:
        from services.storage.analytics import build_compare
        return build_compare(candidate_id, question_id, _question_lookup())
    except Exception as exc:
        raise HTTPException(500, f"Could not compare attempts: {exc}")


# ── Bookmarks ──────────────────────────────────────────────────────────────

@app.get("/api/candidates/{candidate_id}/bookmarks")
async def list_candidate_bookmarks(candidate_id: str):
    """List all bookmarked questions for a candidate, with question text/topic attached."""
    try:
        from services.storage.database import list_bookmarks
        bookmarks = list_bookmarks(candidate_id)
        lookup = _question_lookup()
        for b in bookmarks:
            q = lookup.get(str(b.get("question_id")), {})
            b["question_text"] = q.get("text", "")
            b["topic"] = q.get("topic", "")
            b["difficulty"] = q.get("difficulty")
        return {"bookmarks": bookmarks}
    except Exception as exc:
        raise HTTPException(500, f"Could not list bookmarks: {exc}")


@app.post("/api/candidates/{candidate_id}/bookmarks")
async def create_candidate_bookmark(candidate_id: str, req: BookmarkRequest):
    """Create or update (if already bookmarked) a bookmark with an optional note."""
    try:
        from services.storage.database import add_bookmark
        return add_bookmark(candidate_id, req.question_id, req.note)
    except Exception as exc:
        raise HTTPException(500, f"Could not save bookmark: {exc}")


@app.delete("/api/candidates/{candidate_id}/bookmarks/{question_id}")
async def delete_candidate_bookmark(candidate_id: str, question_id: str):
    """Remove a candidate's bookmark for `question_id`, or 404 if it wasn't bookmarked."""
    try:
        from services.storage.database import remove_bookmark
        removed = remove_bookmark(candidate_id, question_id)
        if not removed:
            raise HTTPException(404, "Bookmark not found")
        return {"status": "removed"}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(500, f"Could not remove bookmark: {exc}")


# ── Study goal (server-synced; localStorage remains the offline fallback) ──

@app.get("/api/candidates/{candidate_id}/study-goal")
async def get_candidate_study_goal(candidate_id: str):
    """Fetch a candidate's server-synced study goal, or sensible defaults if none is saved."""
    try:
        from services.storage.database import get_study_goal
        goal = get_study_goal(candidate_id)
        return goal or {"candidate_id": candidate_id, "target_date": "", "minutes_per_day": 30, "plan": {}}
    except Exception as exc:
        raise HTTPException(500, f"Could not load study goal: {exc}")


@app.put("/api/candidates/{candidate_id}/study-goal")
async def put_candidate_study_goal(candidate_id: str, req: StudyGoalRequest):
    """Save (create or overwrite) a candidate's study goal."""
    try:
        from services.storage.database import save_study_goal
        return save_study_goal(candidate_id, req.target_date, req.minutes_per_day, req.plan)
    except Exception as exc:
        raise HTTPException(500, f"Could not save study goal: {exc}")


@app.post("/api/sessions")
async def create_session(req: CreateSessionRequest):
    """Create a new interview session."""
    sid = str(uuid.uuid4())
    cid = (req.candidate_id or "").strip() or f"guest_{uuid.uuid4().hex[:8]}"
    candidate = CANDIDATES.get(cid)
    if not candidate:
        try:
            from services.storage.database import get_candidate_by_id
            db_cand = get_candidate_by_id(cid)
            if db_cand:
                candidate = db_cand
                CANDIDATES[cid] = candidate
        except Exception:
            pass
    if not candidate:
        candidate = {"id": cid, "name": "Guest Candidate", "email": "guest@example.com"}

    config = {
        "c_topics": req.c_topics,
        "dsa_topics": req.dsa_topics,
        "duration_minutes": req.duration_minutes,
        "num_questions": req.num_questions,
        "interview_mode": req.interview_mode,
        "baseline_questions": getattr(req, "baseline_questions", None),
        "defer_rl": True,
        "coding_target": req.coding_target,
        "allow_topic_backfill": req.allow_topic_backfill,
    }

    select_fn = select_questions
    focus_ids = [str(q) for q in (getattr(req, "focus_question_ids", None) or []) if str(q).strip()]
    if focus_ids:
        select_fn = _with_focus_questions(select_questions, focus_ids)

    if _INTERVIEW_ORCHESTRATOR_READY and InterviewOrchestrator is not None:
        def _build_session():
            """Construct the `InterviewOrchestrator` for this session (run in a worker thread so a cold-start RL import doesn't freeze the event loop)."""
            orch = InterviewOrchestrator(
                session_id=sid,
                candidate=candidate,
                config=config,
                evaluator_fn=_run_integrated_evaluator,
                select_questions_fn=select_fn,
            )
            SESSIONS[sid] = orch
            try:
                from services.storage.database import save_session
                save_session(orch.to_session_dict())
            except Exception:
                pass
            return orch

        orchestrator = await run_in_threadpool(_build_session)
        # Never import the heavy audio stack here; a not-yet-loaded audio module has no state
        # for this new session id, so there is nothing to reset.
        if AUDIO_ANALYSIS_READY and reset_audio_session is not None:
            try:
                reset_audio_session(sid)
            except Exception:
                pass
        return {k: v for k, v in orchestrator.to_session_dict().items() if k != "questions"}

    raise HTTPException(503, "InterviewOrchestrator unavailable — check server imports")


@app.get("/api/history/{candidate_id}/{question_id}")
async def get_history_for_question(candidate_id: str, question_id: str):
    """Retrieve historical attempts and previous best answer for candidate on question."""
    try:
        from services.storage.database import get_question_attempts, get_best_attempt
        attempts = get_question_attempts(candidate_id, question_id)
        best = get_best_attempt(candidate_id, question_id)
        return {
            "candidate_id": candidate_id,
            "question_id": question_id,
            "has_history": len(attempts) > 0,
            "total_attempts": len(attempts),
            "best_attempt": best,
            "attempts": attempts,
        }
    except Exception as e:
        raise HTTPException(500, f"Error retrieving history: {str(e)}")


@app.get("/api/history/{candidate_id}")
async def get_full_candidate_history(candidate_id: str):
    """Retrieve full learning history for candidate across all questions."""
    try:
        from services.storage.database import get_candidate_history
        history = get_candidate_history(candidate_id)
        return {
            "candidate_id": candidate_id,
            "history": history,
        }
    except Exception as e:
        raise HTTPException(500, f"Error retrieving history: {str(e)}")


@app.get("/api/sessions/{session_id}")
async def get_session(session_id: str):
    """Current session state (minus the full question list) for `session_id`."""
    if session_id not in SESSIONS:
        raise HTTPException(404, "Session not found")
    s = _get_session_dict(session_id)
    return {k: v for k, v in s.items() if k != "questions"}


@app.post("/api/sessions/{session_id}/end")
async def end_session(session_id: str):
    """End the session, generate and store its final report, and return the report id."""
    if session_id not in SESSIONS:
        raise HTTPException(404, "Session not found")
    obj = SESSIONS[session_id]
    report = await obj.end()
    REPORTS[report["id"]] = report
    return {"report_id": report["id"]}


@app.get("/api/sessions/{session_id}/milestones")
async def get_session_milestones(session_id: str):
    """All milestone events persisted for this session, oldest first.

    Lets a reconnecting client re-fetch events it may have missed over the WS
    (including ones already acknowledged, so the client can also confirm a
    previously-sent acknowledgement actually stuck before deciding whether to show
    a celebration again)."""
    from services.storage.database import get_milestone_events
    try:
        return {"events": get_milestone_events(session_id)}
    except Exception as exc:
        raise HTTPException(500, f"Could not load milestone events: {exc}")


@app.post("/api/sessions/{session_id}/milestones/{event_id}/ack")
async def acknowledge_session_milestone(session_id: str, event_id: str):
    """Acknowledge a milestone event (dismiss its celebration). Idempotent: calling
    this again for an already-acknowledged event just returns it unchanged."""
    from services.storage.database import acknowledge_milestone_event
    event = acknowledge_milestone_event(event_id)
    if event is None:
        raise HTTPException(404, "Milestone event not found")
    if str(event.get("session_id")) != str(session_id):
        raise HTTPException(404, "Milestone event not found for this session")
    return event


@app.get("/api/sessions/{session_id}/comprehensive-feedback")
async def list_session_comprehensive_feedback(session_id: str):
    """All comprehensive-feedback reports generated so far for this session,
    keyed by root question id.

    Lets a reconnecting/refreshing client retrieve a report that finished
    generating in the background while it was disconnected (see
    InterviewOrchestrator._generate_comprehensive_feedback_background) without
    waiting on the live WebSocket's one-time `comprehensive_feedback` push."""
    from services.storage.database import list_comprehensive_feedback_for_session
    try:
        rows = list_comprehensive_feedback_for_session(session_id)
    except Exception as exc:
        raise HTTPException(500, f"Could not load comprehensive feedback: {exc}")
    return {"reports": rows}


@app.get("/api/sessions/{session_id}/comprehensive-feedback/{question_id}")
async def get_session_comprehensive_feedback(session_id: str, question_id: str):
    """One root question's comprehensive-feedback status/report, for polling
    while generation is still in progress (status: generating/completed/failed)."""
    from services.storage.database import get_comprehensive_feedback
    try:
        row = get_comprehensive_feedback(session_id, question_id)
    except Exception as exc:
        raise HTTPException(500, f"Could not load comprehensive feedback: {exc}")
    if row is None:
        return {"status": "not_required", "report": None}
    return row


@app.get("/api/reports/{session_id}")
@app.get("/api/sessions/{session_id}/report")
async def get_report(session_id: str):
    """Look up a report by report id or by the session id it's linked to."""
    # Try direct report lookup by report UUID
    if session_id in REPORTS:
        return REPORTS[session_id]
    # Try session's linked report — use _get_session_dict to handle both orch and legacy dict
    s = _get_session_dict(session_id)
    report_id = s.get("report_id") if s else None
    if report_id and report_id in REPORTS:
        return REPORTS[report_id]
    # If session is an active orchestrator, finalize and return report
    if session_id in SESSIONS:
        obj = SESSIONS[session_id]
        if hasattr(obj, "end"):
            report = await obj.end()
            REPORTS[report["id"]] = report
            return report
    raise HTTPException(404, "Report not found")


@app.get("/api/sessions/{session_id}/report/pdf")
async def get_report_pdf(session_id: str):
    """Render the same report data already assembled by `get_report` as a downloadable PDF.
    Reuses that endpoint's lookup/finalize logic rather than duplicating it -- this route only
    adds the PDF rendering step on top of an already-correct report dict."""
    report = await get_report(session_id)
    try:
        pdf_bytes = _render_report_pdf(report)
    except Exception as exc:
        raise HTTPException(500, f"Could not render PDF report: {exc}")
    filename = f"prepaired_report_{session_id[:8]}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _render_report_pdf(r: dict) -> bytes:
    """Build a formatted PDF of a session report dict (the same shape `get_report` returns)
    using reportlab. Kept in `main.py` next to its only caller rather than as a shared module --
    it has no other consumer."""
    import io
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, ListFlowable, ListItem,
    )

    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=styles["Heading1"], fontSize=18, spaceAfter=10)
    h2 = ParagraphStyle("h2", parent=styles["Heading2"], fontSize=13, spaceBefore=14, spaceAfter=6)
    body = styles["BodyText"]
    small = ParagraphStyle("small", parent=styles["BodyText"], fontSize=9, textColor=colors.grey)

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=18 * mm, bottomMargin=18 * mm)
    story = []

    story.append(Paragraph("PrepAIred — Session Report", h1))
    meta_bits = []
    if r.get("session_date"):
        meta_bits.append(f"Date: {r['session_date']}")
    if r.get("duration_minutes"):
        meta_bits.append(f"Duration: {r['duration_minutes']} min")
    if r.get("total_questions"):
        meta_bits.append(f"Questions: {r['total_questions']}")
    if meta_bits:
        story.append(Paragraph(" &nbsp;|&nbsp; ".join(meta_bits), small))
    story.append(Spacer(1, 10))

    score_rows = [["Metric", "Score"]]
    for label, key in [("Overall", "overall_score"), ("C Language", "c_score"), ("DSA", "dsa_score")]:
        val = r.get(key)
        score_rows.append([label, f"{round(val * 100)}%" if isinstance(val, (int, float)) else "—"])
    score_table = Table(score_rows, colWidths=[90 * mm, 40 * mm])
    score_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2937")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#d1d5db")),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f4f6")]),
    ]))
    story.append(score_table)

    def bullet_section(title: str, items: list):
        """Append a titled bullet list to `story`, or nothing if `items` is empty."""
        if not items:
            return
        story.append(Paragraph(title, h2))
        story.append(ListFlowable(
            [ListItem(Paragraph(str(it), body)) for it in items],
            bulletType="bullet",
        ))

    bullet_section("Strengths", r.get("strengths") or [])
    bullet_section("Gaps to address", r.get("missing_concepts") or [])
    bullet_section("Study recommendations", r.get("recommendations") or [])

    topic_scores = r.get("topic_scores") or {}
    if topic_scores:
        story.append(Paragraph("Topic breakdown", h2))
        rows = [["Topic", "Average score"]]
        for topic, score in topic_scores.items():
            rows.append([str(topic).replace("_", " "), f"{round(score * 100)}%" if isinstance(score, (int, float)) else "—"])
        t = Table(rows, colWidths=[90 * mm, 40 * mm])
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2937")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#d1d5db")),
            ("FONTSIZE", (0, 0), (-1, -1), 10),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f4f6")]),
        ]))
        story.append(t)

    questions = r.get("question_results") or []
    if questions:
        story.append(Paragraph("Question-by-question", h2))
        for i, q in enumerate(questions, 1):
            qscore = q.get("score")
            qpct = f"{round(qscore * 100)}%" if isinstance(qscore, (int, float)) else "—"
            story.append(Paragraph(
                f"<b>Q{i} ({qpct})</b> — {q.get('question_text', 'Question')}", body,
            ))
            if q.get("feedback"):
                story.append(Paragraph(q["feedback"], small))
            story.append(Spacer(1, 6))

    doc.build(story)
    return buf.getvalue()


@app.post("/api/transcribe")
async def transcribe_audio(
    audio: UploadFile = File(...),
    session_id: str = Form(""),
    browser_preview: str = Form("", alias="transcript"),
):
    """
    Authoritative Speech-to-Text endpoint.
    Processes the raw uploaded candidate audio through the server-side STT/acoustic pipeline.
    Browser speech recognition text is preserved strictly as a non-authoritative preview.
    """
    suffix = Path(audio.filename or "audio.wav").suffix or ".wav"
    fd, tmp_name = tempfile.mkstemp(prefix="audio_", suffix=suffix)
    tmp_path = Path(tmp_name)
    browser_preview = (browser_preview or "").strip()

    try:
        try:
            os.close(fd)
        except Exception:
            pass

        audio_bytes = await audio.read()
        tmp_path.write_bytes(audio_bytes)

        def _run_stt_pipeline():
            """Blocking STT + acoustic analysis; executed in a worker thread, off the event loop."""
            meta: dict = {}
            text = ""
            error = None
            # 1. Authoritative server STT pipeline from raw audio (waits, bounded, for audio init)
            if _ensure_audio_analysis_imports() and transcribe_and_align is not None:
                meta = transcribe_and_align(str(tmp_path))
                text = (meta.get("transcript", "") or "").strip()
                if not text:
                    error = f"STT produced no transcript (alignment_source={meta.get('alignment_source', 'unknown')})"
                    _audio_log.error("Authoritative STT unavailable: %s", error)
            else:
                error = _AUDIO_ERROR or f"audio stack not ready (state={_AUDIO_STATE})"
                _audio_log.error("Authoritative STT unavailable: %s", error)
                if LOGGING_READY:
                    try:
                        from logging_agent.stt_processor import STTProcessor
                        text = (STTProcessor().transcribe(str(tmp_path)) or "").strip()
                    except Exception:
                        pass
            analysis = None
            if text:
                # Reuse the transcription already computed above instead of transcribing again.
                analysis = _analyze_audio_confidence(str(tmp_path), text, session_id, transcription=meta or None)
            return text, meta, analysis, error

        server_transcript, transcription_meta, audio_analysis, stt_error = await run_in_threadpool(_run_stt_pipeline)

        # Strict STT validation: Never promote browser preview to authoritative evaluation transcript
        if server_transcript:
            stt_status = "success"
            transcript_source = transcription_meta.get("alignment_source", "whisperx")
        else:
            stt_status = "stt_unavailable"
            transcript_source = "unavailable"
            audio_analysis = None

        # Store latest audio analysis in session for FeedbackAgent & Orchestrator
        if session_id and session_id in SESSIONS and audio_analysis and not audio_analysis.get("error"):
            orch_obj = SESSIONS[session_id]
            if hasattr(orch_obj, "ingest_audio_analysis"):
                orch_obj.ingest_audio_analysis(audio_analysis, audio_analysis.get("confidence_score"))
            else:
                orch_obj["last_audio_analysis"] = audio_analysis
                conf = audio_analysis.get("confidence_score")
                if conf is not None:
                    orch_obj["last_confidence_score"] = float(conf)

        return {
            "transcript": server_transcript,
            "browser_preview_transcript": browser_preview,
            "stt_status": stt_status,
            "transcript_source": transcript_source,
            "alignment_source": transcription_meta.get("alignment_source", "unavailable"),
            "words": transcription_meta.get("words", []),
            "pauses": transcription_meta.get("pauses", []),
            "total_pause_time": transcription_meta.get("total_pause_time", 0.0),
            "total_speech_time": transcription_meta.get("total_speech_time", 0.0),
            "true_speaking_rate": transcription_meta.get("true_speaking_rate", 0.0),
            "session_id": session_id,
            "audio_analysis_ready": AUDIO_ANALYSIS_READY,
            "audio_init_status": _AUDIO_STATE,
            "stt_error": stt_error,
            "audio_analysis": audio_analysis,
        }


    except Exception as e:
        return {
            "transcript": f"[STT error: {e}]",
            "browser_preview_transcript": browser_preview,
            "stt_status": "error",
            "transcript_source": "unavailable",
            "alignment_source": "unavailable",
            "words": [],
            "pauses": [],
            "total_pause_time": 0.0,
            "total_speech_time": 0.0,
            "true_speaking_rate": 0.0,
            "session_id": session_id,
            "audio_analysis_ready": AUDIO_ANALYSIS_READY,
            "audio_analysis": None,
        }
    finally:
        tmp_path.unlink(missing_ok=True)


def _resolve_active_test_cases(sess, question_id: str = "") -> list:
    """Server-side lookup of the active question's test cases. Never trust
    client-supplied test results for scoring — callers must re-run the code
    against these test cases themselves."""
    if hasattr(sess, "_get_current_question"):
        curr_q = sess._get_current_question(question_id or None)
        if isinstance(curr_q, dict) and curr_q.get("test_cases"):
            return curr_q["test_cases"]
    return []


@app.post("/api/run_code")
async def run_code(req: RunCodeRequest):
    """Run C code in authoritative Docker sandbox.

    Shares the same bounded execution cache as the WS `code_submission` path (keyed on
    session+question+exact-source+test-suite-version), so the frontend's immediate-preview
    call here and its follow-up `code_submission` WS message for the same click don't pay
    for two separate Docker runs of identical code.
    """
    from agents.coding_executor.coding_executor import evaluate_c_submission

    test_cases = []
    question_id = ""
    # If session and question are active, try to fetch question test cases
    if req.session_id and req.session_id in SESSIONS:
        sess = SESSIONS[req.session_id]
        test_cases = _resolve_active_test_cases(sess)
        if hasattr(sess, "_get_current_question"):
            curr_q = sess._get_current_question(None)
            if isinstance(curr_q, dict):
                question_id = str(curr_q.get("id", ""))

    cache_key = _exec_cache_key(req.session_id, question_id, req.code, test_cases)
    result = _exec_cache_get(cache_key)
    if result is None:
        result = evaluate_c_submission(req.code, test_cases=test_cases)
        _exec_cache_put(cache_key, result)
    return result


class DiagnoseCodeRequest(BaseModel):
    code: str
    session_id: str = ""


# Phase 6: per-session rate limit for live diagnostics, independent of (defense in
# depth alongside) the frontend's own ~600-800ms debounce -- protects the backend
# even if a client's debounce is bypassed or buggy.
_DIAGNOSE_RATE_LIMIT_SEC = 0.3
_DIAGNOSE_LAST_CALL: Dict[str, float] = {}
_DIAGNOSE_LOCK = threading.Lock()


@app.post("/api/diagnose_code")
async def diagnose_code(req: DiagnoseCodeRequest):
    """Fast, execution-free C syntax check for live Monaco markers.

    Advisory only: this never runs the submitted code, never touches test cases,
    scores, attempts, or progression, and is completely separate from
    `/api/run_code`/the `code_submission` WS path -- final submission always goes
    through the full authoritative pipeline regardless of what this returns. Not
    cached (every keystroke-pause is a different source string, so a cache here
    would essentially never hit) and not routed through the execution cache used by
    the real submission path, to keep the two completely isolated.
    """
    key = req.session_id or "anonymous"
    now = time.time()
    with _DIAGNOSE_LOCK:
        last = _DIAGNOSE_LAST_CALL.get(key, 0.0)
        if now - last < _DIAGNOSE_RATE_LIMIT_SEC:
            raise HTTPException(429, "Too many diagnostic requests; slow down.")
        _DIAGNOSE_LAST_CALL[key] = now

    from agents.coding_executor.coding_executor import DockerCSandbox
    sandbox = DockerCSandbox()
    return await run_in_threadpool(sandbox.diagnose_syntax, req.code)


# ── Admin routes ─────────────────────────────────────────────────────────

def _admin_sessions_merged() -> list[dict]:
    """Merge persisted (SQLite) sessions with the current process's live in-memory
    sessions, so the admin view survives a backend restart instead of only reflecting
    sessions created since the process last started. In-memory data wins on id
    collision (it is richer -- live score/behaviour detail the `sessions` table does
    not persist); DB-only rows (from a prior process) are included with the subset of
    fields the schema actually stores, rather than being silently dropped."""
    merged: dict[str, dict] = {}
    try:
        from services.storage.database import list_sessions as _db_list_sessions
        for row in _db_list_sessions():
            sid = str(row.get("id") or "")
            if not sid:
                continue
            merged[sid] = {
                "id": sid,
                "candidate_id": row.get("candidate_id"),
                "candidate_name": row.get("candidate_name"),
                "candidate_email": row.get("candidate_email"),
                "college": row.get("college"),
                "year": row.get("year"),
                "overall_score": row.get("overall_score"),
                "c_score": None,
                "dsa_score": None,
                "topics": row.get("topics", []),
                "final_difficulty": None,
                "duration_minutes": row.get("duration_minutes"),
                "total_questions": row.get("num_questions"),
                "status": row.get("status", "unknown"),
                "created_at": row.get("created_at"),
                "strengths": [],
                "missing_concepts": [],
                "behaviour": None,
                "source": "persisted",
            }
    except Exception as exc:
        print(f"[ADMIN] Could not load persisted sessions: {exc}", flush=True)

    for sid in list(SESSIONS.keys()):
        s = _get_session_dict(sid)
        cand = CANDIDATES.get(s.get("candidate_id", ""), {})
        merged[sid] = {
            "id": sid,
            "candidate_id": s.get("candidate_id"),
            "candidate_name": cand.get("name"),
            "candidate_email": cand.get("email"),
            "college": cand.get("college"),
            "year": cand.get("year"),
            "overall_score": s.get("overall_score"),
            "c_score": s.get("c_score"),
            "dsa_score": s.get("dsa_score"),
            "topics": s.get("topics", []),
            "final_difficulty": s.get("current_difficulty"),
            "duration_minutes": s.get("duration_minutes"),
            "total_questions": s.get("num_questions"),
            "status": s.get("status", "unknown"),
            "created_at": s.get("created_at"),
            "strengths": s.get("strengths", []),
            "missing_concepts": s.get("missing_concepts", []),
            "behaviour": s.get("behaviour"),
            "source": "live",
        }
    return list(merged.values())


@app.get("/api/admin/sessions", dependencies=[Depends(require_admin_token)])
async def admin_sessions(filter: str = "all", sort: str = "date_desc"):
    """Admin view: all sessions (live + persisted, merged), sorted by date or score."""
    sessions_list = _admin_sessions_merged()

    # Sort
    reverse = "desc" in sort
    key = "created_at" if "date" in sort else "overall_score"
    sessions_list.sort(key=lambda x: (x.get(key) or ""), reverse=reverse)

    return {"sessions": sessions_list, "total": len(sessions_list)}


@app.get("/api/admin/stats", dependencies=[Depends(require_admin_token)])
async def admin_stats():
    """Admin dashboard aggregates: totals, average score/duration, active-today count, and pass rate."""
    all_s = _admin_sessions_merged()
    total = len(all_s)
    scores = [s.get("overall_score", 0) for s in all_s if s.get("overall_score") is not None]
    today = date.today().isoformat()
    active_today = sum(1 for s in all_s if (s.get("created_at") or "")[:10] == today)
    unique_cands = len(set(s.get("candidate_email") or s.get("id") for s in all_s))
    durations = [s.get("duration_minutes") or 0 for s in all_s]
    pass_rate = sum(1 for sc in scores if sc >= 0.6) / max(len(scores), 1)

    return {
        "total_sessions": total,
        "avg_score": sum(scores) / max(len(scores), 1),
        "active_today": active_today,
        "unique_candidates": unique_cands,
        "avg_duration_min": int(sum(durations) / max(len(durations), 1)),
        "pass_rate": pass_rate,
    }


@app.get("/api/admin/sessions/{session_id}", dependencies=[Depends(require_admin_token)])
async def admin_session_detail(session_id: str):
    """Full admin detail for one session: live state+report if still in memory, else the persisted record."""
    if session_id in SESSIONS:
        s = _get_session_dict(session_id)
        cand = CANDIDATES.get(s.get("candidate_id", ""), {})
        report = REPORTS.get(s.get("report_id", ""), {})
        return {**s, **report, "candidate_name": cand.get("name"), "candidate_email": cand.get("email"), "source": "live"}

    # Not in this process's live memory -- fall back to the persisted record (survives restart).
    try:
        from services.storage.database import list_sessions as _db_list_sessions
        for row in _db_list_sessions():
            if str(row.get("id")) == session_id:
                return {**row, "source": "persisted"}
    except Exception as exc:
        print(f"[ADMIN] Could not load persisted session {session_id}: {exc}", flush=True)

    raise HTTPException(404, "Session not found")


@app.get("/api/admin/candidates/{candidate_id}/sessions", dependencies=[Depends(require_admin_token)])
async def admin_candidate_sessions(candidate_id: str):
    """Aggregate, per-candidate view: every session (live or persisted) for one candidate,
    newest first, plus a lightweight score trend -- for the admin drill-down panel so a
    faculty/evaluator reviewing one candidate doesn't have to find each session individually
    in the flat admin table."""
    all_sessions = _admin_sessions_merged()
    matches = [
        s for s in all_sessions
        if (s.get("candidate_id") and s.get("candidate_id") == candidate_id)
        or (s.get("candidate_email") and s.get("candidate_email") == candidate_id)
    ]
    if not matches:
        raise HTTPException(404, "No sessions found for this candidate")

    matches.sort(key=lambda s: s.get("created_at") or "", reverse=True)
    scores = [s.get("overall_score") for s in matches if s.get("overall_score") is not None]
    candidate_name = next((s.get("candidate_name") for s in matches if s.get("candidate_name")), None)
    candidate_email = next((s.get("candidate_email") for s in matches if s.get("candidate_email")), candidate_id)

    return {
        "candidate_id": candidate_id,
        "candidate_name": candidate_name,
        "candidate_email": candidate_email,
        "total_sessions": len(matches),
        "avg_score": round(sum(scores) / len(scores), 3) if scores else None,
        "sessions": matches,
    }


# ── WebSocket Interview Handler ───────────────────────────────────────────

@app.websocket("/ws/interview/{session_id}")
async def interview_ws(websocket: WebSocket, session_id: str):
    """
    Thin dispatcher — delegates all logic to InterviewOrchestrator.

    Client → Server messages:
        start           : begin session
        voice_answer    : { transcript, question_id, attempts? }
        code_submission : { code, question_id, client_submission_id?, stdout, stderr, passed, tests_passed?, tests_total? }
        next_question   : move to next question after feedback
        request_hint    : { question_id }
        skip_question   : { question_id }
        end_session     : {}

    Server → Client messages:
        question        : { id, text, topic, difficulty, type, ... }
        feedback        : { final_score, justification, strong_points, ... }
        difficulty_update : { new_difficulty, reason, action }
        hint            : { text }
        session_end     : { report_id, overall_score }
        error           : { message }
    """
    await websocket.accept()

    if session_id not in SESSIONS:
        await websocket.send_json({"type": "error", "payload": {"message": "Session not found"}})
        await websocket.close()
        return

    orch: InterviewOrchestrator = SESSIONS[session_id]

    async def send(type_: str, payload: dict):
        """Send a `{type, payload}` WebSocket message, swallowing errors if the client has disconnected."""
        try:
            await websocket.send_json({"type": type_, "payload": payload})
        except Exception:
            pass

    async def send_milestones(events: list):
        """Push any newly-persisted milestone events (see
        InterviewOrchestrator._check_and_persist_new_milestones) -- the DB write
        already happened before this is called, satisfying "event persisted before
        celebration display". A client disconnect here just means the event is
        delivered again on the next finalizing action or on reconnect-replay
        (GET /api/sessions/{id}/milestones), never lost or re-created."""
        for event in events or []:
            await send("milestone", {
                "id": event.get("id"),
                "milestone_key": event.get("milestone_key"),
                "created_at": event.get("created_at"),
                "acknowledged_at": event.get("acknowledged_at"),
            })

    async def send_comprehensive_feedback_if_ready():
        """Push a comprehensive-feedback report the moment the background
        generation (InterviewOrchestrator._generate_comprehensive_feedback_background,
        scheduled from handle_next_question on second-follow-up completion)
        finishes. Non-blocking: this just checks an in-memory flag set by that
        background task, never waits on it. A client that reconnects before
        generation finishes retrieves the persisted result later via
        GET /api/sessions/{session_id}/comprehensive-feedback instead."""
        delivered = orch._check_and_deliver_comprehensive_feedback()
        if delivered:
            await send("comprehensive_feedback", delivered)

    async def dispatch_answer(result: dict):
        """Fan out an evaluated-answer result over the socket as feedback/hint/difficulty_update/session_end messages."""
        await send("feedback", result["feedback"])
        if result.get("hint"):
            await send("hint", {"text": result["hint"]})
        if result.get("difficulty_update"):
            await send("difficulty_update", result["difficulty_update"])
        await send_comprehensive_feedback_if_ready()
        if result.get("next_action") == "session_end":
            report = await orch.end()
            REPORTS[report["id"]] = report
            await send_milestones(report.get("new_milestone_events"))
            await send("session_end", {
                "report_id": report["id"],
                "overall_score": report.get("overall_score", 0.0),
            })

    try:
        async for raw in websocket.iter_text():
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await send("error", {"message": "Invalid JSON"})
                continue

            mtype = msg.get("type")
            payload = msg.get("payload", {})

            # Checked on every incoming message (cheap in-memory flag check) so a
            # comprehensive-feedback report that finished generating in the
            # background is delivered on whichever message the client happens to
            # send next, not only right after the triggering answer.
            await send_comprehensive_feedback_if_ready()

            if mtype == "start":
                result = await orch.start()
                if isinstance(result, dict) and result.get("type") == "session_end":
                    report = await orch.end()
                    REPORTS[report["id"]] = report
                    await send_milestones(report.get("new_milestone_events"))
                    await send("session_end", {
                        "report_id": report["id"],
                        "overall_score": report.get("overall_score", 0.0),
                    })
                else:
                    await send("question", result)

            elif mtype == "voice_answer":
                result = await orch.handle_voice_answer(
                    payload.get("transcript", ""),
                    payload.get("question_id", ""),
                    int(payload.get("attempts", 1)),
                )
                await dispatch_answer(result)

            elif mtype == "code_submission":
                from agents.coding_executor.coding_executor import evaluate_c_submission

                submitted_code = payload.get("code", "")
                submitted_qid = payload.get("question_id", "")
                client_submission_id = str(payload.get("client_submission_id", ""))
                # Never trust client-supplied passed/tests_passed/tests_total: re-run
                # the code server-side against the active question's real test cases.
                test_cases = _resolve_active_test_cases(orch, submitted_qid)
                cache_key = _exec_cache_key(session_id, submitted_qid, submitted_code, test_cases)
                sandbox_result = _exec_cache_get(cache_key)
                if sandbox_result is None:
                    sandbox_result = evaluate_c_submission(submitted_code, test_cases=test_cases)
                    _exec_cache_put(cache_key, sandbox_result)
                result = await orch.handle_code_submission(
                    submitted_code,
                    submitted_qid,
                    bool(sandbox_result.get("passed", False)),
                    int(sandbox_result.get("tests_passed", 0)),
                    int(sandbox_result.get("tests_total", 0)),
                    "",
                    sandbox_result.get("compiler_output", ""),
                    status=str(sandbox_result.get("status", "")),
                    client_submission_id=client_submission_id,
                    test_results=sandbox_result.get("test_results", []),
                )
                if result.get("type") == "error":
                    await send("error", {"message": result.get("message", "Submission rejected")})
                else:
                    await dispatch_answer(result)

            elif mtype == "next_question":
                res = await orch.handle_next_question()
                await send_milestones(res.get("milestone_events"))
                await send_comprehensive_feedback_if_ready()
                if res.get("type") == "session_end":
                    report = await orch.end()
                    REPORTS[report["id"]] = report
                    await send_milestones(report.get("new_milestone_events"))
                    await send("session_end", {
                        "report_id": report["id"],
                        "overall_score": report.get("overall_score", 0.0),
                    })
                else:
                    await send("question", res.get("payload", res))

            elif mtype in ("retry_question", "retry"):
                res = await orch.handle_retry(payload.get("question_id", ""))
                if res.get("type") == "retry_ready":
                    await send("question", res.get("payload", res))
                else:
                    await send("error", {"message": res.get("message", "Retry failed")})

            elif mtype == "request_hint":
                res = await orch.request_hint(payload.get("question_id", ""))
                if res.get("status") == "error":
                    await send("error", {"message": res.get("text", "Hint unavailable")})
                else:
                    await send("hint", {"text": res.get("text", "")})

            elif mtype == "skip_question":



                res = await orch.skip_question(payload.get("question_id", ""))
                if res.get("type") == "session_end":
                    report = await orch.end()
                    REPORTS[report["id"]] = report
                    await send_milestones(report.get("new_milestone_events"))
                    await send("session_end", {
                        "report_id": report["id"],
                        "overall_score": report.get("overall_score", 0.0),
                    })
                else:
                    await send("question", res.get("payload", res))

            elif mtype == "end_session":
                report = await orch.end()
                REPORTS[report["id"]] = report
                await send_milestones(report.get("new_milestone_events"))
                await send("session_end", {
                    "report_id": report["id"],
                    "overall_score": report.get("overall_score", 0.0),
                })
                break

    except WebSocketDisconnect:
        orch.mark_abandoned()
        print(f"[WS] Client disconnected: {session_id}")
    except Exception as e:
        orch.mark_error()
        print(f"[WS] Error in session {session_id}: {e}")


# ─── Dead code removed (PR 2): _STATIC_HINTS, _async_hint, _generate_report,
# _make_recommendations now live in orchestrator_agent/interview_orchestrator.py


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
