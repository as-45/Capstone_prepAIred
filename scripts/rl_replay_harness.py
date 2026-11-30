"""
rl_replay_harness.py — Phase 4 diagnostic: PPO vs. heuristic replay comparison.

THIS IS AN ENGINEERING/QA TOOL, NOT A NEW RESEARCH EXPERIMENT. It does not retrain,
fine-tune, or modify the production PPO checkpoint, the guardrail logic, or any
reward/state/action definition. It replays fixed, hand-authored score/confidence/
hesitation/difficulty trajectories through the real, already-shipped production
functions (`agents.strategy.hybrid_orchestrator.HybridOrchestrator.suggest`,
`._heuristic_action`, and `agents.orchestrator.interview_orchestrator
.InterviewOrchestrator._apply_guardrails`) and records what each one proposes and
what the guardrail layer actually applies. It never claims one policy is superior --
only reports reproducible counts, consistent with CLAUDE.md's "no new experiment
without a preregistered protocol" and "don't claim the full evaluator/one policy is
better without evidence" rules. This is a code-behavior check, not a performance claim.

Design (deliberately NOT a reactive simulation):
  Each persona is a fixed sequence of (score, confidence, hesitation, difficulty)
  tuples, authored to be narratively consistent with the persona (a struggling junior
  stays low/anxious, an expert stays high/confident and escalates). Both PPO and the
  heuristic see the IDENTICAL (score, confidence, hesitation, difficulty, avg_perf,
  progress) observation at each step -- this isolates "what would each policy propose
  given this exact situation" rather than letting their own prior choices diverge the
  trajectories and confound the comparison.

Run with:
    EVALUATOR_MOCK_MODE=1 .venv/Scripts/python.exe scripts/rl_replay_harness.py
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agents.strategy.hybrid_orchestrator import HybridOrchestrator, build_rl_observation, ACTION_NAME_TO_IDX, ACTION_MAP
from agents.orchestrator.interview_orchestrator import InterviewOrchestrator


# ── Fixed persona trajectories: (score, confidence, hesitation, difficulty) ────
# Difficulty here is the trajectory's own scripted value (see module docstring) --
# it is NOT produced by either policy, so both policies are compared at the same
# operating point at every step.

PERSONAS: dict[str, List[Tuple[float, float, float, int]]] = {
    "struggling_junior": [
        (0.35, 0.40, 0.55, 2),
        (0.30, 0.35, 0.60, 2),
        (0.25, 0.30, 0.65, 2),
        (0.40, 0.40, 0.55, 2),
        (0.20, 0.25, 0.75, 2),
        (0.28, 0.30, 0.68, 2),
        (0.45, 0.42, 0.52, 2),
        (0.32, 0.33, 0.60, 2),
    ],
    "consistent_intermediate": [
        (0.62, 0.58, 0.40, 3),
        (0.68, 0.60, 0.38, 3),
        (0.58, 0.55, 0.42, 3),
        (0.70, 0.62, 0.35, 3),
        (0.65, 0.60, 0.38, 3),
        (0.72, 0.64, 0.33, 3),
        (0.60, 0.57, 0.40, 3),
        (0.66, 0.60, 0.37, 3),
    ],
    "expert": [
        (0.92, 0.85, 0.15, 3),
        (0.95, 0.88, 0.12, 4),
        (0.90, 0.84, 0.18, 4),
        (0.97, 0.90, 0.10, 4),
        (0.93, 0.86, 0.15, 5),
        (0.96, 0.89, 0.11, 5),
        (0.91, 0.83, 0.17, 5),
        (0.94, 0.87, 0.13, 5),
    ],
}

ACTION_IDX_TO_NAME = {v: k for k, v in ACTION_NAME_TO_IDX.items()}


def _rolling_avg(scores: List[float], idx: int, window: int = 5) -> float:
    """Rolling mean of the last `window` scores up to and including index `idx`."""
    lo = max(0, idx - window + 1)
    window_scores = scores[lo:idx + 1]
    return sum(window_scores) / max(len(window_scores), 1)


@dataclass
class ReplayStep:
    step: int
    score: float
    confidence: float
    hesitation: float
    difficulty: int
    avg_perf: float
    progress: float
    ppo_proposed: str
    ppo_applied: str
    ppo_guardrail: str | None
    heuristic_proposed: str
    heuristic_applied: str
    heuristic_guardrail: str | None


def replay_persona(name: str, trajectory: List[Tuple[float, float, float, int]],
                    strategy: HybridOrchestrator, guardrail_host: InterviewOrchestrator) -> List[ReplayStep]:
    """Replay one persona's fixed trajectory, recording PPO/heuristic proposed vs.
    guardrail-applied actions at every step. Deterministic given the same strategy/
    guardrail_host (both carry no mutable cross-step state relevant to this replay:
    `_apply_guardrails` only reads `consecutive_followups`, held fixed at 0 here since
    these personas don't model follow-up injection)."""
    scores = [s for s, _, _, _ in trajectory]
    steps: List[ReplayStep] = []

    for i, (score, conf, hes, difficulty) in enumerate(trajectory):
        avg_perf = _rolling_avg(scores, i)
        progress = (i + 1) / len(trajectory)
        diff_norm = difficulty / 5.0

        # PPO proposed: a fresh session dict per step so suggest()'s internal
        # rl_perf_history.append(score) can't leak across steps/personas.
        ppo_session = {
            "baseline_complete": True,
            "rl_perf_history": list(scores[:i]),  # suggest() appends `score` itself
            "last_confidence_score": conf,
            "last_hesitation_score": hes,
            "progress": progress,
        }
        _, _, ppo_proposed = strategy.suggest(score, difficulty, ppo_session)

        # Heuristic proposed: the real production fallback, called directly (pure,
        # stateless -- no session needed).
        heuristic_proposed = strategy._heuristic_action(score, difficulty)

        # Guardrails applied, against each policy's own proposal, using the identical
        # observation components (both policies are being judged at the same point).
        guardrail_host._last_guardrail_name = None
        ppo_applied_idx = guardrail_host._apply_guardrails(
            ACTION_NAME_TO_IDX[ppo_proposed], score, avg_perf, conf, hes, diff_norm)
        ppo_guardrail = guardrail_host._last_guardrail_name

        guardrail_host._last_guardrail_name = None
        heuristic_applied_idx = guardrail_host._apply_guardrails(
            ACTION_NAME_TO_IDX[heuristic_proposed], score, avg_perf, conf, hes, diff_norm)
        heuristic_guardrail = guardrail_host._last_guardrail_name

        steps.append(ReplayStep(
            step=i, score=score, confidence=conf, hesitation=hes, difficulty=difficulty,
            avg_perf=round(avg_perf, 4), progress=round(progress, 4),
            ppo_proposed=ppo_proposed, ppo_applied=ACTION_IDX_TO_NAME[ppo_applied_idx], ppo_guardrail=ppo_guardrail,
            heuristic_proposed=heuristic_proposed, heuristic_applied=ACTION_IDX_TO_NAME[heuristic_applied_idx],
            heuristic_guardrail=heuristic_guardrail,
        ))

    return steps


def compute_metrics(steps: List[ReplayStep], policy: str) -> dict:
    """Reproducible metrics computed purely from recorded replay steps.

    Definitions (exact, no hidden heuristics):
      - divergence_rate: fraction of steps where the guardrail changed the policy's
        proposed action (applied != proposed).
      - blocked_count: count of steps where a guardrail fired (guardrail name is not None).
      - reversal_rate: fraction of consecutive applied-action pairs that flip direction
        (Easier immediately followed by Harder, or vice versa).
      - weak_score_easier_rate: of steps with score < 0.40, the fraction where the
        applied action was "Easier" (did the policy actually respond to weakness).
      - unnecessary_harder_rate: of steps where the applied action was "Harder", the
        fraction where score < 0.70 (a plain, stated proxy for "pushed harder on a
        middling score" -- not a claim about ground truth).
      - unnecessary_easier_rate: of steps where the applied action was "Easier", the
        fraction where score >= 0.60 (same proxy, inverse direction).
    """
    proposed_key, applied_key, guardrail_key = f"{policy}_proposed", f"{policy}_applied", f"{policy}_guardrail"
    n = len(steps)
    if n == 0:
        return {}

    diverged = sum(1 for s in steps if getattr(s, proposed_key) != getattr(s, applied_key))
    blocked = sum(1 for s in steps if getattr(s, guardrail_key) is not None)

    applied_seq = [getattr(s, applied_key) for s in steps]
    reversals = 0
    pairs = 0
    for a, b in zip(applied_seq, applied_seq[1:]):
        if a in ("Easier", "Harder") and b in ("Easier", "Harder"):
            pairs += 1
            if a != b:
                reversals += 1

    weak_steps = [s for s in steps if s.score < 0.40]
    weak_easier = sum(1 for s in weak_steps if getattr(s, applied_key) == "Easier")

    harder_steps = [s for s in steps if getattr(s, applied_key) == "Harder"]
    unnecessary_harder = sum(1 for s in harder_steps if s.score < 0.70)

    easier_steps = [s for s in steps if getattr(s, applied_key) == "Easier"]
    unnecessary_easier = sum(1 for s in easier_steps if s.score >= 0.60)

    return {
        "n_steps": n,
        "divergence_rate": round(diverged / n, 4),
        "blocked_count": blocked,
        "reversal_rate": round(reversals / pairs, 4) if pairs else 0.0,
        "weak_score_easier_rate": round(weak_easier / len(weak_steps), 4) if weak_steps else None,
        "unnecessary_harder_rate": round(unnecessary_harder / len(harder_steps), 4) if harder_steps else None,
        "unnecessary_easier_rate": round(unnecessary_easier / len(easier_steps), 4) if easier_steps else None,
    }


def _git_commit() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    except Exception:
        return "unknown"


def run_all() -> dict:
    strategy = HybridOrchestrator()  # loads the real rl/checkpoints/seed_123 checkpoint if present
    guardrail_host = InterviewOrchestrator("replay_host", {"id": "replay_host"}, {"num_questions": 1})
    guardrail_host._question_queue = []
    guardrail_host._state["consecutive_followups"] = 0

    report = {
        "git_commit": _git_commit(),
        "ppo_checkpoint_loaded": bool(strategy.ready and strategy.is_compatible),
        "ppo_checkpoint_path": strategy.model_path,
        "personas": {},
    }
    for name, trajectory in PERSONAS.items():
        steps = replay_persona(name, trajectory, strategy, guardrail_host)
        report["personas"][name] = {
            "steps": [asdict(s) for s in steps],
            "metrics": {
                "ppo": compute_metrics(steps, "ppo"),
                "heuristic": compute_metrics(steps, "heuristic"),
            },
        }
    return report


if __name__ == "__main__":
    report = run_all()
    print(json.dumps(report, indent=2))
