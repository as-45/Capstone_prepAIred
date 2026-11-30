"""Illustrative (NOT measured) expected difficulty trajectories of the guardrailed PPO controller.

Four candidates answer consistently at 25/50/75/100% correctness. Expected rules, based on
rl/guardrails.py and the Discrete(3) action space (easier/same/harder, difficulty clamped to [1,5]):
  25%  -> perf < 0.30: G1/G4 push Easier, one level per turn, floor at 1
  50%  -> 0.30 <= perf < 0.65: G3/G5 hold Same
  75%  -> no guardrail fires; PPO expected to raise difficulty gradually (every 2nd turn)
  100% -> perf >= 0.90: G6 Harder, one level per turn, ceiling at 5
"""
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

OUT = Path(__file__).parent
TURNS = 6
QUESTIONS = [("Question 1", 3), ("Question 2", 2), ("Question 3", 4), ("Question 4", 1), ("Question 5", 5)]
CANDIDATES = [  # label, colour, step rule (turn -> delta), small vertical offset so overlaps stay visible
    ("Candidate A - 25% correct", "#D55E00", lambda t: -1, -0.09),
    ("Candidate B - 50% correct", "#E69F00", lambda t: 0, -0.03),
    ("Candidate C - 75% correct", "#0072B2", lambda t: +1 if t % 2 == 1 else 0, 0.03),
    ("Candidate D - 100% correct", "#009E73", lambda t: +1, 0.09),
]
NOTE = "Illustrative expected behaviour from guardrail rules - not a measured result"


def trajectory(start, rule):
    d, out = start, [start]
    for t in range(1, TURNS):
        d = min(5, max(1, d + rule(t)))
        out.append(d)
    return out


def draw(ax, title, start):
    x = list(range(1, TURNS + 1))
    for label, colour, rule, off in CANDIDATES:
        y = trajectory(start, rule)
        ax.plot(x, [v + off for v in y], marker="o", lw=2.2, color=colour, label=label)
    ax.set_title(f"{title} (starting difficulty {start})", fontsize=12, weight="bold")
    ax.set_xlabel("Interview turn")
    ax.set_ylabel("Difficulty level (1 = easiest, 5 = hardest)")
    ax.set_xticks(x)
    ax.set_yticks(range(1, 6))
    ax.set_ylim(0.6, 5.4)
    ax.grid(alpha=0.3)


for i, (title, start) in enumerate(QUESTIONS, 1):
    fig, ax = plt.subplots(figsize=(8, 5))
    draw(ax, title, start)
    ax.legend(loc="upper left", bbox_to_anchor=(1.01, 1), fontsize=9)
    fig.text(0.5, 0.01, NOTE, ha="center", fontsize=8, style="italic", color="gray")
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(OUT / f"difficulty_question_{i}.png", dpi=200)
    plt.close(fig)

fig, axes = plt.subplots(2, 3, figsize=(18, 10))
for ax, (title, start) in zip(axes.flat, QUESTIONS):
    draw(ax, title, start)
h, l = axes.flat[0].get_legend_handles_labels()
axes.flat[5].axis("off")
axes.flat[5].legend(h, l, loc="center", fontsize=12, title="Answer quality")
fig.suptitle("Expected RL (PPO + guardrails) difficulty adaptation by answer correctness", fontsize=15, weight="bold")
fig.text(0.5, 0.01, NOTE, ha="center", fontsize=10, style="italic", color="gray")
fig.tight_layout(rect=(0, 0.03, 1, 0.96))
fig.savefig(OUT / "difficulty_all_questions.png", dpi=200)
print("done")
