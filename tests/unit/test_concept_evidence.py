"""
Phase 1 tests: question-to-concept mapping, evidence classification, and
question-bank coverage analysis (agents/evidence/concept_evidence.py).
"""

from agents.evidence.concept_evidence import (
    DEMONSTRATED,
    INSUFFICIENT,
    TENTATIVE_GAP,
    classify_concept,
    coverage_for_topic,
    extract_concept_events,
    find_targeted_question,
    match_concept_key,
    normalize_concept_text,
    question_concept_groups,
    summarize_topic_evidence,
)


def _question(qid="1", topic="arrays", difficulty=2):
    return {
        "id": qid,
        "topic": topic,
        "difficulty": difficulty,
        "rubric": {
            "logic_markers": {
                "mandatory": ["hash map for storing values"],
                "concept_groups": [
                    ["single pass iteration", "one loop traversal", "iterate once through array"],
                    ["store value-to-index mapping", "check complement existence"],
                ],
            },
        },
        "mandatory_concepts": ["hash map for storing values"],
        "expected_concepts": ["hash map for storing values", "single pass iteration"],
    }


# ── question_concept_groups / match_concept_key ─────────────────────────────

def test_question_concept_groups_from_rubric():
    groups = question_concept_groups(_question())
    keys = {g.key for g in groups}
    assert normalize_concept_text("single pass iteration") in keys
    assert normalize_concept_text("store value-to-index mapping") in keys
    assert normalize_concept_text("hash map for storing values") in keys
    mandatory_keys = {g.key for g in groups if g.mandatory}
    assert normalize_concept_text("hash map for storing values") in mandatory_keys


def test_question_concept_groups_fallback_when_no_rubric():
    q = {"id": "2", "topic": "arrays", "difficulty": 2, "expected_concepts": ["two sum uses hashing"]}
    groups = question_concept_groups(q)
    assert len(groups) == 1
    assert groups[0].display == "two sum uses hashing"
    assert groups[0].mandatory is False


def test_question_concept_groups_never_assigns_unrelated_concepts():
    """A question with no rubric and no expected_concepts gets zero concepts,
    never an invented/borrowed one from elsewhere."""
    assert question_concept_groups({"id": "3", "topic": "arrays"}) == []


def test_match_concept_key_exact_and_synonym():
    groups = question_concept_groups(_question())
    assert match_concept_key("single pass iteration", groups) == normalize_concept_text("single pass iteration")
    # A synonym within the same concept_group resolves to the group's canonical key.
    assert match_concept_key("one loop traversal", groups) == normalize_concept_text("single pass iteration")


def test_match_concept_key_no_match_returns_none():
    groups = question_concept_groups(_question())
    assert match_concept_key("recursion base case", groups) is None


# ── extract_concept_events ───────────────────────────────────────────────────

def test_extract_concept_events_covered_and_missing():
    q = _question()
    events = extract_concept_events(
        candidate_id="c1", session_id="s1", attempt_id="a1", question_id="1",
        parent_question_id=None, topic="arrays", difficulty=2, attempt_type="primary",
        covered_concepts=["single pass iteration"],
        missing_concepts=["store value-to-index mapping"],
        question=q,
    )
    assert len(events) == 2
    by_outcome = {e["outcome"]: e for e in events}
    assert by_outcome["covered"]["concept_key"] == normalize_concept_text("single pass iteration")
    assert by_outcome["missing"]["concept_key"] == normalize_concept_text("store value-to-index mapping")
    assert by_outcome["covered"]["primary_question_id"] == "1"


def test_extract_concept_events_followup_roots_to_parent():
    q = _question()
    events = extract_concept_events(
        candidate_id="c1", session_id="s1", attempt_id="a2", question_id="fu_1",
        parent_question_id="1", topic="arrays", difficulty=2, attempt_type="followup",
        covered_concepts=["single pass iteration"], missing_concepts=[],
        question=q,
    )
    assert events[0]["primary_question_id"] == "1"
    assert events[0]["is_followup"] is True


def test_extract_concept_events_unmatched_text_not_dropped():
    """A free-text concept mention that matches no known rubric phrasing is
    still recorded (keyed by its own normalized text), never silently lost."""
    q = _question()
    events = extract_concept_events(
        candidate_id="c1", session_id="s1", attempt_id="a1", question_id="1",
        parent_question_id=None, topic="arrays", difficulty=2, attempt_type="primary",
        covered_concepts=["some novel phrasing evaluator produced"], missing_concepts=[],
        question=q,
    )
    assert len(events) == 1
    assert events[0]["concept_key"] == normalize_concept_text("some novel phrasing evaluator produced")


# ── classify_concept (independent-evidence rules) ───────────────────────────

