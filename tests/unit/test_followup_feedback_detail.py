"""Follow-up answers get feedback that explains what the follow-up probed.

Feedback text only: scores and concept lists still come from the evaluator.
"""
import asyncio

from agents.orchestrator import feedback_agent as fa
from services.qwen.app import FeedbackRequest, _build_feedback_prompt, _synthesize_structured_feedback

FU_Q = {
    "id": "fu_abc12345",
    "text": "How does the compiler know how far to move when you increment a pointer?",
    "topic": "Pointers",
    "source": "qwen_followup",
    "parent_question_id": "q42",
    "parent_question_text": "What is the difference between a pointer and an array in C?",
    "parent_answer": "A pointer holds an address and an array is a block of memory.",
    "reason": "The original answer did not mention pointer arithmetic",
    "target_concepts": ["pointer arithmetic", "element size scaling"],
}
EVAL = {
    "final_score": 0.45, "grade": "Average",
    "covered_concepts": ["pointer stores address"], "missing_concepts": ["element size scaling"],
    "incorrect_claims": [], "raw": {},
}


def _run(question, monkeypatch):
    async def no_qwen(self, **_kw):
        return None
    monkeypatch.setattr(fa.FeedbackAgent, "_query_qwen_feedback", no_qwen)
    return asyncio.run(fa.FeedbackAgent().generate(transcript="It moves by the size of the type.", question=question, eval_result=dict(EVAL)))


def test_followup_feedback_carries_context_and_specific_guidance(monkeypatch):
    out = _run(FU_Q, monkeypatch)
    ctx = out["followup_context"]
    assert ctx["target_concepts"] == ["pointer arithmetic", "element size scaling"]
    assert ctx["reason"].startswith("The original answer")
    assert "pointer arithmetic" in out["narrative_feedback"]
    assert "pointer arithmetic" in out["how_to_answer"]
    assert any("pointer arithmetic" in tip for tip in out["how_to_improve"])
    # evaluator evidence and score are passed through unchanged
    assert out["final_score"] == 0.45
    assert out["missing_concepts"] == ["element size scaling"]


def test_primary_question_feedback_unchanged(monkeypatch):
    primary = {"id": "q42", "text": "Pointer vs array?", "topic": "Pointers"}
    out = _run(primary, monkeypatch)
    assert out["followup_context"] is None
    assert out["how_to_answer"].startswith("Review standard optimal algorithm")


def test_qwen_prompt_and_fallback_are_followup_aware():
    req = FeedbackRequest(
        question_text=FU_Q["text"], topic="Pointers", candidate_answer="It moves by the size of the type.",
        structured_evaluation={"final_score": 0.45, "grade": "Average", "correct_claims": ["pointer stores address"],
                               "missing_concepts": ["element size scaling"]},
        is_followup=True, parent_question_text=FU_Q["parent_question_text"], parent_answer=FU_Q["parent_answer"],
        followup_reason=FU_Q["reason"], target_concepts=FU_Q["target_concepts"],
    )
    prompt = _build_feedback_prompt(req)
    assert "FOLLOW-UP CONTEXT" in prompt and "pointer arithmetic" in prompt and FU_Q["parent_question_text"] in prompt
    res = _synthesize_structured_feedback(req)
    assert "This follow-up probed pointer arithmetic" in res.narrative_feedback
    assert res.actionable_improvements[0].startswith("Go back to element size scaling")
    assert res.final_score == 0.45

    plain = FeedbackRequest(question_text="Q", structured_evaluation={"final_score": 0.45, "grade": "Average"})
    assert "FOLLOW-UP CONTEXT" not in _build_feedback_prompt(plain)
