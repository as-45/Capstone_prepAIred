"""
Phase 4 tests for scripts/rl_replay_harness.py: determinism, and correct separation
of "proposed" (policy's own suggestion) from "applied" (after the real guardrail
layer), reusing the real production HybridOrchestrator/InterviewOrchestrator code.

Run with:
    EVALUATOR_MOCK_MODE=1 pytest tests/unit/test_rl_replay_harness.py -v
"""

import pytest

from agents.orchestrator.interview_orchestrator import InterviewOrchestrator
from agents.strategy.hybrid_orchestrator import HybridOrchestrator
from scripts.rl_replay_harness import PERSONAS, compute_metrics, replay_persona, run_all


@pytest.fixture
def strategy():
    return HybridOrchestrator()


@pytest.fixture
def guardrail_host():
    o = InterviewOrchestrator("replay_host", {"id": "replay_host"}, {"num_questions": 1})
    o._question_queue = []
    o._state["consecutive_followups"] = 0
    return o


def test_replay_is_deterministic(strategy, guardrail_host):
    """Replaying the same fixed trajectory twice must produce byte-identical results --
    this is a QA diagnostic, not a stochastic simulation."""
    traj = PERSONAS["consistent_intermediate"]
    steps_a = replay_persona("consistent_intermediate", traj, strategy, guardrail_host)
    steps_b = replay_persona("consistent_intermediate", traj, strategy, guardrail_host)
    assert [s.__dict__ for s in steps_a] == [s.__dict__ for s in steps_b]


def test_guardrail_g4_overrides_struggling_junior_proposal(strategy, guardrail_host):
    """struggling_junior's step index 2 (score=0.25, conf=0.30, hes=0.65) is a
    textbook G4 (perf<0.30 and hes>0.60) trigger -- both policies' proposals must be
    forced to Easier, and the guardrail name must be recorded (proposed vs applied
    distinction has to actually show up when it matters, not just be plumbing)."""
    traj = PERSONAS["struggling_junior"]
    steps = replay_persona("struggling_junior", traj, strategy, guardrail_host)
    step2 = steps[2]
    assert step2.score == 0.25 and step2.hesitation == 0.65
    assert step2.ppo_applied == "Easier"
    assert step2.heuristic_applied == "Easier"
    assert step2.ppo_guardrail == "guardrail_G4"
    assert step2.heuristic_guardrail == "guardrail_G4"


def test_proposed_and_applied_can_differ_and_are_tracked_separately(strategy, guardrail_host):
    """Whenever a guardrail actually changes the applied action vs. the proposal, the
    guardrail field must name which rule fired (the reverse isn't required: a guardrail
    can fire and still agree with the proposal -- e.g. PPO already proposing "Easier"
    when G4 also mandates "Easier" -- so guardrail-not-None does not by itself imply
    divergence). Both a real override and at least one guardrail-free step must occur
    across the fixed personas, so this isn't vacuously true."""
    all_steps = []
    for name, traj in PERSONAS.items():
        all_steps.extend(replay_persona(name, traj, strategy, guardrail_host))

    overridden = [s for s in all_steps if s.ppo_proposed != s.ppo_applied]
    guardrail_free = [s for s in all_steps if s.ppo_guardrail is None]
    assert overridden, "expected at least one guardrail override across all personas"
    assert guardrail_free, "expected at least one step with no guardrail intervention at all"
    for s in overridden:
        assert s.ppo_guardrail is not None
    for s in guardrail_free:
        assert s.ppo_proposed == s.ppo_applied


def test_metrics_are_computed_from_recorded_steps_only(strategy, guardrail_host):
    """compute_metrics must not fabricate anything beyond arithmetic on the steps it's
    given -- divergence_rate/blocked_count are cross-checked by direct recount."""
    traj = PERSONAS["struggling_junior"]
    steps = replay_persona("struggling_junior", traj, strategy, guardrail_host)
    m = compute_metrics(steps, "ppo")

    expected_diverged = sum(1 for s in steps if s.ppo_proposed != s.ppo_applied)
    expected_blocked = sum(1 for s in steps if s.ppo_guardrail is not None)
    assert m["n_steps"] == len(steps)
    assert m["blocked_count"] == expected_blocked
    assert m["divergence_rate"] == pytest.approx(expected_diverged / len(steps))


def test_metrics_handle_empty_subsets_without_crashing():
    """A persona/policy combination with zero 'Harder' (or weak-score) steps must
    report None for that rate rather than raising a ZeroDivisionError."""
    from scripts.rl_replay_harness import ReplayStep
    steps = [ReplayStep(
        step=0, score=0.65, confidence=0.6, hesitation=0.3, difficulty=3, avg_perf=0.65,
        progress=1.0, ppo_proposed="Same", ppo_applied="Same", ppo_guardrail=None,
        heuristic_proposed="Same", heuristic_applied="Same", heuristic_guardrail=None,
    )]
    m = compute_metrics(steps, "ppo")
    assert m["unnecessary_harder_rate"] is None
    assert m["unnecessary_easier_rate"] is None
    assert m["weak_score_easier_rate"] is None


def test_run_all_covers_every_persona_and_reports_checkpoint_status():
    """The top-level harness entry point must run every defined persona and report
    whether a real PPO checkpoint was actually loaded (not silently fall back to the
    heuristic without saying so)."""
    report = run_all()
    assert set(report["personas"].keys()) == set(PERSONAS.keys())
    assert isinstance(report["ppo_checkpoint_loaded"], bool)
    for name, persona_result in report["personas"].items():
        assert len(persona_result["steps"]) == len(PERSONAS[name])
        assert "ppo" in persona_result["metrics"] and "heuristic" in persona_result["metrics"]
