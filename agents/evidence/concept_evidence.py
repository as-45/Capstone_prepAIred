"""
concept_evidence.py — Phase 1: concept-level evidence tracking and
question-bank coverage analysis.

This module is the ONLY place that:
  - maps a question to the concept(s) it assesses (from the existing
    rubric metadata already merged onto each question dict by
    `apps/backend/main.py::_load_question_bank_from_qns` -- `rubric`,
    `mandatory_concepts`, `expected_concepts`; nothing here re-parses
    rubrics_final_clean.json or invents new metadata),
  - classifies a candidate's concept-level evidence as Demonstrated /
    Tentative Gap / Insufficient Evidence, and
  - answers "is there a suitable, not-yet-used question for this
    topic/concept/difficulty" (coverage), never fabricating a question id.

Design principle (never violated by this module):
    Evaluator              -> already produces covered_concepts/missing_concepts
                               per attempt (services/evaluator/app.py; untouched).
    question_attempts      -> already the authoritative per-attempt log
                               (services/storage/database.py; untouched,
                               never duplicated here).
    ConceptEvidence (this)  -> expands each attempt's concept lists into
                               per-concept events, classifies them, and
                               answers coverage questions. It NEVER computes
                               a score, NEVER writes to question_attempts,
                               and NEVER selects a question itself (that is
                               `agents/question_selector/topic_router.py`,
                               Phase 2 -- this module only answers "what do
                               we know" and "what's available", not "what to
                               serve next").

Independent-evidence rules (Phase 1.3 / enforced by `classify_concept`):
  1. A single primary (non-follow-up) miss on a concept is, at most, a
     "tentative_gap" -- never a stronger label on its own.
  2. Two or more independent (primary) misses on the SAME concept keep the
     "tentative_gap" label but raise its `independent_miss_count`, which
     Phase 2 routing may use as "this gap is well-established, stop probing".
  3. Misses on two DIFFERENT concepts are never merged into one gap -- every
     classification here is scoped to exactly one `concept_key`.
  4-6. Only `attempt_type == "primary"` events count toward the state
     (demonstrated/tentative_gap/insufficient). A follow-up's covered/missing
     concepts are recorded (for diagnostic display) but never move a concept
     out of "insufficient" and never by themselves create or resolve a gap.
  7. A correct follow-up is surfaced as `followup_corrections` (diagnostic
     metadata only) and never overrides a gap already established from
     independent primary evidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

DEMONSTRATED = "demonstrated"
TENTATIVE_GAP = "tentative_gap"
INSUFFICIENT = "insufficient"

COVERED = "covered"
MISSING = "missing"


def normalize_concept_text(text: Any) -> str:
    """Normalize a concept phrase to a stable lookup key.

    Mirrors the normalization already used for the same purpose in
    `services/storage/analytics.py::_norm` (lowercase, collapse whitespace,
    strip punctuation) -- re-implemented locally rather than imported so this
    module has no dependency on that unrelated (dashboard-analytics) module.
    """
    s = str(text or "").strip().lower()
    s = re.sub(r"[^\w\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


@dataclass
class ConceptGroup:
    """One assessable concept for a question: a canonical key, a display
    label, every known synonymous phrasing (for matching free-text evaluator
    output), and whether the rubric marks it mandatory."""
    key: str
    display: str
    phrasings: List[str] = field(default_factory=list)
    mandatory: bool = False


def question_concept_groups(question: Dict[str, Any]) -> List[ConceptGroup]:
    """Build the canonical concept list for a question from its existing rubric metadata.

    Source of truth, in priority order (nothing here is invented):
      1. `question["rubric"]["logic_markers"]["concept_groups"]` -- each inner
         list is one concept's synonymous phrasings (already how
         `services/evaluator/app.py::_extract_concept_texts` and the
         Weakness Map treat them).
      2. `question["mandatory_concepts"]` -- phrases not already covered by a
         concept_groups entry each become their own mandatory singleton group.
      3. Fallback when no rubric is present at all (e.g. a coding question
         with no rubric row): `question["expected_concepts"]`, each as its
         own non-mandatory singleton group. Degrades gracefully instead of
         silently returning no concepts.

    Args:
        question (Dict[str, Any]): A question dict as produced by
            `apps/backend/main.py::_load_question_bank_from_qns` (or the
            static `QUESTION_BANK` entries, which lack `rubric` -- handled by
            the fallback above).

    Returns:
        List[ConceptGroup]: Possibly empty (e.g. a question with no rubric
            and no expected_concepts at all) -- callers must handle that,
            never assume at least one concept.
    """
    rubric = question.get("rubric") or {}
    logic_markers = rubric.get("logic_markers") or {}
    concept_groups_raw = logic_markers.get("concept_groups") or []
    mandatory_raw = list(logic_markers.get("mandatory") or question.get("mandatory_concepts") or [])

    groups: List[ConceptGroup] = []
    seen_phrasing_keys: set = set()

    for grp in concept_groups_raw:
        if isinstance(grp, list) and grp:
            phrasings = [str(p).strip() for p in grp if str(p).strip()]
        elif isinstance(grp, str) and grp.strip():
            phrasings = [grp.strip()]
        else:
            continue
        if not phrasings:
            continue
        key = normalize_concept_text(phrasings[0])
        if not key:
            continue
        is_mandatory = any(normalize_concept_text(m) in {normalize_concept_text(p) for p in phrasings} for m in mandatory_raw)
        groups.append(ConceptGroup(key=key, display=phrasings[0], phrasings=phrasings, mandatory=is_mandatory))
        for p in phrasings:
            seen_phrasing_keys.add(normalize_concept_text(p))

    for m in mandatory_raw:
        mkey = normalize_concept_text(m)
        if not mkey or mkey in seen_phrasing_keys:
            continue
        groups.append(ConceptGroup(key=mkey, display=str(m).strip(), phrasings=[str(m).strip()], mandatory=True))
        seen_phrasing_keys.add(mkey)

    if not groups:
        for text in question.get("expected_concepts") or []:
            key = normalize_concept_text(text)
            if not key or key in seen_phrasing_keys:
                continue
            groups.append(ConceptGroup(key=key, display=str(text).strip(), phrasings=[str(text).strip()], mandatory=False))
            seen_phrasing_keys.add(key)

    return groups


def match_concept_key(text: Any, groups: Sequence[ConceptGroup]) -> Optional[str]:
    """Find which concept group a free-text evaluator concept mention belongs to.

    Args:
        text (Any): A single entry from the evaluator's `covered_concepts` or
            `missing_concepts` list for this attempt.
        groups (Sequence[ConceptGroup]): This question's concept groups (see
            `question_concept_groups`).

    Returns:
        Optional[str]: The matching group's `key`, or `None` if `text` does
            not match any known phrasing -- callers should not drop the
            evidence in that case, just key it by `normalize_concept_text(text)`
            directly (an ad-hoc concept not present in the rubric's known
            phrasings, which still happens with free-text evaluator output).
    """
    norm = normalize_concept_text(text)
    if not norm:
        return None
    for g in groups:
        if norm == g.key or norm in {normalize_concept_text(p) for p in g.phrasings}:
            return g.key
    return None


def extract_concept_events(
    *,
    candidate_id: str,
    session_id: str,
    attempt_id: str,
    question_id: str,
    parent_question_id: Optional[str],
    topic: str,
    difficulty: Optional[int],
    attempt_type: str,
    covered_concepts: Sequence[Any],
    missing_concepts: Sequence[Any],
    question: Dict[str, Any],
    created_at: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Expand one attempt's covered/missing concept lists into per-concept evidence events.

    Pure function -- does not touch the database. Callers (the orchestrator)
    persist the result via `services.storage.database.save_concept_evidence_events`.

    Args:
        candidate_id, session_id, attempt_id, question_id: Identifiers as
            already recorded on the `question_attempts` row for this turn.
        parent_question_id (Optional[str]): Set when this attempt is a
            follow-up; the root primary question id is derived from this,
            never from `question_id` itself, for follow-up attempts.
        topic (str): The question's topic key.
        difficulty (Optional[int]): The question's served difficulty (1-5).
        attempt_type (str): "primary" or "followup" (see
            `services/storage/database.py`'s existing convention).
        covered_concepts, missing_concepts: This attempt's evaluator output
            (same lists already passed to `save_attempt`).
        question (Dict[str, Any]): The question dict, for concept-group
            lookup via `question_concept_groups`.
        created_at (Optional[str]): ISO timestamp; defaults to "now" at
            persistence time if omitted (left to the DB layer).

    Returns:
        List[Dict[str, Any]]: Event dicts ready for
            `save_concept_evidence_events` (one per concept mention).
    """
    groups = question_concept_groups(question)
    is_followup = str(attempt_type).lower() == "followup"
    primary_qid = str(parent_question_id) if (is_followup and parent_question_id) else str(question_id)

    events: List[Dict[str, Any]] = []
    for outcome, items in ((COVERED, covered_concepts), (MISSING, missing_concepts)):
        for text in items or []:
            text_str = str(text).strip()
            if not text_str:
                continue
            key = match_concept_key(text_str, groups) or normalize_concept_text(text_str)
            if not key:
                continue
            display = next((g.display for g in groups if g.key == key), text_str)
            events.append({
                "candidate_id": str(candidate_id),
                "session_id": str(session_id),
                "attempt_id": str(attempt_id),
                "question_id": str(question_id),
                "primary_question_id": primary_qid,
                "topic": str(topic or ""),
                "concept_key": key,
                "concept_display": display,
                "difficulty": difficulty,
                "outcome": outcome,
                "attempt_type": str(attempt_type or "primary"),
                "is_followup": is_followup,
                "created_at": created_at,
            })
    return events


