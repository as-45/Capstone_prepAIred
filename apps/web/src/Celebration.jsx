import { useEffect, useRef } from "react";
import "./Celebration.css";

// Phase 7: purely a display of a backend-persisted milestone event -- never computes
// or infers achievement itself (see InterviewOrchestrator._check_and_persist_new_milestones
// / _compute_milestones). Dismissing calls the ack endpoint; until that succeeds the
// event stays "pending" so a reconnect can safely show it again.
const MILESTONE_META = {
  reached_medium: { emoji: "🎯", title: "Medium difficulty reached", body: "You're now being served Medium-level questions." },
  // completed_easy/completed_medium mean the streak criteria were met, not that the
  // level changed: the difficulty itself is set by the adaptive controller, so the
  // copy must not claim a promotion the difficulty indicator does not show.
  completed_easy: { emoji: "🎉", title: "Strong streak!", body: "Two strong answers in a row at Easy/Medium level. The adaptive controller sets the next difficulty." },
  reached_hard: { emoji: "🔥", title: "Hard difficulty reached", body: "You're now being served Hard-level questions." },
  completed_medium: { emoji: "🏆", title: "Strong streak at Medium!", body: "Two strong answers in a row at Medium level or above. The adaptive controller sets the next difficulty." },
};

// Decorative confetti burst, deterministic (no Math.random in render) so it is
// stable across re-renders. Only ever shown inside a real, backend-persisted
// milestone celebration.
const CONFETTI_COLORS = ["var(--accent)", "var(--accent-2)", "var(--accent-3, var(--accent-2))", "var(--success)"];
const CONFETTI = Array.from({ length: 28 }, (_, i) => ({
  x: (i * 37) % 100,
  dx: ((i * 53) % 120) - 60,
  r: (i * 97) % 720 - 360,
  d: (i % 7) * 70,
  c: CONFETTI_COLORS[i % CONFETTI_COLORS.length],
}));

export default function Celebration({ event, onDismiss }) {
  const dialogRef = useRef(null);

  useEffect(() => {
    if (!event) return;
    dialogRef.current?.focus();
    const onKey = (e) => {
      if (e.key === "Escape") onDismiss?.();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [event, onDismiss]);

  if (!event) return null;

  const meta = MILESTONE_META[event.milestone_key] || {
    emoji: "✅", title: "Milestone reached", body: event.milestone_key,
  };

  return (
    <div className="celebration-backdrop" role="presentation" onClick={onDismiss}>
      <div
        ref={dialogRef}
        className="celebration-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="celebration-title"
        aria-describedby="celebration-body"
        tabIndex={-1}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="confetti" aria-hidden="true">
          {CONFETTI.map((c, i) => (
            <span key={i} style={{ "--x": `${c.x}%`, "--dx": `${c.dx}px`, "--r": `${c.r}deg`, "--d": `${c.d}ms`, "--c": c.c }} />
          ))}
        </div>
        <div className="celebration-emoji" aria-hidden="true">{meta.emoji}</div>
        <h2 id="celebration-title">{meta.title}</h2>
        <p id="celebration-body">{meta.body}</p>
        <button className="btn btn-primary celebration-dismiss" onClick={onDismiss} autoFocus>
          Continue
        </button>
      </div>
    </div>
  );
}