def _ev(outcome, attempt_type="primary", is_followup=False):
    return {"outcome": outcome, "attempt_type": attempt_type, "is_followup": is_followup}


def test_classify_demonstrated_single_primary_covered():
    result = classify_concept([_ev("covered")])
    assert result["state"] == DEMONSTRATED


def test_classify_tentative_gap_single_primary_miss():
    """Rule 1: a single primary miss is AT MOST a tentative gap."""
    result = classify_concept([_ev("missing")])
    assert result["state"] == TENTATIVE_GAP
    assert result["independent_miss_count"] == 1


def test_classify_insufficient_no_primary_evidence():
    result = classify_concept([])
    assert result["state"] == INSUFFICIENT


def test_classify_insufficient_followup_only_never_promotes():
    """Rule 4-6: follow-up-only evidence never creates demonstrated/gap status."""
    result = classify_concept([_ev("covered", attempt_type="followup", is_followup=True)])
    assert result["state"] == INSUFFICIENT


def test_classify_two_independent_misses_strengthens_same_gap():
    """Rule 2: two independent misses on the SAME concept strengthen (not
    replace) the tentative_gap classification."""
    result = classify_concept([_ev("missing"), _ev("missing")])
    assert result["state"] == TENTATIVE_GAP
    assert result["independent_miss_count"] == 2


def test_classify_misses_on_different_concepts_stay_separate():
    """Rule 3: classify_concept only ever sees ONE concept's events -- this test
    documents that summarize_topic_evidence keeps separate concept_keys
    separate rather than merging them."""
    events = [
        {"topic": "arrays", "concept_key": "concept_a", **_ev("missing")},
        {"topic": "arrays", "concept_key": "concept_b", **_ev("missing")},
    ]
    summary = summarize_topic_evidence(events, topics=["arrays"])
    assert summary["arrays"]["concept_a"]["state"] == TENTATIVE_GAP
    assert summary["arrays"]["concept_b"]["state"] == TENTATIVE_GAP
    assert summary["arrays"]["concept_a"]["independent_miss_count"] == 1
    assert summary["arrays"]["concept_b"]["independent_miss_count"] == 1


def test_classify_correct_followup_does_not_erase_established_gap():
    """Rule 7: a correct follow-up is diagnostic only -- it must not flip an
    independently-established primary gap to demonstrated."""
    events = [_ev("missing"), _ev("missing"), _ev("covered", attempt_type="followup", is_followup=True)]
    result = classify_concept(events)
    assert result["state"] == TENTATIVE_GAP
    assert result["followup_corrections"] == 1


def test_summarize_topic_evidence_scopes_by_topic():
    """A strong showing in one topic must not read as evidence for another."""
    events = [
        {"topic": "arrays", "concept_key": "x", **_ev("covered")},
        {"topic": "graphs", "concept_key": "x", **_ev("missing")},
    ]
    summary = summarize_topic_evidence(events, topics=["arrays"])
    assert "arrays" in summary
    assert "graphs" not in summary


# ── 1.4 coverage analysis ────────────────────────────────────────────────────

def test_coverage_for_topic_excludes_used_questions():
    bank = [_question("1", difficulty=2), _question("2", difficulty=4)]
    cov = coverage_for_topic("arrays", bank, exclude_ids={"1"})
    assert cov["total_available"] == 1
    assert cov["difficulties_available"] == [4]


def test_find_targeted_question_picks_closest_difficulty():
    bank = [_question("1", difficulty=1), _question("2", difficulty=4)]
    concept_key = normalize_concept_text("single pass iteration")
    q = find_targeted_question("arrays", concept_key, target_difficulty=2, bank_questions=bank, exclude_ids=set())
    assert q["id"] == "1"  # |1-2|=1 beats |4-2|=2


def test_find_targeted_question_returns_none_when_unavailable():
    """1.4 missing-question handling: never fabricate, just report None."""
    bank = [_question("1", difficulty=2)]
    q = find_targeted_question("arrays", "nonexistent_concept", target_difficulty=2, bank_questions=bank, exclude_ids=set())
    assert q is None


def test_find_targeted_question_respects_max_difficulty():
    bank = [_question("1", difficulty=1), _question("2", difficulty=3)]
    concept_key = normalize_concept_text("single pass iteration")
    q = find_targeted_question("arrays", concept_key, target_difficulty=3, bank_questions=bank, exclude_ids=set(), max_difficulty=2)
    assert q["id"] == "1"


def test_find_targeted_question_repeated_use_excluded():
    bank = [_question("1", difficulty=2)]
    concept_key = normalize_concept_text("single pass iteration")
    q = find_targeted_question("arrays", concept_key, target_difficulty=2, bank_questions=bank, exclude_ids={"1"})
    assert q is None
