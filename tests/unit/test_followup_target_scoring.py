"""Follow-ups are scored against their own target concepts (formula unchanged)."""
import apps.backend.main as m

PARENT_RUBRIC = {
    "qid": "q42",
    "answer": "A pointer is a variable holding an address; an array name denotes a fixed block. Pointer arithmetic scales by element size.",
    "common_mistakes_addressed": ["arrays and pointers are identical"],
    "logic_markers_covered": {"concept_groups": ["address storage", "fixed block", "decay"], "mandatory": ["address storage"]},
}


def _capture(monkeypatch):
    seen = {}

    def fake_eval(qn, cand, rubric):
        seen["rubric"] = rubric
        seen["qn"] = qn
        return {"final_score": 0.5, "grade": "Average", "correct_claims": [], "missing_concepts": [], "incorrect_claims": []}

    monkeypatch.setattr(m, "EVALUATOR_READY", True)
    monkeypatch.setattr(m, "_evaluator_eval", fake_eval)
    monkeypatch.setattr(m, "_evaluator_get_rubric", lambda qid: PARENT_RUBRIC if qid == "q42" else None)
    monkeypatch.setattr(m, "VALIDATOR_READY", False)
    return seen


def test_followup_uses_its_own_targets(monkeypatch):
    seen = _capture(monkeypatch)
    fu = {"id": "fu_1", "text": "How far does p+1 move?", "topic": "Pointers", "source": "qwen_followup",
          "parent_question_id": "q42", "target_concepts": ["pointer arithmetic", "element size scaling", "pointer arithmetic", " "],
          "mandatory_concepts": ["address storage"]}
    out = m._run_integrated_evaluator("It moves by sizeof the type.", fu)
    r = seen["rubric"]
    assert r["expected_concepts"] == ["pointer arithmetic", "element size scaling"]
    assert "qid" not in r                      # parent FAISS vectors not used
    assert r["mandatory_concepts"] == []       # parent mandatory cap not applied
    assert r["reference_answer"] == PARENT_RUBRIC["answer"]
    assert r["common_mistakes"] == ["arrays and pointers are identical"]
    assert seen["qn"] == "How far does p+1 move?"
    assert out["rubric_scope"] == "followup_targets"


def test_followup_without_targets_keeps_parent_rubric(monkeypatch):
    seen = _capture(monkeypatch)
    fu = {"id": "fu_2", "text": "Say more?", "topic": "Pointers", "parent_question_id": "q42", "target_concepts": []}
    out = m._run_integrated_evaluator("answer", fu)
    assert seen["rubric"] is PARENT_RUBRIC
    assert out["rubric_scope"] == "question_rubric"


def test_primary_question_unchanged(monkeypatch):
    seen = _capture(monkeypatch)
    out = m._run_integrated_evaluator("answer", {"id": "q42", "text": "Pointer vs array?", "topic": "Pointers",
                                                 "target_concepts": ["ignored for primaries"]})
    assert seen["rubric"] is PARENT_RUBRIC
    assert out["rubric_scope"] == "question_rubric"
