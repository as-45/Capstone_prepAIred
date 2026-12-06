"""
analytics.py — Read-only learner analytics built from stored interview attempts.

Everything here is derived from rows already written by the interview flow
(`sessions` and `question_attempts`) plus the question bank. Nothing is stored,
estimated by a model, or invented:

* Scores are the evaluator's validated scores (`validated_score`).
* Bands reuse the evaluator's existing grade boundaries (>= 0.60 Good, >= 0.40 Average;
  see services/storage/best_answer.py). No new thresholds are introduced for scoring.
* Concept statistics count how often a concept text was reported as covered, missing, or
  incorrect by the evaluator. They are *measured counts*; every classification carries the
  number of observations it rests on and is flagged `low_data` when that number is small.
* Streaks and weekly counts use the attempt timestamps shifted by the client's UTC offset.

Public functions return plain dicts that FastAPI can serialize directly.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from services.storage.database import get_connection

GOOD_FLOOR = 0.60       # evaluator grade "Good" boundary
AVERAGE_FLOOR = 0.40    # evaluator grade "Average" boundary
MIN_OBS_FOR_CLASS = 2   # a concept/topic needs at least this many observations to be classified
LOW_DATA_BELOW = 3      # fewer observations than this are flagged low_data
DECLINE_MIN_ATTEMPTS = 4
DECLINE_DROP = 0.10


# ── helpers ──────────────────────────────────────────────────────────────────

def _parse_ts(value: Any) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp string into a timezone-aware datetime.

    Args:
        value (Any): Timestamp value (typically a string); anything falsy
            or unparseable yields None.

    Returns:
        Optional[datetime]: The parsed datetime (assumed UTC if the string
            carried no timezone), or None.
    """
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def _loads(value: Any, default: Any) -> Any:
    """Parse a JSON-encoded column value, tolerating already-decoded or empty input.

    Args:
        value (Any): A JSON string, an already-parsed list/dict, None, or
            "".
        default (Any): Value to return if `value` is empty or unparseable.

    Returns:
        Any: The parsed value, `value` itself if already a list/dict, or
            `default`.
    """
    if value is None or value == "":
        return default
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def band_for(score: Optional[float]) -> str:
    """Classify a score into the evaluator's existing grade bands.

    Args:
        score (Optional[float]): Average/validated score in [0, 1], or
            None.

    Returns:
        str: "strong" (>= GOOD_FLOOR), "developing" (>= AVERAGE_FLOOR),
            "needs_work", or "unknown" if `score` is None.
    """
    if score is None:
        return "unknown"
    if score >= GOOD_FLOOR:
        return "strong"
    if score >= AVERAGE_FLOOR:
        return "developing"
    return "needs_work"


def pretty_topic(topic: str) -> str:
    """Format a raw topic key for display.

    Args:
        topic (str): Raw topic key (e.g. "dynamic_programming").

    Returns:
        str: Underscore-free, trimmed display label (defaults to
            "General" if `topic` is falsy).
    """
    return str(topic or "General").replace("_", " ").strip()


def _norm(text: Any) -> str:
    """Normalize text for case/whitespace-insensitive comparison and grouping.

    Args:
        text (Any): Value to normalize (coerced to str).

    Returns:
        str: Lowercased text with runs of whitespace collapsed to single
            spaces.
    """
    return " ".join(str(text or "").lower().split())


def _mean(values: List[float]) -> Optional[float]:
    """Compute the mean of a list of numbers, rounded to 4 decimals.

    Args:
        values (List[float]): Values to average.

    Returns:
        Optional[float]: The rounded mean, or None if `values` is empty.
    """
    return round(sum(values) / len(values), 4) if values else None