def classify_concept(events: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Classify one concept's accumulated evidence events (Phase 1.3).

    Args:
        events (Sequence[Dict[str, Any]]): All events for ONE
            (candidate, concept_key) pair, in any order -- e.g. from
            `get_concept_evidence_events` filtered down by the caller.

    Returns:
        Dict[str, Any]: `state` (one of DEMONSTRATED/TENTATIVE_GAP/
            INSUFFICIENT), `independent_covered` / `independent_missing`
            (counts of primary-only evidence), `followup_corrections`
            (count of follow-up events with outcome == "covered",
            diagnostic only -- never flips the state), `observations`
            (total event count, for explainability/logging).
    """
    primary = [e for e in events if str(e.get("attempt_type", "primary")).lower() != "followup" and not e.get("is_followup")]
    independent_covered = sum(1 for e in primary if e.get("outcome") == COVERED)
    independent_missing = sum(1 for e in primary if e.get("outcome") == MISSING)
    followup_corrections = sum(
        1 for e in events
        if (str(e.get("attempt_type", "")).lower() == "followup" or e.get("is_followup")) and e.get("outcome") == COVERED
    )

    if independent_covered == 0 and independent_missing == 0:
        state = INSUFFICIENT
    elif independent_missing == 0:
        state = DEMONSTRATED
    elif independent_covered == 0:
        state = TENTATIVE_GAP
    else:
        # Mixed independent evidence (e.g. missed on one primary question,
        # later covered it on a different independent primary question):
        # majority rules rather than "most recent wins", so classification
        # doesn't flip on a single new data point either way (rule 2/3).
        state = DEMONSTRATED if independent_covered > independent_missing else TENTATIVE_GAP

    return {
        "state": state,
        "independent_covered": independent_covered,
        "independent_missing": independent_missing,
        "independent_miss_count": independent_missing,
        "followup_corrections": followup_corrections,
        "observations": len(events),
    }


def summarize_topic_evidence(
    events: Sequence[Dict[str, Any]],
    topics: Optional[Sequence[str]] = None,
) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """Group raw evidence events by topic and concept, then classify each concept.

    Args:
        events (Sequence[Dict[str, Any]]): Raw events for one candidate, e.g.
            from `get_concept_evidence_events` (already topic-filtered there,
            or filter again here with `topics`).
        topics (Optional[Sequence[str]]): When given, only these topics are
            included in the result (topic-scoped evidence -- Phase 2.2: a
            candidate's strength in one topic must not read as evidence for
            another).

    Returns:
        Dict[str, Dict[str, Dict[str, Any]]]: `{topic: {concept_key:
            classify_concept(...) result}}`.
    """
    topic_filter = set(topics) if topics else None
    by_topic_concept: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
    for e in events:
        topic = str(e.get("topic", ""))
        if topic_filter is not None and topic not in topic_filter:
            continue
        by_topic_concept.setdefault(topic, {}).setdefault(e.get("concept_key", ""), []).append(e)

    return {
        topic: {ckey: classify_concept(evs) for ckey, evs in concept_map.items()}
        for topic, concept_map in by_topic_concept.items()
    }


# ── 1.4 Question-bank coverage analysis ─────────────────────────────────────

def coverage_for_topic(
    topic_key: str,
    bank_questions: Sequence[Dict[str, Any]],
    exclude_ids: Optional[set] = None,
) -> Dict[str, Any]:
    """Determine what the question bank can still offer for one topic.

    Args:
        topic_key (str): Normalized topic key (matching `question["topic"]`).
        bank_questions (Sequence[Dict[str, Any]]): All questions for this
            topic (e.g. `QUESTION_BANK[topic_key]`).
        exclude_ids (Optional[set]): Question ids already used this session
            (or in prior sessions, per the caller's choice) -- excluded from
            "available".

    Returns:
        Dict[str, Any]: `concepts_available` (set of concept_keys with at
            least one unused question), `difficulties_available` (sorted
            list of distinct difficulties among unused questions),
            `concept_to_difficulties` (concept_key -> sorted list of
            difficulties an unused question for it exists at),
            `total_available` (count of unused questions).
    """
    exclude_ids = exclude_ids or set()
    concepts_available: set = set()
    difficulties_available: set = set()
    concept_to_difficulties: Dict[str, set] = {}
    total_available = 0

    for q in bank_questions:
        if str(q.get("id", "")) in exclude_ids:
            continue
        total_available += 1
        diff = q.get("difficulty")
        if diff is not None:
            difficulties_available.add(diff)
        for g in question_concept_groups(q):
            concepts_available.add(g.key)
            concept_to_difficulties.setdefault(g.key, set()).add(diff)

    return {
        "topic": topic_key,
        "concepts_available": concepts_available,
        "difficulties_available": sorted(difficulties_available),
        "concept_to_difficulties": {k: sorted(v) for k, v in concept_to_difficulties.items()},
        "total_available": total_available,
    }


def find_targeted_question(
    topic_key: str,
    concept_key: str,
    target_difficulty: Optional[int],
    bank_questions: Sequence[Dict[str, Any]],
    exclude_ids: Optional[set] = None,
    max_difficulty: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Find the best available, not-yet-used question in `topic_key` assessing `concept_key`.

    Never fabricates a question id: returns `None` when the bank has no
    suitable question, so the caller can honestly record "insufficiently
    assessed" instead of inventing availability (Phase 1.4's "missing
    question handling").

    Args:
        topic_key (str): Normalized topic key.
        concept_key (str): The concept to target (from `question_concept_groups`).
        target_difficulty (Optional[int]): Preferred difficulty; the closest
            available match is chosen. `None` means "any difficulty".
        bank_questions (Sequence[Dict[str, Any]]): Candidate pool (e.g.
            `QUESTION_BANK[topic_key]`).
        exclude_ids (Optional[set]): Already-used question ids.
        max_difficulty (Optional[int]): When given, only consider questions
            at or below this difficulty (Phase 2.4's "simpler prerequisite").

    Returns:
        Optional[Dict[str, Any]]: The best-matching question dict, or `None`.
    """
    exclude_ids = exclude_ids or set()
    best: Optional[Dict[str, Any]] = None
    best_score = None
    for q in bank_questions:
        qid = str(q.get("id", ""))
        if qid in exclude_ids:
            continue
        if str(q.get("topic", "")) != topic_key:
            continue
        diff = q.get("difficulty")
        if max_difficulty is not None and diff is not None and diff > max_difficulty:
            continue
        keys = {g.key for g in question_concept_groups(q)}
        if concept_key not in keys:
            continue
        penalty = abs((diff or 3) - (target_difficulty or diff or 3))
        if best_score is None or penalty < best_score:
            best_score = penalty
            best = q
    return best