def _load_attempts(candidate_id: str, db_path: Optional[Path | str]) -> List[Dict[str, Any]]:
    """Load and decode all attempts for a candidate, oldest first.

    Args:
        candidate_id (str): Candidate ID.
        db_path (Optional[Path | str]): Database file path override.

    Returns:
        List[Dict[str, Any]]: Attempt rows with JSON concept columns
            parsed, plus derived `score` (float or None) and `ts` (parsed
            datetime or None) fields. Also includes `is_best` and parsed
            `feedback_json` (needed to recompute the credit allocation --
            see `_compute_credits_for_session` -- without a second query).
    """
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, session_id, question_id, attempt_number, attempt_type, parent_question_id,
                   answer_type, transcript, code_submitted, validated_score, covered_concepts,
                   missing_concepts, incorrect_claims, weakest_gap, is_best, feedback_json, created_at
            FROM question_attempts
            WHERE candidate_id = ?
            ORDER BY created_at ASC, id ASC;
            """,
            (str(candidate_id),),
        ).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d["covered_concepts"] = _loads(d.get("covered_concepts"), [])
        d["missing_concepts"] = _loads(d.get("missing_concepts"), [])
        d["incorrect_claims"] = _loads(d.get("incorrect_claims"), [])
        d["feedback_json"] = _loads(d.get("feedback_json"), {})
        d["is_best"] = bool(d.get("is_best"))
        d["score"] = float(d["validated_score"]) if d.get("validated_score") is not None else None
        d["ts"] = _parse_ts(d.get("created_at"))
        out.append(d)
    return out


# ── Credit allocation (aggregate, dashboard-level) ──────────────────────────
# Mirrors agents/orchestrator/interview_orchestrator.py's `_compute_credits`/
# `_is_authoritatively_correct` exactly (same fixed 5/3/1.5/0 scale, same
# correctness signals), but recomputed here from persisted DB rows across a
# candidate's full history, since credits are never written to SQL directly --
# only ever computed in-memory for one session's live report. Per-session
# chaining is required (not a single pass over all attempts) because
# question_ids repeat across different sessions drawn from the same bank; a
# root walked across session boundaries would silently merge unrelated chains.
_CREDIT_BY_ATTEMPT_INDEX = (5.0, 3.0, 1.5)
_MAX_FIRST_ATTEMPT_CREDIT = 5.0


def _is_authoritatively_correct_row(row: Dict[str, Any]) -> bool:
    """Same correctness signal as the orchestrator's in-memory version: the
    sandbox's own accepted/passed verdict for coding, or the evaluator's
    existing strong-answer criterion for verbal (score>=0.85, no missing
    concepts, no misconceptions, no weakest gap)."""
    if row.get("answer_type") == "code":
        fb = row.get("feedback_json") or {}
        return fb.get("status") == "accepted" or bool(fb.get("passed"))
    score = row.get("score")
    if score is None:
        return False
    weakest_gap = row.get("weakest_gap")
    has_gap = bool(weakest_gap and "none" not in str(weakest_gap).strip().lower() and str(weakest_gap).strip())
    return score >= 0.85 and not row.get("missing_concepts") and not row.get("incorrect_claims") and not has_gap


def _dedupe_retries(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """One finalized row per question_id: the `is_best` winner if any attempt
    for that question is marked best (retries of a primary question), else
    the most recent attempt (covers follow-ups, which are never retried, and
    primary questions where every attempt was ineligible to be "best")."""
    by_qid: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_qid[row["question_id"]].append(row)
    finalized: Dict[str, Dict[str, Any]] = {}
    for qid, qrows in by_qid.items():
        best = [r for r in qrows if r.get("is_best")]
        finalized[qid] = best[-1] if best else qrows[-1]
    return finalized


def _compute_credits_for_session(session_attempts: List[Dict[str, Any]]) -> Tuple[float, float]:
    """(total_earned, max_possible_first_attempt) for one session's attempts,
    on the fixed 5/3/1.5/0 scale. `session_attempts` must all share one
    `session_id` (the caller groups by session before calling this)."""
    finalized = _dedupe_retries(session_attempts)

    # Chain order follows first-appearance order in the chronologically-sorted
    # input (_load_attempts already orders ASC by created_at), so a follow-up
    # is always processed after the root/parent it points to.
    seen_order: List[str] = []
    seen_set: set = set()
    for row in session_attempts:
        qid = row["question_id"]
        if qid not in seen_set:
            seen_set.add(qid)
            seen_order.append(qid)

    root_of: Dict[str, str] = {}
    chains: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    main_ids: List[str] = []
    for qid in seen_order:
        row = finalized[qid]
        parent = row.get("parent_question_id")
        root = root_of.get(parent, parent) if parent else qid
        root_of[qid] = root
        chains[root].append(row)
        if root == qid:
            main_ids.append(qid)

    total_earned = 0.0
    for root in main_ids:
        chain = chains.get(root, [])
        credit = 0.0
        for idx, row in enumerate(chain[: len(_CREDIT_BY_ATTEMPT_INDEX)]):
            if _is_authoritatively_correct_row(row):
                credit = _CREDIT_BY_ATTEMPT_INDEX[idx]
                break
        total_earned += credit

    max_possible = _MAX_FIRST_ATTEMPT_CREDIT * len(main_ids)
    return total_earned, max_possible


def _compute_credits_totals(attempts: List[Dict[str, Any]]) -> Tuple[float, float]:
    """(total_earned, max_possible_first_attempt) across every session in
    `attempts` (a candidate's full attempt history)."""
    by_session: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in attempts:
        by_session[row["session_id"]].append(row)
    earned_sum = 0.0
    max_sum = 0.0
    for session_rows in by_session.values():
        e, m = _compute_credits_for_session(session_rows)
        earned_sum += e
        max_sum += m
    return round(earned_sum, 2), round(max_sum, 2)


# ── Session-wise credit level (dashboard) ───────────────────────────────────
# The level is relative to what the session could have earned: its maximum is
# 5 credits x the number of questions the candidate selected for that session,
# so the thresholds scale with every session instead of being fixed numbers.
# Shares of the session maximum at which each level starts:
CREDIT_LEVEL_BANDS: Tuple[Tuple[str, float], ...] = (("Beginner", 0.0), ("Medium", 0.40), ("Pro", 0.75))


def _session_max_credits(selected_questions: Any, main_questions_asked: float) -> float:
    """5 credits per question selected for the session. Falls back to the number
    of main questions actually asked when the selected count is not stored."""
    try:
        n = int(selected_questions or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return float(main_questions_asked)
    return _MAX_FIRST_ATTEMPT_CREDIT * n


def credit_level(earned: float, max_credits: float) -> Dict[str, Any]:
    """Beginner / Medium / Pro for `earned` out of `max_credits`, with the
    thresholds (in credits) derived from this session's maximum."""
    thresholds = [{"level": name, "min_credits": round(share * max_credits, 2), "min_share": share}
                  for name, share in CREDIT_LEVEL_BANDS]
    if max_credits <= 0:
        return {"level": None, "thresholds": thresholds}
    level = CREDIT_LEVEL_BANDS[0][0]
    for t in thresholds:
        if earned >= t["min_credits"]:
            level = t["level"]
    return {"level": level, "thresholds": thresholds}


def _topic_set(session: Dict[str, Any]) -> List[str]:
    """Order-insensitive set of every topic selected for a session."""
    return sorted(set(list(session.get("c_topics") or []) + list(session.get("dsa_topics") or [])))


def _load_sessions(candidate_id: str, db_path: Optional[Path | str]) -> List[Dict[str, Any]]:
    """Load and decode all sessions for a candidate, oldest first.

    Args:
        candidate_id (str): Candidate ID.
        db_path (Optional[Path | str]): Database file path override.

    Returns:
        List[Dict[str, Any]]: Session rows with `c_topics`/`dsa_topics`
            parsed from JSON and a derived `ts` (parsed datetime or None).
    """
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, interview_mode, c_topics, dsa_topics, duration_minutes, num_questions,
                   start_difficulty, status, overall_score, created_at, completed_at
            FROM sessions WHERE candidate_id = ? ORDER BY created_at ASC;
            """,
            (str(candidate_id),),
        ).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d["c_topics"] = _loads(d.get("c_topics"), [])
        d["dsa_topics"] = _loads(d.get("dsa_topics"), [])
        d["ts"] = _parse_ts(d.get("created_at"))
        out.append(d)
    return out


def _question_info(qlookup: Dict[str, dict], qid: str, parent: str = "") -> Dict[str, Any]:
    """Look up display metadata for a question, falling back to its parent question.

    Args:
        qlookup (Dict[str, dict]): Question bank indexed by question ID.
        qid (str): Question ID to look up.
        parent (str): Parent question ID to fall back to (used for
            follow-up attempts) if `qid` isn't found (default "").

    Returns:
        Dict[str, Any]: `id`, `text`, `topic` (defaults to "general"),
            `difficulty` (int or None), `type`, and `known` (bool, whether
            either ID was found in `qlookup`).
    """
    q = qlookup.get(str(qid)) or (qlookup.get(str(parent)) if parent else None) or {}
    return {
        "id": str(q.get("id") or qid),
        "text": str(q.get("text") or ""),
        "topic": str(q.get("topic") or "general"),
        "difficulty": int(q.get("difficulty") or 0) or None,
        "type": str(q.get("type") or ""),
        "known": bool(q),
    }


def _local_date(ts: Optional[datetime], tz_offset_minutes: int):
    """Convert a UTC timestamp to the client's local calendar date.

    Args:
        ts (Optional[datetime]): UTC timestamp, or None.
        tz_offset_minutes (int): Client's UTC offset in minutes.

    Returns:
        date | None: The local date, or None if `ts` is None.
    """
    if ts is None:
        return None
    return (ts + timedelta(minutes=tz_offset_minutes)).date()


def _streak(days: Iterable, today) -> Tuple[int, int]:
    """Compute the current and longest daily-activity streaks.

    Args:
        days (Iterable): Dates with recorded activity.
        today: Reference date; the current streak counts back from today
            (or yesterday, if nothing happened today yet).

    Returns:
        Tuple[int, int]: `(current_streak, longest_streak)`, both in days;
            `(0, 0)` if `days` is empty.
    """
    day_set = set(days)
    if not day_set:
        return 0, 0
    ordered = sorted(day_set)
    longest = run = 1
    for prev, cur in zip(ordered, ordered[1:]):
        run = run + 1 if (cur - prev).days == 1 else 1
        longest = max(longest, run)
    # current streak counts back from today, or from yesterday if nothing yet today
    anchor = today if today in day_set else (today - timedelta(days=1))
    current = 0
    d = anchor
    while d in day_set:
        current += 1
        d -= timedelta(days=1)
    return current, longest


# ── core aggregations ────────────────────────────────────────────────────────

def _topic_stats(primary: List[Dict[str, Any]], qlookup: Dict[str, dict]) -> List[Dict[str, Any]]:
    """Aggregate per-topic score statistics and trend from primary attempts.

    Args:
        primary (List[Dict[str, Any]]): Primary-attempt rows (from
            `_load_attempts`).
        qlookup (Dict[str, dict]): Question bank indexed by question ID.

    Returns:
        List[Dict[str, Any]]: One entry per topic with `topic`, `label`,
            `attempts`, `questions` (distinct count), `avg_score`,
            `best_score`, `last_score`, `last_at`, `band`, `low_data`
            (bool), and (if `attempts >= DECLINE_MIN_ATTEMPTS`) `trend`
            ("improving"/"declining"/"stable") and `trend_delta` — sorted
            weakest average first.
    """
    by_topic: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for a in primary:
        if a["score"] is None:
            continue
        info = _question_info(qlookup, a["question_id"], a.get("parent_question_id") or "")
        by_topic[info["topic"]].append(a)
    stats = []
    for topic, items in by_topic.items():
        scores = [a["score"] for a in items]
        avg = _mean(scores)
        entry = {
            "topic": topic,
            "label": pretty_topic(topic),
            "attempts": len(items),
            "questions": len({a["question_id"] for a in items}),
            "avg_score": avg,
            "best_score": round(max(scores), 4),
            "last_score": round(scores[-1], 4),
            "last_at": items[-1]["created_at"],
            "band": band_for(avg),
            "low_data": len(items) < LOW_DATA_BELOW,
            "trend": "insufficient_data",
        }
        if len(items) >= DECLINE_MIN_ATTEMPTS:
            half = len(scores) // 2
            earlier, recent = _mean(scores[:half]), _mean(scores[half:])
            delta = round(recent - earlier, 4)
            entry["trend_delta"] = delta
            entry["trend"] = "declining" if delta <= -DECLINE_DROP else ("improving" if delta >= DECLINE_DROP else "stable")
        stats.append(entry)
    stats.sort(key=lambda t: (t["avg_score"] if t["avg_score"] is not None else 1.0))
    return stats


def _session_rows(sessions: List[Dict[str, Any]], attempts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Build a display row per session, joined with its scored primary attempts.

    Args:
        sessions (List[Dict[str, Any]]): Session rows (from
            `_load_sessions`).
        attempts (List[Dict[str, Any]]): Attempt rows (from
            `_load_attempts`).

    Returns:
        List[Dict[str, Any]]: One row per session: `id`, `created_at`,
            `mode`, `status`, `topics` (combined c/dsa topics),
            `planned_questions`, `answered`, `avg_score`,
            `stored_overall_score`, `has_activity` (bool).
    """
    per_session: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for a in attempts:
        if a["attempt_type"] == "primary" and a["score"] is not None:
            per_session[a["session_id"]].append(a)
    rows = []
    for s in sessions:
        items = per_session.get(s["id"], [])
        scores = [a["score"] for a in items]
        rows.append({
            "id": s["id"],
            "created_at": s["created_at"],
            "mode": s["interview_mode"],
            "status": s["status"],
            "topics": list(s["c_topics"]) + list(s["dsa_topics"]),
            "planned_questions": s["num_questions"],
            "answered": len(items),
            "avg_score": _mean(scores),
            "stored_overall_score": s["overall_score"],
            "has_activity": bool(items),
        })
    return rows


def _next_steps(topic_stats: List[Dict[str, Any]], weak: Dict[str, Any], retry_candidates: List[Dict[str, Any]],
                has_history: bool) -> List[Dict[str, Any]]:
    """Recommend up to 3 next actions for the candidate's dashboard.

    Args:
        topic_stats (List[Dict[str, Any]]): Per-topic stats (from
            `_topic_stats`).
        weak (Dict[str, Any]): Weakness-map result (from
            `build_weakness_map`); its `revise_first` list is consulted.
        retry_candidates (List[Dict[str, Any]]): Questions attempted more
            than once (from `_comparable`).
        has_history (bool): Whether the candidate has any attempts at all.

    Returns:
        List[Dict[str, Any]]: Up to 3 step dicts (`kind`, `title`,
            `detail`, plus kind-specific fields), prioritized: a
            first-session prompt if no history, else a weak-topic
            suggestion, a most-missed-concept review, a retry suggestion,
            or a generic "keep practicing" fallback.
    """
    steps: List[Dict[str, Any]] = []
    if not has_history:
        steps.append({"kind": "start", "title": "Complete your first practice session",
                      "detail": "Your dashboard fills in after you answer a few questions."})
        return steps
    needs = [t for t in topic_stats if t["band"] == "needs_work" and t["attempts"] >= MIN_OBS_FOR_CLASS]
    if needs:
        t = needs[0]
        steps.append({"kind": "practice_topics", "title": f"Practice {t['label']}",
                      "detail": f"Average {round(t['avg_score'] * 100)}% over {t['attempts']} attempts.",
                      "topics": [t["topic"]]})
    if weak["revise_first"]:
        c = weak["revise_first"][0]
        steps.append({"kind": "weakness_map", "title": "Review your most-missed concept",
                      "detail": f"“{c['concept'][:90]}” was missed in {c['missing'] + c['incorrect']} of {c['observations']} observations."})
    if retry_candidates:
        r = retry_candidates[0]
        steps.append({"kind": "compare", "question_id": r["question_id"], "title": "Retry a question you have already attempted",
                      "detail": f"Best so far {round(r['best_score'] * 100)}% on “{r['text'][:80]}”."})
    if not steps:
        steps.append({"kind": "start", "title": "Keep practicing",
                      "detail": "No clear weak area yet. Try a new mix of topics."})
    return steps[:3]


def _comparable(primary_all: List[Dict[str, Any]], qlookup: Dict[str, dict]) -> List[Dict[str, Any]]:
    """Find questions attempted more than once and summarize score progress.

    Args:
        primary_all (List[Dict[str, Any]]): All primary-attempt rows.
        qlookup (Dict[str, dict]): Question bank indexed by question ID.

    Returns:
        List[Dict[str, Any]]: One entry per question with >= 2 scored
            attempts: `question_id`, `text`, `topic`, `attempts`,
            `first_score`, `latest_score`, `best_score`, `delta`
            (latest - first) — sorted by most attempts, then lowest latest
            score first.
    """
    by_q: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for a in primary_all:
        if a["score"] is not None:
            by_q[a["question_id"]].append(a)
    out = []
    for qid, items in by_q.items():
        if len(items) < 2:
            continue
        info = _question_info(qlookup, qid)
        scores = [a["score"] for a in items]
        out.append({
            "question_id": qid, "text": info["text"], "topic": info["topic"], "attempts": len(items),
            "first_score": round(scores[0], 4), "latest_score": round(scores[-1], 4),
            "best_score": round(max(scores), 4), "delta": round(scores[-1] - scores[0], 4),
        })
    out.sort(key=lambda r: (-r["attempts"], r["latest_score"]))
    return out


def build_weakness_map(candidate_id: str, qlookup: Dict[str, dict], db_path: Optional[Path | str] = None,
                       attempts: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Build the candidate's concept-level weakness map from their verbal attempts.

    Classifies each distinct concept text (normalized) as "strong"
    (covered >= 80% of the time), "frequently_missed" (<= 34%), "partial",
    or "not_enough_data" (fewer than `MIN_OBS_FOR_CLASS` observations), and
    separately tracks repeated misconceptions (incorrect claims). Code
    attempts are excluded, since their "concepts" are test results, not
    conceptual coverage.

    Args:
        candidate_id (str): Candidate ID.
        qlookup (Dict[str, dict]): Question bank indexed by question ID.
        db_path (Optional[Path | str]): Database file path override.
        attempts (Optional[List[Dict[str, Any]]]): Pre-loaded attempts, to
            avoid a redundant DB read when the caller already has them.

    Returns:
        Dict[str, Any]: `candidate_id`, `summary` (counts by
            classification plus `repeated_misconceptions`,
            `verbal_attempts_used`, `code_attempts_excluded`), `concepts`
            (up to 150, each with classification, coverage rate, related
            questions, and an optional revision card), `misconceptions`
            (up to 30), `declining_topics`, `topic_stats`, `revise_first`
            (top 5 frequently-missed concepts), and `notes`.
    """
    attempts = attempts if attempts is not None else _load_attempts(candidate_id, db_path)
    verbal = [a for a in attempts if a["answer_type"] != "code"]
    stats: Dict[str, Dict[str, Any]] = {}
    mis: Dict[str, Dict[str, Any]] = {}

    def entry(store, key, display):
        """Get-or-create one concept/misconception accumulator entry.

        Args:
            store (dict): `stats` or `mis`, keyed by normalized concept
                text.
            key (str): Normalized concept text.
            display (str): Original (non-normalized) display text, counted
                in the entry's `texts` tally for later display.

        Returns:
            dict: The (possibly newly created) accumulator entry.
        """
        e = store.get(key)
        if e is None:
            e = {"concept": display, "covered": 0, "missing": 0, "incorrect": 0, "recent": [],
                 "questions": Counter(), "last_seen": None, "texts": Counter()}
            store[key] = e
        e["texts"][display] += 1
        return e

    for a in verbal:
        qid = a.get("parent_question_id") or a["question_id"]
        for kind, items in (("covered", a["covered_concepts"]), ("missing", a["missing_concepts"])):
            for text in items:
                if not str(text).strip():
                    continue
                e = entry(stats, _norm(text), str(text).strip())
                e[kind] += 1
                e["recent"].append("c" if kind == "covered" else "m")
                e["questions"][qid] += 1
                e["last_seen"] = a["created_at"]
        for text in a["incorrect_claims"]:
            if not str(text).strip():
                continue
            e = entry(mis, _norm(text), str(text).strip())
            e["incorrect"] += 1
            e["questions"][qid] += 1
            e["last_seen"] = a["created_at"]

    concepts: List[Dict[str, Any]] = []
    for key, e in stats.items():
        obs = e["covered"] + e["missing"]
        rate = e["covered"] / obs if obs else None
        if obs < MIN_OBS_FOR_CLASS:
            cls = "not_enough_data"
        elif rate >= 0.80:
            cls = "strong"
        elif rate <= 0.34:
            cls = "frequently_missed"
        else:
            cls = "partial"
        top_q = [q for q, _ in e["questions"].most_common(4)]
        related = []
        for qid in top_q:
            info = _question_info(qlookup, qid)
            q_scores = [a["score"] for a in attempts if (a.get("parent_question_id") or a["question_id"]) == qid
                        and a["attempt_type"] == "primary" and a["score"] is not None]
            related.append({"question_id": qid, "text": info["text"], "topic": info["topic"],
                            "difficulty": info["difficulty"], "attempts": len(q_scores),
                            "best_score": round(max(q_scores), 4) if q_scores else None})
        primary_q = related[0] if related else None
        q_full = qlookup.get(str(primary_q["question_id"])) if primary_q else None
        card = None
        if q_full and cls in ("frequently_missed", "partial"):
            reference = str(q_full.get("reference_answer") or "").strip()
            mistakes = [str(m) for m in (q_full.get("common_mistakes") or []) if str(m).strip()][:3]
            card = {
                "concept": e["texts"].most_common(1)[0][0],
                "recall_prompt": q_full.get("text", ""),
                "reference": reference[:480],
                "common_mistakes": mistakes,
                "source": "question rubric",
                "question_id": primary_q["question_id"],
            }
        concepts.append({
            "key": key,
            "concept": e["texts"].most_common(1)[0][0],
            "classification": cls,
            "covered": e["covered"], "missing": e["missing"], "incorrect": 0,
            "observations": obs,
            "coverage_rate": round(rate, 3) if rate is not None else None,
            "low_data": obs < LOW_DATA_BELOW,
            "recent": e["recent"][-6:],
            "last_seen": e["last_seen"],
            "topic": related[0]["topic"] if related else "general",
            "related_questions": related,
            "revision_card": card,
        })
    concepts.sort(key=lambda c: (c["classification"] != "frequently_missed", -(c["missing"]), c["concept"]))

    misconceptions = []
    for key, e in mis.items():
        qid = e["questions"].most_common(1)[0][0] if e["questions"] else ""
        info = _question_info(qlookup, qid) if qid else {"topic": "general", "text": ""}
        misconceptions.append({"claim": e["concept"], "times": e["incorrect"], "last_seen": e["last_seen"],
                               "topic": info["topic"], "question_id": qid, "question_text": info["text"]})
    misconceptions.sort(key=lambda m: (-m["times"], m["claim"]))

    primary = [a for a in attempts if a["attempt_type"] == "primary"]
    topic_stats = _topic_stats(primary, qlookup)
    declining = [t for t in topic_stats if t["trend"] == "declining"]
    revise_first = [c for c in concepts if c["classification"] == "frequently_missed"][:5]
    counts = Counter(c["classification"] for c in concepts)
    return {
        "candidate_id": candidate_id,
        "summary": {
            "concepts_tracked": len(concepts),
            "strong": counts.get("strong", 0),
            "partial": counts.get("partial", 0),
            "frequently_missed": counts.get("frequently_missed", 0),
            "not_enough_data": counts.get("not_enough_data", 0),
            "repeated_misconceptions": sum(1 for m in misconceptions if m["times"] >= 2),
            "verbal_attempts_used": len(verbal),
            "code_attempts_excluded": len([a for a in attempts if a["answer_type"] == "code"]),
        },
        "concepts": concepts[:150],
        "misconceptions": misconceptions[:30],
        "declining_topics": declining,
        "topic_stats": topic_stats,
        "revise_first": revise_first,
        "notes": [
            "Counts come from the evaluator's covered / missing concept lists for your spoken answers.",
            f"A concept is classified only after {MIN_OBS_FOR_CLASS}+ observations; fewer than {LOW_DATA_BELOW} is flagged as low data.",
            "Code answers are excluded because their stored 'concepts' are test results, not conceptual coverage.",
        ],
    }


def build_dashboard(candidate_id: str, qlookup: Dict[str, dict], db_path: Optional[Path | str] = None,
                    tz_offset_minutes: int = 0, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Build the candidate's full dashboard summary.

    Args:
        candidate_id (str): Candidate ID.
        qlookup (Dict[str, dict]): Question bank indexed by question ID.
        db_path (Optional[Path | str]): Database file path override.
        tz_offset_minutes (int): Client's UTC offset in minutes, for
            streak/week-window calculations (default 0).
        now (Optional[datetime]): Reference "now" timestamp; defaults to
            the current UTC time.

    Returns:
        Dict[str, Any]: `candidate_id`, `generated_at`, `has_history`,
            `totals` (attempt/session counts, avg/best score),
            `streak` (current/longest days, last active date), `week`
            (this week's activity), `activity_calendar` (real per-day
            attempt counts over the trailing 70 days, for a GitHub-style
            calendar), `score_trend` (per active session), `credit_trend`
            (credits earned per active session, same 5/3/1.5/0 chain scale
            as `totals.credits_earned`, plus the session's topic set and its
            session-wise maximum of 5 x questions selected),
            `last_session_credits` (credits of the most recent answered
            session with its Beginner/Medium/Pro level; 0 for a new candidate),
            `recent_vs_earlier` (score comparison across session windows,
            if enough sessions), `topics` (from `_topic_stats`),
            `difficulty` (score by difficulty level), `recent_sessions`
            (last 8), `weakness_summary`/`revise_first`/
            `declining_topics` (from `build_weakness_map`),
            `comparable_questions` (from `_comparable`), `next_steps`,
            `last_session_config`, and `notes`.
    """
    attempts = _load_attempts(candidate_id, db_path)
    sessions = _load_sessions(candidate_id, db_path)
    now = now or datetime.now(UTC)
    today = _local_date(now, tz_offset_minutes)

    primary = [a for a in attempts if a["attempt_type"] == "primary"]
    scored_primary = [a for a in primary if a["score"] is not None]
    session_rows = _session_rows(sessions, attempts)
    active_sessions = [s for s in session_rows if s["has_activity"]]
    trend = [{"session_id": s["id"], "date": s["created_at"], "avg_score": s["avg_score"], "answered": s["answered"]}
             for s in active_sessions]

    # Per-session credit trend: same fixed 5/3/1.5/0 chain logic as
    # `_compute_credits_totals`, just grouped per session instead of summed,
    # so the dashboard can chart credits earned alongside the score trend.
    attempts_by_session: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for a in attempts:
        attempts_by_session[a["session_id"]].append(a)
    sessions_by_id = {s["id"]: s for s in sessions}
    credit_trend = []
    for s in active_sessions:
        earned, max_possible = _compute_credits_for_session(attempts_by_session.get(s["id"], []))
        raw = sessions_by_id.get(s["id"], {})
        topics = _topic_set(raw)
        session_max = _session_max_credits(raw.get("num_questions"), max_possible)
        credit_trend.append({
            "session_id": s["id"], "date": s["created_at"],
            "credits_earned": round(earned, 2), "max_possible_credits": round(max_possible, 2),
            # Session-wise maximum: 5 x questions selected for this session.
            "questions_selected": raw.get("num_questions"),
            "session_max_credits": round(session_max, 2),
            "topics": topics,
            "topic_key": "|".join(topics),
        })

    # Credits shown on the dashboard are session-wise: the most recent session in
    # which the candidate answered something. A new candidate has none (0 credits).
    if credit_trend:
        last = credit_trend[-1]
        last_session_credits = {
            "session_id": last["session_id"], "date": last["date"],
            "credits_earned": last["credits_earned"], "max_credits": last["session_max_credits"],
            "questions_selected": last["questions_selected"], "topics": last["topics"],
            **credit_level(last["credits_earned"], last["session_max_credits"]),
        }
    else:
        last_session_credits = {
            "session_id": None, "date": None, "credits_earned": 0.0, "max_credits": 0.0,
            "questions_selected": None, "topics": [], **credit_level(0.0, 0.0),
        }

    # recent vs earlier (windows of up to 3 sessions each)
    comparison = None
    if len(active_sessions) >= 2:
        k = min(3, len(active_sessions) // 2)
        recent = active_sessions[-k:]
        earlier = active_sessions[-2 * k:-k]
        e_avg, r_avg = _mean([s["avg_score"] for s in earlier]), _mean([s["avg_score"] for s in recent])
        if e_avg is not None and r_avg is not None and earlier:
            comparison = {"earlier_avg": e_avg, "recent_avg": r_avg, "delta": round(r_avg - e_avg, 4),
                          "earlier_sessions": len(earlier), "recent_sessions": len(recent)}

    activity_days = {_local_date(a["ts"], tz_offset_minutes) for a in attempts if a["ts"]}
    activity_days.discard(None)
    current_streak, longest_streak = _streak(activity_days, today)

    # GitHub-style activity calendar: real per-day attempt counts over the
    # trailing CALENDAR_DAYS window, from the same attempt rows used for the
    # streak above -- not a separate estimate.
    CALENDAR_DAYS = 70
    calendar_start = today - timedelta(days=CALENDAR_DAYS - 1)
    day_counts: Dict[Any, int] = defaultdict(int)
    for a in attempts:
        if not a["ts"]:
            continue
        d = _local_date(a["ts"], tz_offset_minutes)
        if d and d >= calendar_start:
            day_counts[d] += 1
    activity_calendar = [
        {"date": (calendar_start + timedelta(days=i)).isoformat(), "count": day_counts.get(calendar_start + timedelta(days=i), 0)}
        for i in range(CALENDAR_DAYS)
    ]
    week_start = today - timedelta(days=6)
    week_attempts = [a for a in attempts if a["ts"] and _local_date(a["ts"], tz_offset_minutes) >= week_start]
    week_sessions = {a["session_id"] for a in week_attempts if a["attempt_type"] == "primary"}
    week_days = sorted({_local_date(a["ts"], tz_offset_minutes) for a in week_attempts})

    topic_stats = _topic_stats(primary, qlookup)
    weak = build_weakness_map(candidate_id, qlookup, db_path, attempts=attempts)
    comparable = _comparable(primary, qlookup)

    # difficulty distribution
    by_diff: Dict[int, List[float]] = defaultdict(list)
    for a in scored_primary:
        d = _question_info(qlookup, a["question_id"], a.get("parent_question_id") or "")["difficulty"]
        if d:
            by_diff[d].append(a["score"])
    difficulty = [{"level": lvl, "attempts": len(v), "avg_score": _mean(v)} for lvl, v in sorted(by_diff.items())]

    last_cfg = None
    if sessions:
        s = sessions[-1]
        last_cfg = {"c_topics": s["c_topics"], "dsa_topics": s["dsa_topics"], "interview_mode": s["interview_mode"],
                    "duration_minutes": s["duration_minutes"], "num_questions": s["num_questions"]}

    all_scores = [a["score"] for a in scored_primary]
    credits_earned, credits_max_possible = _compute_credits_totals(attempts)
    return {
        "candidate_id": candidate_id,
        "generated_at": now.isoformat(),
        "has_history": bool(attempts),
        "totals": {
            "attempts": len(attempts),
            "primary_attempts": len(primary),
            "questions_attempted": len({a["question_id"] for a in primary}),
            "sessions_started": len(sessions),
            "sessions_with_answers": len(active_sessions),
            "sessions_completed": len([s for s in session_rows if s["status"] == "completed"]),
            "avg_score": _mean(all_scores),
            "best_score": round(max(all_scores), 4) if all_scores else None,
            "followups_answered": len([a for a in attempts if a["attempt_type"] == "followup"]),
            # Fixed 5/3/1.5/0 credit scale, summed across every session on record
            # (see _compute_credits_totals) -- same correctness rules and chain
            # logic as the per-session report, recomputed from stored attempts
            # since credits are never written to SQL directly.
            "credits_earned": credits_earned,
            "max_possible_credits": credits_max_possible,
        },
        "streak": {"current_days": current_streak, "longest_days": longest_streak,
                   "last_active": max(activity_days).isoformat() if activity_days else None},
        "week": {"sessions": len(week_sessions), "attempts": len([a for a in week_attempts if a["attempt_type"] == "primary"]),
                 "active_days": len(week_days), "window_start": week_start.isoformat(), "window_end": today.isoformat()},
        "activity_calendar": activity_calendar,
        "score_trend": trend,
        "credit_trend": credit_trend,
        "last_session_credits": last_session_credits,
        "recent_vs_earlier": comparison,
        "topics": topic_stats,
        "difficulty": difficulty,
        "recent_sessions": list(reversed(session_rows))[:8],
        "weakness_summary": weak["summary"],
        "revise_first": weak["revise_first"][:3],
        "declining_topics": weak["declining_topics"],
        "comparable_questions": comparable[:8],
        "next_steps": _next_steps(topic_stats, weak, comparable, bool(attempts)),
        "last_session_config": last_cfg,
        "notes": ["Dates use your browser's UTC offset.",
                  "Averages use evaluator-validated scores for primary answers; follow-ups are counted separately."],
    }


def build_analytics(candidate_id: str, qlookup: Dict[str, dict], db_path: Optional[Path | str] = None,
                    tz_offset_minutes: int = 0) -> Dict[str, Any]:
    """Build detailed analytics: dashboard plus a full per-attempt timeline.

    Args:
        candidate_id (str): Candidate ID.
        qlookup (Dict[str, dict]): Question bank indexed by question ID.
        db_path (Optional[Path | str]): Database file path override.
        tz_offset_minutes (int): Client's UTC offset in minutes (default
            0).

    Returns:
        Dict[str, Any]: Everything from `build_dashboard`, plus
            `attempt_timeline` (one entry per scored primary attempt:
            date, score, question_id, topic, difficulty, answer_type) and
            `by_answer_type` (avg score grouped by verbal vs. code).
    """
    base = build_dashboard(candidate_id, qlookup, db_path, tz_offset_minutes)
    attempts = _load_attempts(candidate_id, db_path)
    timeline = []
    for a in attempts:
        if a["attempt_type"] != "primary" or a["score"] is None:
            continue
        info = _question_info(qlookup, a["question_id"], a.get("parent_question_id") or "")
        timeline.append({"date": a["created_at"], "score": round(a["score"], 4), "question_id": a["question_id"],
                         "topic": info["topic"], "difficulty": info["difficulty"], "answer_type": a["answer_type"]})
    base["attempt_timeline"] = timeline
    by_type: Dict[str, List[float]] = defaultdict(list)
    for t in timeline:
        by_type[t["answer_type"] or "verbal"].append(t["score"])
    base["by_answer_type"] = [{"answer_type": k, "attempts": len(v), "avg_score": _mean(v)} for k, v in by_type.items()]
    return base


def build_compare(candidate_id: str, question_id: str, qlookup: Dict[str, dict],
                  db_path: Optional[Path | str] = None) -> Dict[str, Any]:
    """Build a side-by-side comparison of all primary attempts at one question.

    Args:
        candidate_id (str): Candidate ID.
        question_id (str): Question to compare attempts for.
        qlookup (Dict[str, dict]): Question bank indexed by question ID.
        db_path (Optional[Path | str]): Database file path override.

    Returns:
        Dict[str, Any]: `candidate_id`, `question` (from
            `_question_info`), `attempts` (each with `n`, `attempt_number`,
            `created_at`, `session_id`, `score`, `answer_type`, `answer`
            (truncated to 4000 chars), `covered`/`missing`/`incorrect`),
            and `summary` (`attempts` count; if >= 2, also
            `first_score`/`latest_score`/`best_score`/`delta`,
            `recovered_concepts`, `repeated_missing`, `newly_missed`,
            `still_missing`, and word counts for the first/latest answer).
    """
    attempts = [a for a in _load_attempts(candidate_id, db_path)
                if a["question_id"] == str(question_id) and a["attempt_type"] == "primary"]
    info = _question_info(qlookup, question_id)
    items = []
    for i, a in enumerate(attempts, start=1):
        items.append({
            "n": i, "attempt_number": a["attempt_number"], "created_at": a["created_at"], "session_id": a["session_id"],
            "score": round(a["score"], 4) if a["score"] is not None else None,
            "answer_type": a["answer_type"],
            "answer": (a["transcript"] or a["code_submitted"] or "")[:4000],
            "covered": a["covered_concepts"], "missing": a["missing_concepts"], "incorrect": a["incorrect_claims"],
        })
    summary: Dict[str, Any] = {"attempts": len(items)}
    if len(items) >= 2:
        first, last = items[0], items[-1]
        prior = items[:-1]
        prior_missing = {_norm(m) for it in prior for m in it["missing"]}
        last_missing = {_norm(m) for m in last["missing"]}
        last_covered = {_norm(c) for c in last["covered"]}
        recovered = [c for c in last["covered"] if _norm(c) in prior_missing]
        miss_counts = Counter(_norm(m) for it in items for m in it["missing"])
        repeated = [m for m in last["missing"] if miss_counts[_norm(m)] >= 2]
        newly_missed = [m for m in last["missing"] if _norm(m) not in prior_missing
                        and _norm(m) in {_norm(c) for it in prior for c in it["covered"]}]
        scores = [it["score"] for it in items if it["score"] is not None]
        summary.update({
            "first_score": first["score"], "latest_score": last["score"],
            "best_score": round(max(scores), 4) if scores else None,
            "delta": round(last["score"] - first["score"], 4) if (last["score"] is not None and first["score"] is not None) else None,
            "recovered_concepts": recovered, "repeated_missing": repeated, "newly_missed": newly_missed,
            "still_missing": [m for m in last["missing"]],
            "answer_words_first": len((first["answer"] or "").split()), "answer_words_latest": len((last["answer"] or "").split()),
        })
    return {"candidate_id": candidate_id, "question": info, "attempts": items, "summary": summary}
